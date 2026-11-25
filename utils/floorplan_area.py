"""
The floor area printed on a floorplan (FR-7.19), read with Tesseract OCR.

The firms that draw plans print a total under the drawing, in their own
words and order:

    TOTAL FLOOR AREA : 874 sq.ft. (81.2 sq.m.) approx.
    Total area: approx. 81.2 sq. metres (874.2 sq. feet)
    Approximate Gross Internal Area = 81.2 sq m / 874 sq ft
    Approximate Area = 874 sq ft / 81.2 sq m
    Approximate total area(1)  847 ft²  78.7 m²     (Matterport, on three lines)

The label is found first and the figures after it. OCR often reads a
superscript ² as "?" ("847 ft?"), so that counts as one too. A gross internal area
counts before a total floor area or total area, which counts before an
approximate area, which counts before a bare "Total": a plan that prints
"Approximate Area" for the house and "Total" with its garage gives the
house. With both units printed, the square feet are kept when the square
metres agree within 5%; when they do not, OCR misread one of them and the
plan gives no total. A total is stored as TOTAL.

A plan that prints no total gets the sum of its rooms ("3.20m x 2.90m"),
a lower figure that leaves out halls, landings, stairs and walls, stored
as ROOMS. Metric sizes are used when the plan has any, as OCR misreads
feet and inches more often ("12'0"" read as "120""); at least two rooms
are needed. A figure under 100 sq ft or over 99,999 is no figure.

The image is laid on white, turned to greyscale and enlarged so its longer
side is at least 2,000 pixels, since plan text is small, and read as
scattered text (page segmentation mode 11), one thread, at most 60
seconds. Reading takes a fraction of a second.
"""
import io
import os
import re
import subprocess
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from PIL import Image

from utils.photo_fingerprint import on_white
from utils.sizes import MAX_STORED_SIZE, SQ_FT_PER_SQ_M

TOTAL = "TOTAL"
ROOMS = "ROOMS"

READ_SIDE = 2000            # the longer side OCR reads, at least
MAX_ENLARGE = 3.0           # an image is enlarged at most this much
OCR_SECONDS = 60
UNITS_AGREE = 0.05          # square feet and square metres agree within this share
MIN_AREA = 100              # sq ft: below this a figure is a misread
MIN_ROOMS = 2
AFTER_LABEL = 120           # characters after a label that its figures are looked for in

_NUMBER = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"
_FEET = r"sq\s*[./]?\s*f(?:ee|oo)?t\.?|square\s+f(?:ee|oo)t|sqft|ft\s?[²2?]"
_METRES = r"sq\s*[./]?\s*m(?:etres?|eters?|trs?)?\.?|square\s+met(?:re|er)s?|sqm|m\s?[²2?]"
FEET = re.compile(rf"(?<![\d.,])({_NUMBER})\s*(?:{_FEET})(?![a-z])", re.IGNORECASE)
METRES = re.compile(rf"(?<![\d.,])({_NUMBER})\s*(?:{_METRES})(?![a-z])", re.IGNORECASE)

# Labels of a total, strongest first (see the module docstring).
LABELS: Tuple[re.Pattern, ...] = (
    re.compile(r"gross\s+internal\s+(?:floor\s+)?area|\bG\.?I\.?A\b", re.IGNORECASE),
    re.compile(r"total\s+(?:internal\s+)?(?:floor\s+)?area", re.IGNORECASE),
    re.compile(r"approx(?:imate|\.)?\s*(?:floor\s+)?area", re.IGNORECASE),
    re.compile(r"\btotal\b", re.IGNORECASE),
)

# A room's metric size: "3.20m x 2.90m", "3.20 x 2.90m", "3.20m (10'6") x 2.90m".
_M = r"m(?:etres?|eters?)?"
METRIC_ROOM = re.compile(
    rf"(?<![\d.,])(\d{{1,2}}[.,]\d{{1,2}})\s*(?:{_M})?\s*(?:\([^)]{{0,16}}\)\s*)?[x×X*]\s*"
    rf"(\d{{1,2}}[.,]\d{{1,2}})\s*{_M}(?![a-z])",
    re.IGNORECASE,
)
# A room's size in feet and inches: "10'6" x 9'6"", "14' x 12'".
IMPERIAL_ROOM = re.compile(
    r"(?<!\d)(\d{1,2})\s*['’]\s*(\d{1,2})?\s*[\"”]?\s*[x×X*]\s*(\d{1,2})\s*['’]\s*(\d{1,2})?\s*[\"”]?",
)
METRIC_SIDE = (1.0, 15.0)
FEET_SIDE = (3, 50)


