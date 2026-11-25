"""
Synthetic floorplans for the wall-map tests (FR-7.16): rooms with dark
walls and labels, in colour or in black and white, with the variations
one plan gets from different exports: another size, JPEG, a wider or
transparent margin, an agent's logo in a corner.
"""
import io
from typing import Sequence, Tuple

from PIL import Image, ImageDraw

Room = Tuple[Tuple[int, int, int, int], Tuple[int, int, int]]

# Four rooms of one house, and of a different house of the same size.
HOUSE_A: Sequence[Room] = (
    ((40, 40, 300, 220), (255, 228, 196)), ((300, 40, 560, 220), (204, 229, 255)),
    ((40, 220, 220, 380), (220, 255, 220)), ((220, 220, 560, 380), (255, 240, 200)),
)
HOUSE_B: Sequence[Room] = (
    ((40, 40, 200, 380), (255, 228, 196)), ((200, 40, 560, 160), (204, 229, 255)),
    ((200, 160, 400, 380), (220, 255, 220)), ((400, 160, 560, 380), (255, 240, 200)),
)


def plan(rooms: Sequence[Room] = HOUSE_A, colour: bool = True, wall=(20, 20, 20), margin: int = 0,
         logo: bool = False, transparent: bool = False, scale: float = 1.0) -> Image.Image:
    """A plan 600 x 420 drawn on a canvas `margin` wider on each side."""
    width, height = 600 + 2 * margin, 420 + 2 * margin
    image = Image.new("RGBA" if transparent else "RGB", (width, height),
                      (255, 255, 255, 0) if transparent else "white")
    draw = ImageDraw.Draw(image)
    for (x0, y0, x1, y1), fill in rooms:
        box = (x0 + margin, y0 + margin, x1 + margin, y1 + margin)
        draw.rectangle(box, fill=fill if colour else "white", outline=wall, width=6)
        draw.text((box[0] + 20, box[1] + 20), "Bedroom 3.2m x 2.9m", fill=(60, 60, 60))
    if logo:
        draw.rectangle((width - 120, height - 30, width - 10, height - 8), fill=(10, 60, 120))
    if scale != 1.0:
        image = image.resize((round(width * scale), round(height * scale)), Image.LANCZOS)
    return image


def encoded(image: Image.Image, fmt: str = "PNG", quality: int = 70) -> bytes:
    out = io.BytesIO()
    (image.convert("RGB") if fmt == "JPEG" else image).save(out, format=fmt, quality=quality)
    return out.getvalue()
