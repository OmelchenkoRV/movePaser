"""
The wall-line map of a floorplan (FR-7.16), and how well two maps overlay.

A plan is compared by its drawing, not by its colours or its file: the
same plan exported again at another size is a different file, and its
whole-image fingerprint moved 12 of 64 bits. So the image is laid on
white and turned to greyscale. Pixels darker than 90 of 255 are wall
lines; room fills, coloured or grey, are lighter than that, so a coloured
plan and a black-and-white plan of one house give the same map.

The drawing is cropped to its walls, not to everything on the page: a
plan's walls join up into one large shape per floor, while an agent's
logo, a caption, a title or a compass are separate and smaller, and one
export of a plan has them where another has not. The crop keeps every
connected shape of wall lines at least a quarter the size of the
largest, so the floors of a plan drawn side by side stay in. A plan
whose lines are lighter than 90 has no walls by this measure; it is
cropped to its white margin and its map stays empty, so it matches
nothing. The cropped drawing is scaled to 128 x 128 pixels, and the map
is stored packed, one bit a pixel: 2,048 bytes.

Two maps are compared after a slight blur, which forgives lines a pixel
apart, by the correlation of the blurred maps: 1.00 for the same drawing,
near 0 for unrelated ones, 0 when either map has no wall at all. These
are the settings measured on 24 November 2026: of 18 known same-house
pairs, 17 shared the drawing and overlaid at 1.00 (median), and no pair of
23 different houses of one type within 1 km overlaid above 0.38.
"""
import io

import numpy as np
from PIL import Image, ImageFilter
from scipy import ndimage

from utils.photo_fingerprint import on_white

SIZE = 128                  # the map is SIZE x SIZE
CANVAS = 230                # lighter than this is canvas: the margin cropped away
WALL = 90                   # darker than this is a wall line
BLUR = 1.5                  # Gaussian radius, in map pixels, before maps are compared
MAP_BYTES = SIZE * SIZE // 8
WORK_SIDE = 512             # the longer side the crop is worked out at
JOIN = 2                    # wall lines this many work pixels apart join one shape (doors, windows)
KEPT_SHARE = 0.25           # a shape this share of the largest one's size, or more, is drawing
COLOURED = 0.1              # saturation from which a pixel counts as coloured (colour_share)
COLOUR_PLAN = 0.10          # a plan with this share of coloured pixels or more is in colour
BLACK_AND_WHITE_PLAN = 0.02     # one below this share is black and white; a logo stays under it


def wall_map(data: bytes) -> bytes:
    """The packed wall-line map of an image file's bytes. Raises an
    exception when the bytes are not an image Pillow can read."""
    with Image.open(io.BytesIO(data)) as image:
        image.load()
        grey = on_white(image).convert("L")
    box = drawing_box(grey)
    if box:
        grey = grey.crop(box)
    small = grey.resize((SIZE, SIZE), Image.LANCZOS)
    return np.packbits(np.asarray(small) < WALL).tobytes()


def drawing_box(grey: Image.Image):
    """(left, top, right, bottom) of what wall_map() keeps of a greyscale
    plan: its large shapes of wall lines, or else everything inside its
    white margin; None for a blank image. The room reader places rooms
    in this box (utils/floorplan_rooms.py)."""
    return _drawing_box(grey) or grey.point(lambda v: 255 if v < CANVAS else 0).getbbox()


def _drawing_box(grey: Image.Image):
    """The box around the plan's large shapes of wall lines, in the
    image's own pixels, or None when it has no wall line. The shapes are
    found on a copy at most WORK_SIDE pixels across; the box is then set
    exactly on the full image, around its wall lines inside the rough box,
    so two exports of one plan crop alike."""
    full = np.asarray(grey) < WALL
    if not full.any():
        return None
    scale = min(1.0, WORK_SIDE / max(grey.size))
    work = full if scale == 1.0 else np.asarray(grey.resize(
        (max(1, round(grey.width * scale)), max(1, round(grey.height * scale))), Image.LANCZOS)) < WALL
    if not work.any():
        return None
    shapes, count = ndimage.label(ndimage.binary_dilation(work, iterations=JOIN))
    sizes = ndimage.sum(work, shapes, index=range(1, count + 1))
    kept = np.isin(shapes, 1 + np.flatnonzero(sizes >= KEPT_SHARE * sizes.max())) & work
    rows, cols = np.flatnonzero(kept.any(axis=1)), np.flatnonzero(kept.any(axis=0))
    pad = int(np.ceil(2 / scale))
    top, bottom = max(0, int(rows[0] / scale) - pad), min(grey.height, int((rows[-1] + 1) / scale) + pad)
    left, right = max(0, int(cols[0] / scale) - pad), min(grey.width, int((cols[-1] + 1) / scale) + pad)
    inside = full[top:bottom, left:right]
    rows, cols = np.flatnonzero(inside.any(axis=1)), np.flatnonzero(inside.any(axis=0))
    if not len(rows):
        return None
    return left + int(cols[0]), top + int(rows[0]), left + int(cols[-1]) + 1, top + int(rows[-1]) + 1


def wall_share(walls: bytes) -> float:
    """The share of the map that is wall line, 0 to 1."""
    return float(np.unpackbits(np.frombuffer(_checked(walls), dtype=np.uint8)).mean())


def overlay(a: bytes, b: bytes) -> float:
    """How well two maps' wall lines overlay: the correlation of the
    blurred maps, from -1 to 1, rounded to 4 places."""
    return round(float((_blurred(a) * _blurred(b)).mean()), 4)


def colour_share(data: bytes) -> float:
    """The share of an image's pixels, laid on white, that are coloured:
    the room fills of a coloured plan, near 0 for a black-and-white one.
    For manage_photos.py floorplan-report, which looks for a coloured and
    a black-and-white plan of one house among the labelled pairs (FR-7.17,
    AC-42). Measured on a SIZE x SIZE copy; very dark pixels, whose hue is
    mostly noise, do not count."""
    with Image.open(io.BytesIO(data)) as image:
        image.load()
        small = on_white(image).resize((SIZE, SIZE), Image.LANCZOS)
    hsv = np.asarray(small.convert("HSV"), dtype=np.float32) / 255
    return float(((hsv[..., 1] >= COLOURED) & (hsv[..., 2] >= 0.3)).mean())


def plan_colours(data: bytes) -> str:
    """'colour', 'black and white', or 'unclear' between the two."""
    share = colour_share(data)
    if share >= COLOUR_PLAN:
        return "colour"
    return "black and white" if share < BLACK_AND_WHITE_PLAN else "unclear"


def _checked(walls: bytes) -> bytes:
    if not isinstance(walls, (bytes, bytearray, memoryview)) or len(walls) != MAP_BYTES:
        raise ValueError(f"A wall map is {MAP_BYTES} bytes")
    return bytes(walls)


def _blurred(walls: bytes) -> np.ndarray:
    """The map blurred and standardised: mean 0, standard deviation 1, or
    all zeros for a map with no wall."""
    bits = np.unpackbits(np.frombuffer(_checked(walls), dtype=np.uint8)).reshape(SIZE, SIZE)
    image = Image.fromarray((bits * 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(BLUR))
    values = np.asarray(image, dtype=np.float32)
    spread = values.std()
    if not spread:
        return np.zeros_like(values)
    return (values - values.mean()) / spread
