"""
Synthetic floorplans for the wall-map tests (FR-7.16): rooms with dark
walls and labels, in colour or in black and white, with the variations
one plan gets from different exports: another size, JPEG, a wider or
transparent margin, an agent's logo in a corner. printed_plan() draws a
larger plan with room names, sizes and a printed total in a real font,
for the floor area and room tests (FR-7.19, FR-7.21).
"""
import io
from typing import Optional, Sequence, Tuple

from PIL import Image, ImageDraw, ImageFont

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


# Four rooms with their sizes as plans print them, metric then imperial:
# 4.27 x 3.66 + 5.18 x 3.66 + 3.20 x 2.90 + 3.05 x 2.74 = 52.2 sq m, 562 sq ft.
PRINTED_ROOMS = (
    ((80, 80, 600, 440), (255, 228, 196), "Kitchen", "4.27m x 3.66m", "(14'0\" x 12'0\")"),
    ((600, 80, 1120, 440), (204, 229, 255), "Living Room", "5.18m x 3.66m", "(17'0\" x 12'0\")"),
    ((80, 440, 440, 760), (220, 255, 220), "Bedroom", "3.20m x 2.90m", "(10'6\" x 9'6\")"),
    ((440, 440, 1120, 760), (255, 240, 200), "Bedroom 2", "3.05m x 2.74m", "(10'0\" x 9'0\")"),
)
ROOMS_SQFT = 562
AC47_TOTAL = "TOTAL FLOOR AREA : 874 sq.ft. (81.2 sq.m.) approx."


def printed_plan(total: Optional[str] = AC47_TOTAL, colour: bool = True, sizes: bool = True,
                 scale: float = 1.0, heading: Optional[str] = None, mirrored: bool = False) -> Image.Image:
    """A plan 1200 x 900 with each room's name and, unless sizes is False,
    its size; the total under the drawing, unless total is None; and a
    floor heading over it. mirrored draws the rooms as the house next door
    built as its mirror image, the words read as ever (FR-7.21, FR-7.22)."""
    image = Image.new("RGB", (1200, 900), "white")
    draw = ImageDraw.Draw(image)
    font, large = ImageFont.load_default(size=18), ImageFont.load_default(size=24)
    for (x0, y0, x1, y1), fill, name, metric, imperial in PRINTED_ROOMS:
        if mirrored:
            x0, x1 = 1200 - x1, 1200 - x0
        draw.rectangle((x0, y0, x1, y1), fill=fill if colour else "white", outline=(20, 20, 20), width=8)
        lines = (name, metric, imperial) if sizes else (name,)
        for i, line in enumerate(lines):
            draw.text(((x0 + x1) // 2, (y0 + y1) // 2 - 30 + 28 * i), line, fill=(40, 40, 40), font=font,
                      anchor="mm")
    if total:
        draw.text((600, 830), total, fill=(0, 0, 0), font=large, anchor="mm")
    if heading:
        draw.text((600, 40), heading, fill=(0, 0, 0), font=large, anchor="mm")
    if scale != 1.0:
        image = image.resize((round(1200 * scale), round(900 * scale)), Image.LANCZOS)
    return image