@dataclass
class FloorArea:
    """What a plan gives: square feet and how they were found, or nothing."""
    sqft: Optional[int] = None
    source: Optional[str] = None            # TOTAL or ROOMS
    rooms: int = 0                          # rooms summed, for ROOMS
    problem: Optional[str] = None           # why there is no figure
    text: str = field(default="", repr=False)   # what OCR read

    @property
    def lines(self) -> List[str]:
        """The lines OCR read that mention an area or a unit, to see why a
        plan gave no figure."""
        return [line.strip() for line in self.text.splitlines()
                if re.search(r"area|total|sq|m²|ft", line, re.IGNORECASE)]


def _value(text: str) -> float:
    return float(text.replace(",", ""))


def _in_bounds(sqft: float) -> bool:
    return MIN_AREA <= sqft <= MAX_STORED_SIZE


def total_area(text: str) -> Tuple[Optional[int], Optional[str]]:
    """(square feet, None) from the strongest label with a figure after
    it, or (None, why)."""
    problem = "no total printed"
    for label in LABELS:
        found = []
        for match in label.finditer(text):
            window = text[match.end():match.end() + AFTER_LABEL]
            feet, metres = FEET.search(window), METRES.search(window)
            if not feet and not metres:
                continue
            sqft = _value(feet.group(1)) if feet else None
            converted = _value(metres.group(1)) * SQ_FT_PER_SQ_M if metres else None
            if sqft is not None and converted is not None and \
                    abs(sqft - converted) > UNITS_AGREE * max(sqft, converted):
                problem = "the square feet and square metres of the total disagree"
                continue
            value = sqft if sqft is not None else converted
            if not _in_bounds(value):
                problem = "the total is out of bounds"
                continue
            found.append(round(value))
        if found:
            return max(found), None
    return None, problem


def rooms_area(text: str) -> Tuple[Optional[int], int]:
    """(square feet, rooms) from the rooms' sizes, metric when the plan
    has any, or (None, rooms) for fewer than MIN_ROOMS."""
    low, high = METRIC_SIDE
    metric = []
    for match in METRIC_ROOM.finditer(text):
        a, b = (_value(x.replace(",", ".")) for x in match.groups())
        if low <= a <= high and low <= b <= high:
            metric.append(a * b * SQ_FT_PER_SQ_M)
    rooms = metric
    if not metric:
        low, high = FEET_SIDE
        for match in IMPERIAL_ROOM.finditer(text):
            feet_a, inches_a, feet_b, inches_b = (int(x) if x else 0 for x in match.groups())
            if inches_a > 11 or inches_b > 11 or not (low <= feet_a <= high and low <= feet_b <= high):
                continue
            rooms.append((feet_a + inches_a / 12) * (feet_b + inches_b / 12))
    total = sum(rooms)
    if len(rooms) < MIN_ROOMS or not _in_bounds(total):
        return None, len(rooms)
    return round(total), len(rooms)


def area_from_text(text: str) -> FloorArea:
    """The floor area a plan's OCR text gives (see the module docstring)."""
    sqft, problem = total_area(text)
    if sqft is not None:
        return FloorArea(sqft, TOTAL, text=text)
    rooms_sqft, rooms = rooms_area(text)
    if rooms_sqft is not None:
        return FloorArea(rooms_sqft, ROOMS, rooms=rooms, text=text)
    return FloorArea(problem=f"{problem}, and {rooms} room size(s) read", rooms=rooms, text=text)


def ocr_text(data: bytes) -> str:
    """The text Tesseract reads on an image file's bytes. Raises when the
    bytes are not an image, or Tesseract is missing or fails."""
    with Image.open(io.BytesIO(data)) as image:
        image.load()
        grey = on_white(image).convert("L")
    longer = max(grey.size)
    if longer < READ_SIDE:
        scale = min(READ_SIDE / longer, MAX_ENLARGE)
        grey = grey.resize((round(grey.width * scale), round(grey.height * scale)), Image.LANCZOS)
    png = io.BytesIO()
    grey.save(png, format="PNG")
    result = subprocess.run(
        ["tesseract", "stdin", "stdout", "--psm", "11", "-l", "eng"],
        input=png.getvalue(), capture_output=True, timeout=OCR_SECONDS, check=True,
        env={**os.environ, "OMP_THREAD_LIMIT": "1"},
    )
    return result.stdout.decode("utf-8", errors="replace")


def read_area(data: bytes) -> FloorArea:
    """The floor area printed on, or summed from, a plan image. Raises as
    ocr_text() does."""
    return area_from_text(ocr_text(data))
