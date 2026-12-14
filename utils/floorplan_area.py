"""
The floor area printed on a floorplan (FR-7.19), read with Tesseract OCR.

The firms that draw plans print a total under the drawing, in their own
words and order:

    TOTAL FLOOR AREA : 874 sq.ft. (81.2 sq.m.) approx.          (Metropix)
    Total area: approx. 81.2 sq. metres (874.2 sq. feet)
    Approximate Gross Internal Area = 81.2 sq m / 874 sq ft
    Approximate Area = 874 sq ft / 81.2 sq m
    Approximate total area(1)  847 ft²  78.7 m²                 (GIRAFFE360, Matterport)

The label is found first and the figures after it. A gross internal area
counts before a total floor area or total area, which counts before an
approximate area, which counts before a bare "Total": a plan that prints
"Approximate Area" for the house and "Total" with its garage gives the
house. Room sizes after the label are left out, and the figures end where
the plan's parts begin: balconies, reduced headroom, a garage, "(1)
Excluding ...".

Most plans count everything they draw in the total, an integral garage
and a porch too. Some state the total without the garage: they print the
garage's own area after it ("Approximate total area 1,018 ft² ... Garage
152 ft²", as GIRAFFE360 does) or say so ("excluding garage"). Such a
total is marked as excluding the garage, so the living area (Alembic 043)
does not take the garage off twice. A sum of rooms never counts a garage.

OCR breaks small grey figures: a superscript ² comes out as "?", "*" or
nothing, a unit goes missing, "1,159" splits into "1" and "59". So the
total is first looked for as a pair of figures, one 10.764 times the
other: the square feet and square metres of the total, whatever units OCR
read with them. Such a total is confirmed. Otherwise the first figure in
square feet and the first in square metres give it: kept when they agree
within 5%, or when only one of them is a plausible size (the other is
then a misread), and not confirmed. A total is stored as TOTAL.

A plan that prints no total, such as most Metropix plans without one,
gets the sum of its rooms ("3.20m x 2.90m"), a lower figure that leaves
out halls, landings, stairs and walls, stored as ROOMS. Metric sizes are
used when the plan has any, as OCR misreads feet and inches more often
("12'0"" read as "120""); at least two rooms are needed, and a garden,
garage, patio or the like named before a size is no room. A figure under
100 sq ft or over 99,999 is no figure.

Each image is laid on white and turned to greyscale, and read as
scattered text (page segmentation mode 11), one thread, at most 60
seconds a pass, in up to three passes (PASSES): enlarged so its longer
side is at least 2,000 pixels; enlarged twice over, since Tesseract reads
letters best at about 30 pixels high and the total is often the smallest
text on a large plan; and twice over in black and white, for pale grey
text. The first confirmed total ends the passes. Totals read in one unit
only are kept when every pass that read one agrees within 2%, else the
plan gives its rooms. Measured on 387 production plans on 26 November
2026: those that had given no total and 60 that had, as a control. The
earlier reader got 60 totals; this one gets 161, 141 of them confirmed,
with the 60 unchanged. Where two passes both read a total they agreed on
129 of 131. The first pass confirms 53 of the 60, so most plans need one
pass, of about a second.
"""
import io
import os
import re
import subprocess
from dataclasses import dataclass, field
from typing import Iterable, List, Optional, Tuple

from PIL import Image, ImageOps

from utils.photo_fingerprint import on_white
from utils.sizes import MAX_STORED_SIZE, SQ_FT_PER_SQ_M

TOTAL = "TOTAL"
ROOMS = "ROOMS"

READ_SIDE = 2000            # the longer side the first pass reads, at least
MAX_ENLARGE = 3.0           # the first pass enlarges at most this much
OCR_SECONDS = 60
UNITS_AGREE = 0.05          # square feet and square metres agree within this share
MIN_AREA = 100              # sq ft: below this a figure is a misread
MIN_ROOMS = 2
AFTER_LABEL = 120           # characters after a label that its figures are looked for in

_NUMBER = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"
# Square feet and square metres as plans print them and OCR reads them: a
# superscript ² often comes out as "?" or "*", or not at all.
_FEET = r"sq\s*[./-]?\s*f(?:ee|oo)?t\.?|square\s+f(?:ee|oo)t|sqft|ft\s?[²2?*]?"
_METRES = r"sq\s*[./-]?\s*m(?:etres?|eters?|trs?)?\.?|square\s+met(?:re|er)s?|sqm|m\s?[²2?*]?"
# A figure after a label, with the unit read after it, if any.
FIGURE = re.compile(rf"(?<![\d.,])({_NUMBER})(?:\s*(?:({_FEET})|({_METRES}))(?![a-z]))?", re.IGNORECASE)
# Room sizes ("4.07 x 1.86 m", "13'4\" x 6'1\""), dropped before a total's figures are read.
_SIZES = re.compile(
    r"\d+(?:[.,]\d+)?\s*(?:m|['’][\d\s]*[\"”]?)?\s*[x×X*]\s*\d+(?:[.,]\d+)?\s*(?:m(?![a-z])|['’][\d\s]*[\"”]?)?",
    re.IGNORECASE)
