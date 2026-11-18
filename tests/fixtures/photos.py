"""
Synthetic images for the photo matching tests (phase 7): photos made of
smooth shapes, so a resized or recompressed copy hashes within a few bits
of the original, and white-canvas plans.
"""
import io
import random

from PIL import Image, ImageDraw


def photo(seed: int, size=(640, 480), bright: bool = False) -> Image.Image:
    """A photo-like picture: a gradient and a few filled shapes, different
    for each seed. bright gives a light interior that is still under the
    white-canvas threshold."""
    rng = random.Random(seed)
    width, height = 640, 480
    base = (rng.randint(150, 200), rng.randint(150, 200), rng.randint(150, 200)) if bright else (
        rng.randint(20, 120), rng.randint(20, 120), rng.randint(20, 120))
    image = Image.new("RGB", (width, height), base)
    draw = ImageDraw.Draw(image)
    for y in range(height):
        shade = int(60 * y / height)
        draw.line([(0, y), (width, y)], fill=tuple(min(255, c + shade) for c in base))
    for _ in range(6):
        x0, y0 = rng.randint(0, width - 120), rng.randint(0, height - 120)
        x1, y1 = x0 + rng.randint(80, 260), y0 + rng.randint(80, 220)
        colour = tuple(rng.randint(0, 220) for _ in range(3))
        if rng.random() < 0.5:
            draw.rectangle([x0, y0, x1, y1], fill=colour)
        else:
            draw.ellipse([x0, y0, x1, y1], fill=colour)
    return image.resize(size) if size != (width, height) else image


def floorplan(seed: int, size=(800, 600), transparent: bool = False) -> Image.Image:
    """A white-canvas plan: thin dark walls on white, or on a transparent
    background."""
    rng = random.Random(seed)
    image = Image.new("RGBA" if transparent else "RGB", size, (255, 255, 255, 0) if transparent else "white")
    draw = ImageDraw.Draw(image)
    width, height = size
    draw.rectangle([40, 40, width - 40, height - 40], outline=(30, 30, 30, 255), width=4)
    for _ in range(5):
        if rng.random() < 0.5:
            x = rng.randint(80, width - 80)
            draw.line([(x, 40), (x, height - 40)], fill=(30, 30, 30, 255), width=3)
        else:
            y = rng.randint(80, height - 80)
            draw.line([(40, y), (width - 40, y)], fill=(30, 30, 30, 255), width=3)
    return image


def jpeg(image: Image.Image, quality: int = 85) -> bytes:
    out = io.BytesIO()
    image.convert("RGB").save(out, format="JPEG", quality=quality)
    return out.getvalue()


def png(image: Image.Image) -> bytes:
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()
