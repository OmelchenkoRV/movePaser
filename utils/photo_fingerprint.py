"""
The fingerprint of a stored photo (FR-7.1, FR-7.13): a 64-bit perceptual
hash and the share of near-white pixels.

pHash keeps the picture's broad structure, so the same photo saved at
another size or quality hashes within a few bits of the original, while
different photos differ by about half of the 64 bits. Two hashes are
compared by the number of differing bits (hash_distance).

The white share is measured on a small thumbnail: the fraction of pixels
whose three channels are all near white. Floorplans, sketches, EPC charts
and brochure pages are mostly white canvas, and their hashes resemble one
another whatever house they show, so photo matching leaves them out
(db/photo_matching.py).

Hashes are stored as signed 64-bit integers, the range of PostgreSQL's
bigint.
"""
import io
from dataclasses import dataclass

import imagehash
import numpy as np
from PIL import Image

HASH_SIZE = 8                   # 8 x 8 = 64 bits
THUMBNAIL_SIZE = (64, 64)
WHITE_LEVEL = 235               # a channel at or above this counts as white
_MASK = (1 << 64) - 1


@dataclass(frozen=True)
class Fingerprint:
    phash: int          # signed 64-bit
    white_ratio: float  # 0 to 1


def to_signed(value: int) -> int:
    """An unsigned 64-bit value as PostgreSQL bigint."""
    value &= _MASK
    return value - (1 << 64) if value >= 1 << 63 else value


def hash_distance(a: int, b: int) -> int:
    """Differing bits between two 64-bit hashes, signed or not."""
    return ((a ^ b) & _MASK).bit_count()


def on_white(image: Image.Image) -> Image.Image:
    """RGB with any transparency laid on white, so a transparent plan
    reads as white canvas rather than black."""
    if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
        rgba = image.convert("RGBA")
        canvas = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        return Image.alpha_composite(canvas, rgba).convert("RGB")
    return image.convert("RGB")


def white_ratio(image: Image.Image) -> float:
    """Share of near-white pixels on a thumbnail of the image."""
    thumb = on_white(image)
    thumb.thumbnail(THUMBNAIL_SIZE)
    pixels = np.asarray(thumb)
    return float((pixels.min(axis=2) >= WHITE_LEVEL).mean())


def fingerprint(data: bytes) -> Fingerprint:
    """The pHash and white share of an image file's bytes. Raises an
    exception when the bytes are not an image Pillow can read."""
    with Image.open(io.BytesIO(data)) as image:
        image.load()
        rgb = on_white(image)
    phash = imagehash.phash(rgb, hash_size=HASH_SIZE)
    return Fingerprint(phash=to_signed(int(str(phash), 16)), white_ratio=round(white_ratio(rgb), 4))