# Where a total's figures end: the areas printed after it are parts of it,
# or left out of it.
_AFTER_TOTAL = re.compile(r"balcon|terrace|headroom|garage|outbuilding|excluding|garden", re.IGNORECASE)
# A total stated without its garage: the garage's own area printed after it
# ("Garage 152 ft²", "Garage = 14.1 sq m"), not its dimensions ("Garage
# 4.82m x 2.59m"), or the plan saying it leaves the garage out.
_GARAGE_APART = re.compile(
    rf"garage[^\d]{{0,24}}(?:{_NUMBER})\s*(?:{_FEET}|{_METRES})(?![a-z])(?!\s*(?:\([^)]{{0,16}}\)\s*)?[x×X*])"
    r"|excl(?:uding|udes|\.)?[^.\n]{0,40}\bgarage|not\s+including\s+(?:the\s+)?garage",
    re.IGNORECASE)
PAIR_AGREE = 0.02           # a figure 10.764 times another, within this share, is a total in both units
PAIR_REACH = 3              # figures apart, at most, for a pair

# Labels of a total, strongest first (see the module docstring).
LABELS: Tuple[re.Pattern, ...] = (
    re.compile(r"gross\s+internal\s+(?:floor\s+)?area|\bG\.?I\.?A\b", re.IGNORECASE),
    re.compile(r"total\s+(?:internal\s+)?(?:floor\s+)?area", re.IGNORECASE),
    re.compile(r"approx(?:imate|\.)?\s*(?:floor\s+)?area", re.IGNORECASE),
    re.compile(r"\btotal\b", re.IGNORECASE),
)

# Spaces whose size is no room's: a garden, a garage, a balcony and the like.
NOT_A_ROOM = re.compile(r"garden|garage|patio|terrace|balcon|outbuilding|shed|carport|driveway|deck", re.IGNORECASE)
NOT_A_ROOM_REACH = 40       # characters before a size that may name what it measures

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
    confirmed: bool = False                 # a TOTAL read in both units, which agree
    rooms: int = 0                          # rooms summed, for ROOMS
    excludes_garage: bool = False           # the figure leaves the plan's garage out (a sum of rooms always does)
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


def _figures(window: str) -> List[Tuple[float, Optional[str]]]:
    """(value, 'ft', 'm' or None) of each figure after a label, room sizes
    left out, up to where the parts of the total begin."""
    end = _AFTER_TOTAL.search(window)
    window = _SIZES.sub(" ", window[:end.start()] if end else window)
    return [(_value(m.group(1)), "ft" if m.group(2) else "m" if m.group(3) else None)
            for m in FIGURE.finditer(window)]


def _total_in(window: str) -> Tuple[Optional[float], Optional[str], bool]:
    """The square feet a label's figures give, or (None, why). First a pair
    of figures one 10.764 times the other, whatever units OCR read with
    them: the total in both units. Then the first figure in square feet and
    the first in square metres: kept when they agree, or when only one of
    them is a plausible size, which the other then is a misread of.
    Returns (square feet, why there are none, confirmed)."""
    figures = _figures(window)
    for i, (a, unit_a) in enumerate(figures):
        for b, unit_b in figures[i + 1:i + 1 + PAIR_REACH]:
            for feet, unit_f, metres, unit_m in ((a, unit_a, b, unit_b), (b, unit_b, a, unit_a)):
                if unit_f != "m" and unit_m != "ft" and _in_bounds(feet) and \
                        abs(feet - metres * SQ_FT_PER_SQ_M) <= PAIR_AGREE * feet:
                    return feet, None, True
    feet = next((v for v, unit in figures if unit == "ft"), None)
    metres = next((v * SQ_FT_PER_SQ_M for v, unit in figures if unit == "m"), None)
    if feet is None and metres is None:
        return None, "no figure after it", False
    plausible = [v for v in (feet, metres) if v is not None and _in_bounds(v)]
    if not plausible:
        return None, "the total is out of bounds", False
    if len(plausible) == 2 and abs(feet - metres) > UNITS_AGREE * max(feet, metres):
        return None, "the square feet and square metres of the total disagree", False
    return plausible[0], None, len(plausible) == 2


def garage_apart(window: str) -> bool:
    """Whether the text after a total's label states the total without the
    garage: the garage's own area printed after it, or "excluding garage"."""
    return bool(_GARAGE_APART.search(window))


def total_area(text: str) -> Tuple[Optional[int], Optional[str], bool, bool]:
    """(square feet, None, confirmed, excludes the garage) from the
    strongest label with a figure after it, the largest when it appears
    more than once, or (None, why, False, False)."""
    problem = "no total printed"
    for label in LABELS:
        found = []
        for match in label.finditer(text):
            window = text[match.end():match.end() + AFTER_LABEL]
            value, why, confirmed = _total_in(window)
            if value is None:
                if why != "no figure after it":
                    problem = why
                continue
            found.append((round(value), confirmed, garage_apart(window)))
        if found:
            sqft, confirmed, apart = max(found)
            return sqft, None, confirmed, apart
    return None, problem, False, False


def _rooms(pattern: re.Pattern, text: str):
    """The sizes the pattern finds, except those of a garden, a garage and
    the like: named in the text since the size before, at most
    NOT_A_ROOM_REACH characters back."""
    previous = 0
    for match in pattern.finditer(text):
        label = text[max(previous, match.start() - NOT_A_ROOM_REACH):match.start()]
        previous = match.end()
        if not NOT_A_ROOM.search(label):
            yield match


def rooms_area(text: str) -> Tuple[Optional[int], int]:
    """(square feet, rooms) from the rooms' sizes, metric when the plan
    has any, or (None, rooms) for fewer than MIN_ROOMS."""
    low, high = METRIC_SIDE
    metric = []
    for match in _rooms(METRIC_ROOM, text):
        a, b = (_value(x.replace(",", ".")) for x in match.groups())
        if low <= a <= high and low <= b <= high:
            metric.append(a * b * SQ_FT_PER_SQ_M)
    rooms = metric
    if not metric:
        low, high = FEET_SIDE
        for match in _rooms(IMPERIAL_ROOM, text):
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
    sqft, problem, confirmed, apart = total_area(text)
    if sqft is not None:
        return FloorArea(sqft, TOTAL, confirmed=confirmed, excludes_garage=apart, text=text)
    rooms_sqft, rooms = rooms_area(text)
    if rooms_sqft is not None:
        return FloorArea(rooms_sqft, ROOMS, rooms=rooms, excludes_garage=True, text=text)
    return FloorArea(problem=f"{problem}, and {rooms} room size(s) read", rooms=rooms, text=text)


# How each OCR pass prepares the image, in order: (at least this longer
# side, enlarged at least this much, black and white).
PASSES = ((READ_SIDE, 1.0, False), (0, 2.0, False), (0, 2.0, True))
MAX_SIDE = 5000             # no pass enlarges an image beyond this longer side
BLACK_BELOW = 200           # in black and white, pixels darker than this, after autocontrast, are black


def ocr_text(data: bytes, read_pass: Tuple[int, float, bool] = PASSES[0]) -> str:
    """The text Tesseract reads on an image file's bytes, prepared as the
    pass says. Raises when the bytes are not an image, or Tesseract is
    missing or fails."""
    side, enlarge, black_and_white = read_pass
    with Image.open(io.BytesIO(data)) as image:
        image.load()
        grey = on_white(image).convert("L")
    longer = max(grey.size)
    scale = max(enlarge, min(side / longer, MAX_ENLARGE))
    scale = min(scale, MAX_SIDE / longer)
    if scale > 1:
        grey = grey.resize((round(grey.width * scale), round(grey.height * scale)), Image.LANCZOS)
    if black_and_white:
        grey = ImageOps.autocontrast(grey, cutoff=1).point(lambda v: 0 if v < BLACK_BELOW else 255)
    png = io.BytesIO()
    grey.save(png, format="PNG")
    result = subprocess.run(
        ["tesseract", "stdin", "stdout", "--psm", "11", "-l", "eng"],
        input=png.getvalue(), capture_output=True, timeout=OCR_SECONDS, check=True,
        env={**os.environ, "OMP_THREAD_LIMIT": "1"},
    )
    return result.stdout.decode("utf-8", errors="replace")


def best_of(readings: Iterable[FloorArea]) -> FloorArea:
    """The area the passes' readings give, taken in pass order and no
    further than needed: the first confirmed total; else a total read in
    one unit, when every pass that read one agrees within PAIR_AGREE;
    else the first pass's rooms, or its problem."""
    seen: List[FloorArea] = []
    for area in readings:
        if area.source == TOTAL and area.confirmed:
            return area
        seen.append(area)
    totals = [a for a in seen if a.source == TOTAL]
    if totals:
        values = [a.sqft for a in totals]
        if max(values) - min(values) <= PAIR_AGREE * max(values):
            return totals[0]
    fallback = next((a for a in seen if a.source == ROOMS), None)
    if fallback is None:
        texts = seen[0].text if seen else ""
        rooms_sqft, rooms = rooms_area(texts)
        if rooms_sqft is not None:
            return FloorArea(rooms_sqft, ROOMS, rooms=rooms, excludes_garage=True, text=texts)
        fallback = seen[0] if seen else FloorArea(problem="no pass read the plan")
    if totals:
        problem = "the passes read the total differently: " + ", ".join(f"{v:,}" for v in values)
        if fallback.source == ROOMS:
            return FloorArea(fallback.sqft, ROOMS, rooms=fallback.rooms, excludes_garage=True, problem=problem,
                             text=fallback.text)
        return FloorArea(problem=problem, text=fallback.text)
    return fallback


def read_area(data: bytes) -> FloorArea:
    """The floor area printed on, or summed from, a plan image, over the
    OCR passes (best_of). Raises as ocr_text() does."""
    return best_of(area_from_text(ocr_text(data, read_pass)) for read_pass in PASSES)
