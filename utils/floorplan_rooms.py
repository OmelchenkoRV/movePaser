"""
The rooms of a floorplan (FR-7.21), read with Tesseract OCR.

A house's plan keeps its rooms whoever draws it and however: the number
of rooms, their names, their dimensions and where each lies. Colours,
fonts, a logo, a new export or the plan drawn again change none of
these. So each plan is read as a list of rooms:

    name      as printed, tidied: "Bedroom 1", "Kitchen/Diner"
    kind      what the room is, whatever the firm calls it: a lounge, a
              living room and a sitting room are all "living"
    number    the bedroom's number, from "Bedroom 2" or "Bedroom Two"
    size_m    its two dimensions in metres, as printed ("3.81m x 3.00m"),
              or from feet and inches ("12'6" x 9'10"") when the plan
              prints no metres; None when it prints neither
    x, y      the centre of its name on the drawing, 0 to 1 across the
              box utils/floorplan_walls.py crops the plan to, so a margin,
              a caption or a logo moves no room
    floor     the floor heading nearest to it ("ground", "first"), or None

Firms print a room's name with its dimensions under it, in feet and
inches, in metres, or both ("BEDROOM 1" / "12'6" x 9'10"" / "3.81m x
3.00m"). Tesseract reads the image as scattered text (page segmentation
mode 11) with the box of every word; words on one line that sit close
together are joined, since a name such as "KITCHEN/BREAKFAST ROOM" can
come in two pieces. A line is a room's name when one of its words is,
or nearly is, a room word (ROOM_WORDS), allowing for OCR's misreadings
such as "3EDROOM" or "SONSERVATORY", or when it is only an abbreviation
a firm prints in a small room ("St", "Cpd": a store); the dimensions are
looked for on
the name's own line and on up to three lines under it. OCR often drops
a decimal point, so "340m" in a room's dimensions is read as 3.40 m.
Sides outside 0.5 to 20 m are misreads. Disclaimers and totals ("Whilst
every attempt...", "675 sq.ft.") are no names: a name has at most five
words and no area.

A pass reads the plan enlarged so its longer side is at least 2,000
pixels, as the floor-area reader's first pass does (utils/floorplan_area.py).
When it leaves a named room without its dimensions, or reads fewer than
two rooms, a second pass reads it enlarged twice over, and the pass with
more rooms sized, then more rooms, is kept.

Floors come from the headings a plan prints ("GROUND FLOOR", "1st Floor",
"Floor 1"). Some firms also sum up each floor's area in a block of lines
over or under the drawing ("Ground Floor Area 390 sq ft"): lines that
state an area are no headings when plain headings are printed too, nor
when they stand one above another with no room between the first and
the last. Others print each floor's area in its heading ("GROUND FLOOR
517 sq.ft."), which then places rooms as any heading does. Floors drawn
side by side take the heading nearest across.
Floors drawn one above another take the heading on the side the firm
prints them: under each floor when any room lies above the top heading,
else over it.

Measured on 387 production plans on 27 November 2026: 371 named two
rooms or more (8 the median), 14 one and 2 none. 273 print room
dimensions, and on those 81% of the bedrooms, kitchens, living and dining
rooms and bathrooms got theirs; of the plans that gave none, a sample of
12 printed none to read. A plan takes 2.4 seconds (median), at most 4.2.
"""
import csv
import difflib
import io
import os
import re
import subprocess
from dataclasses import asdict, dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from PIL import Image

from utils.floorplan_area import MAX_ENLARGE, MAX_SIDE, OCR_SECONDS, READ_SIDE
from utils.floorplan_walls import drawing_box
from utils.photo_fingerprint import on_white

# Room words, by the kind of room they name. A name with words of more
# than one kind takes the first kind in this order: "Kitchen/Diner" is a
# kitchen, "En-suite shower room" an en-suite, "Master bedroom" a bedroom.
ROOM_WORDS: Dict[str, Tuple[str, ...]] = {
    "kitchen": ("kitchen", "kitchenette"),
    "ensuite": ("ensuite",),
    "bedroom": ("bedroom", "bed", "bedrm"),
    "bathroom": ("bathroom", "bath"),
    "shower": ("shower",),
    "wc": ("wc", "cloakroom", "cloaks", "toilet"),
    "dining": ("dining", "diner"),
    "living": ("living", "lounge", "sitting", "reception", "family", "snug", "drawing"),
    "conservatory": ("conservatory", "orangery", "sunroom"),
    "utility": ("utility", "laundry", "boot"),
    "study": ("study", "office"),
    "dressing": ("dressing",),
    "play": ("playroom", "games"),
    "loft": ("loft", "attic"),
    "garage": ("garage", "carport"),
    "store": ("store", "storage", "cupboard", "airing", "pantry", "larder"),
    "hall": ("hall", "hallway", "entrance", "lobby", "vestibule"),
    "landing": ("landing",),
    "porch": ("porch",),
}
KINDS = tuple(ROOM_WORDS)
_WORD_KIND = {word: kind for kind, words in ROOM_WORDS.items() for word in words}
NEAR_WORD = 0.8             # a word this close to a room word (difflib ratio) is that word
FUZZY_FROM = 5              # letters a word needs before it is matched loosely
NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8}
MAX_NAME_WORDS = 5
NOT_A_NAME = re.compile(r"\bsq\b|sq\.|\bapprox|\barea\b|whilst|measurements|illustrative|\bfloor\b|headroom|\bceiling",
                        re.IGNORECASE)
# A line that is only one of these names a small room: firms print "St" in a
# store or cupboard too small for the word.
ABBREVIATIONS = {"st": "store", "str": "store", "cpd": "store", "cup": "store"}
# A line that states an area: a heading such as "Ground Floor Area 390 sq ft"
# may sum up a floor rather than place it.
STATES_AREA = re.compile(r"\barea\b|\bsq\b|sq\.|\bsq(?:ft|m)\b|[m㎡]²|ft²", re.IGNORECASE)

# Floor headings: "GROUND FLOOR", "1st Floor", "Lower Ground Floor", "Floor 1".
FLOOR = re.compile(
    r"\b(lower\s*ground|upper\s*ground|ground|first|second|third|fourth|1st|2nd|3rd|4th|top|basement|"
    r"cellar|loft|attic|mezzanine)\s*floor\b|\bfloor\s*([0-4o])\b", re.IGNORECASE)
_FLOOR_NAMES = {"1st": "first", "2nd": "second", "3rd": "third", "4th": "fourth",
                "0": "ground", "o": "ground", "1": "first", "2": "second", "3": "third", "4": "fourth"}

# A room's dimensions in metres, OCR's dropped decimal point allowed:
# "3.81m x 3.00m", "3.81 x 3.00m", "3.81m (12'6") x 3.00m", "381m x 300m".
_SIDE = r"\d{1,2}[.,]\d{1,2}|\d{3,4}"
_M = r"m(?:etres?|eters?)?"
METRES = re.compile(
    rf"(?<![\d.,])({_SIDE})\s*(?:{_M})?\s*(?:max\.?\s*)?(?:\([^)]{{0,16}}\)\s*)?[x×X*]\s*({_SIDE})\s*{_M}(?![a-z])",
    re.IGNORECASE)
# In feet and inches, OCR reading a foot mark as a degree sign: "12'6" x 9'10"", "31°10"".
FEET = re.compile(
    r"(?<!\d)(\d{1,2})\s*['’°]\s*(\d{1,2})?\s*[\"”]?\s*(?:max\.?\s*)?[x×X*]\s*(\d{1,2})\s*['’°]\s*(\d{1,2})?\s*[\"”]?")
SIDE_M = (0.5, 20.0)        # a side outside this, in metres, is a misread
METRES_PER_FOOT = 0.3048
SIZE_LINES = 3              # lines under a name its dimensions may be on
JOIN_GAP = 1.5              # words this many line heights apart, or closer, on one line join
BELOW_REACH = 3.5           # line heights under a name that its dimensions may start, at most
MIN_ROOMS = 2               # a pass reading fewer rooms is read again, enlarged


@dataclass
class Line:
    """A line of text OCR read, and its box in the image's own pixels."""
    text: str
    left: float
    top: float
    right: float
    bottom: float

    @property
    def height(self) -> float:
        return max(1.0, self.bottom - self.top)

    @property
    def centre(self) -> Tuple[float, float]:
        return (self.left + self.right) / 2, (self.top + self.bottom) / 2


@dataclass
class Room:
    name: str
    kind: str
    x: float
    y: float
    number: Optional[int] = None
    size_m: Optional[Tuple[float, float]] = None
    floor: Optional[str] = None

    def as_json(self) -> Dict:
        stored = asdict(self)
        stored["size_m"] = list(self.size_m) if self.size_m else None
        return stored


@dataclass
class PlanRooms:
    """What a plan gives: its rooms, and the floor headings it prints."""
    rooms: List[Room] = field(default_factory=list)
    floors: List[str] = field(default_factory=list)
    problem: Optional[str] = None           # why there are no rooms

    @property
    def sized(self) -> int:
        return sum(1 for r in self.rooms if r.size_m)


# ---------------------------------------------------------------------------
# Words and lines
# ---------------------------------------------------------------------------


def _words(text: str) -> List[str]:
    """The words of a line, lower case, "en-suite" as one word."""
    return re.findall(r"[a-z]+", re.sub(r"en[\s-]*suite", "ensuite", text.lower()))


def word_kind(word: str) -> Optional[str]:
    """The kind of room a word names, allowing for OCR misreadings of
    longer words, or None."""
    if word in _WORD_KIND:
        return _WORD_KIND[word]
    if len(word) < FUZZY_FROM:
        return None
    best = difflib.get_close_matches(word, [w for w in _WORD_KIND if len(w) >= FUZZY_FROM], n=1, cutoff=NEAR_WORD)
    return _WORD_KIND[best[0]] if best else None


def name_kind(text: str) -> Optional[str]:
    """The kind of room a line names, or None when it is no room's name."""
    if NOT_A_NAME.search(text) or len(text.split()) > MAX_NAME_WORDS:
        return None
    bare = re.fullmatch(r"([A-Za-z]+)\.?", text.strip())
    if bare and bare.group(1).lower() in ABBREVIATIONS:
        return ABBREVIATIONS[bare.group(1).lower()]
    kinds = {k for k in (word_kind(w) for w in _words(text)) if k}
    return next((k for k in KINDS if k in kinds), None)


def name_number(text: str) -> Optional[int]:
    """A room's number: "Bedroom 2", "BED 3", "Bedroom Two"."""
    digits = re.search(r"(?<![\d.,'’°])\b(\d)\b(?![.,'’°\"”]|\s*[x×X*]|\s*m\b)", text)
    if digits:
        return int(digits.group(1))
    return next((NUMBERS[w] for w in _words(text) if w in NUMBERS), None)


def tidy_name(text: str) -> str:
    """The name as printed, without what follows it on its line (its
    dimensions), in title case."""
    cut = re.split(r"\s(?=\d+(?:[.,]\d+)?\s*(?:m\b|['’°]))", text, maxsplit=1)[0]
    cut = " ".join(re.sub(r"[^\w/&'’ -]", "", cut).split()).strip(" -/").lower()
    cut = re.sub(r"(^|[\s/&-])([a-z])", lambda m: m.group(1) + m.group(2).upper(), cut)
    return re.sub(r"\bWc\b", "WC", cut)


def floor_name(text: str) -> Optional[str]:
    """The floor a heading names: "ground", "first", "lower ground"..."""
    match = FLOOR.search(text)
    if not match:
        return None
    word = re.sub(r"\s+", " ", (match.group(1) or match.group(2)).lower())
    return _FLOOR_NAMES.get(word, word)


def _side(text: str) -> float:
    text = text.replace(",", ".")
    return float(text) if "." in text else int(text) / 100


def size_in(text: str) -> Optional[Tuple[float, float]]:
    """A room's two dimensions in metres from text: the metres the plan
    prints, else its feet and inches; None when neither reads as a room."""
    low, high = SIDE_M
    for match in METRES.finditer(text):
        a, b = (_side(x) for x in match.groups())
        if low <= a <= high and low <= b <= high:
            return round(a, 2), round(b, 2)
    for match in FEET.finditer(text):
        feet_a, inches_a, feet_b, inches_b = (int(x) if x else 0 for x in match.groups())
        if inches_a > 11 or inches_b > 11:
            continue
        a = (feet_a + inches_a / 12) * METRES_PER_FOOT
        b = (feet_b + inches_b / 12) * METRES_PER_FOOT
        if low <= a <= high and low <= b <= high:
            return round(a, 2), round(b, 2)
    return None


def join_lines(lines: Sequence[Line]) -> List[Line]:
    """Lines on one level whose ends are close together, joined left to
    right: OCR in scattered-text mode splits "KITCHEN/BREAK" from "AST ROOM"."""
    pending = sorted(lines, key=lambda line: (line.left, line.top))
    joined: List[Line] = []
    for line in pending:
        for other in joined:
            same_level = abs(other.centre[1] - line.centre[1]) <= 0.5 * min(other.height, line.height)
            if same_level and 0 <= line.left - other.right <= JOIN_GAP * max(other.height, line.height):
                other.text = f"{other.text} {line.text}"
                other.right = max(other.right, line.right)
                other.top, other.bottom = min(other.top, line.top), max(other.bottom, line.bottom)
                break
        else:
            joined.append(Line(line.text, line.left, line.top, line.right, line.bottom))
    return sorted(joined, key=lambda line: (line.top, line.left))


def _below(name: Line, lines: Sequence[Line]) -> List[Line]:
    """The lines under a name, nearest first, that overlap it across and
    start within BELOW_REACH line heights of it."""
    reach = name.bottom + BELOW_REACH * name.height
    under = [line for line in lines
             if line is not name and name.top < line.top <= reach
             and line.left < name.right + name.height and line.right > name.left - name.height]
    return sorted(under, key=lambda line: line.top)[:SIZE_LINES]


Box = Tuple[float, float, float, float]       # left, top, right, bottom


def floor_headings(found: Sequence[Tuple[str, Tuple[float, float], bool]],
                   rooms: Sequence[Tuple[float, float]]) -> List[Tuple[str, Tuple[float, float]]]:
    """The headings that place rooms, from (floor, place, whether the line
    states an area) of every line naming a floor: lines that state an area
    sum the floors up, rather than head them, when plain headings are
    printed too, or when they stand one above another with no room
    between the first and the last."""
    plain = [(name, place) for name, place, area in found if not area]
    stated = [(name, place) for name, place, area in found if area]
    if plain or not stated:
        return plain
    xs, ys = [p[0] for _, p in stated], [p[1] for _, p in stated]
    stacked = len(stated) > 1 and max(xs) - min(xs) < max(ys) - min(ys)
    if stacked and not any(min(ys) < y < max(ys) for _, y in rooms):
        return []
    return stated


def floors_of(rooms: Sequence[Tuple[float, float]], headings: Sequence[Tuple[str, Tuple[float, float]]]
              ) -> List[Optional[str]]:
    """The floor of each room, from where the floor headings lie. With one
    heading, every room is on it. Floors drawn side by side: the heading
    nearest across. Floors drawn one above another: a firm prints every
    heading on the same side of its floor, so when a room lies above the
    top heading the headings are under their floors, and a room is on the
    first heading below it; else on the last heading above it."""
    if not headings:
        return [None] * len(rooms)
    if len(headings) == 1:
        return [headings[0][0]] * len(rooms)
    xs, ys = [h[1][0] for h in headings], [h[1][1] for h in headings]
    if max(xs) - min(xs) >= max(ys) - min(ys):
        return [min(headings, key=lambda h: abs(h[1][0] - x))[0] for x, _ in rooms]
    ordered = sorted(headings, key=lambda h: h[1][1])
    under = any(y < ordered[0][1][1] for _, y in rooms)
    floors = []
    for _, y in rooms:
        if under:
            floors.append(next((h[0] for h in ordered if h[1][1] > y), ordered[-1][0]))
        else:
            floors.append(next((h[0] for h in reversed(ordered) if h[1][1] < y), ordered[0][0]))
    return floors


def rooms_from_lines(lines: Sequence[Line], box: Optional[Box] = None) -> PlanRooms:
    """The rooms the lines of a plan name, placed in the drawing's box
    (utils/floorplan_walls.py, drawing_box(); the lines' own extent when
    None)."""
    lines = join_lines([line for line in lines if line.text.strip()])
    if not lines:
        return PlanRooms(problem="OCR read no text")
    left, top, right, bottom = box or (min(x.left for x in lines), min(x.top for x in lines),
                                       max(x.right for x in lines), max(x.bottom for x in lines))
    width, height = max(1.0, right - left), max(1.0, bottom - top)

    def place(line: Line) -> Tuple[float, float]:
        cx, cy = line.centre
        return round((cx - left) / width, 3), round((cy - top) / height, 3)

    found = [(floor_name(line.text), place(line), bool(STATES_AREA.search(line.text)))
             for line in lines if floor_name(line.text)]
    names = [(line, name_kind(line.text)) for line in lines]
    names = [(line, kind) for line, kind in names if kind]
    named = {id(line) for line, _ in names}
    rooms: List[Room] = []
    for line, kind in names:
        text = line.text
        for under in _below(line, lines):
            if id(under) in named:
                break
            text = f"{text} {under.text}"
        x, y = place(line)
        rooms.append(Room(tidy_name(line.text) or kind, kind, x, y, name_number(line.text), size_in(text)))
    places = [(r.x, r.y) for r in rooms]
    headings = floor_headings(found, places)
    for room, floor in zip(rooms, floors_of(places, headings)):
        room.floor = floor
    floors = list(dict.fromkeys(name for name, _ in headings))
    if not rooms:
        return PlanRooms(floors=floors, problem=f"no room name read in {len(lines)} line(s) of text")
    return PlanRooms(rooms, floors)


# ---------------------------------------------------------------------------
# OCR
# ---------------------------------------------------------------------------


def ocr_lines(data: bytes, enlarge: float = 1.0) -> Tuple[List[Line], Optional[Box]]:
    """The lines Tesseract reads on an image file's bytes, in the image's
    own pixels, and the drawing's box (drawing_box()).
    The image is laid on white, turned to greyscale and enlarged so its
    longer side is at least READ_SIDE, and at least `enlarge` times.
    Raises when the bytes are not an image, or Tesseract is missing or
    fails."""
    with Image.open(io.BytesIO(data)) as image:
        image.load()
        grey = on_white(image).convert("L")
    box = drawing_box(grey)
    longer = max(grey.size)
    scale = min(max(enlarge, min(READ_SIDE / longer, MAX_ENLARGE)), MAX_SIDE / longer)
    work = grey.resize((round(grey.width * scale), round(grey.height * scale)), Image.LANCZOS) if scale > 1 else grey
    scale = scale if scale > 1 else 1.0
    png = io.BytesIO()
    work.save(png, format="PNG")
    result = subprocess.run(
        ["tesseract", "stdin", "stdout", "--psm", "11", "-l", "eng", "tsv"],
        input=png.getvalue(), capture_output=True, timeout=OCR_SECONDS, check=True,
        env={**os.environ, "OMP_THREAD_LIMIT": "1"},
    )
    return words_to_lines(result.stdout.decode("utf-8", errors="replace"), scale), box


def words_to_lines(tsv: str, scale: float = 1.0) -> List[Line]:
    """Tesseract's TSV output as lines of words, boxes divided by scale."""
    grouped: Dict[Tuple[str, str, str], List[Dict]] = {}
    for row in csv.DictReader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE):
        if row.get("level") == "5" and (row.get("text") or "").strip():
            grouped.setdefault((row["block_num"], row["par_num"], row["line_num"]), []).append(row)
    lines = []
    for words in grouped.values():
        left = min(int(w["left"]) for w in words)
        top = min(int(w["top"]) for w in words)
        right = max(int(w["left"]) + int(w["width"]) for w in words)
        bottom = max(int(w["top"]) + int(w["height"]) for w in words)
        lines.append(Line(" ".join(w["text"] for w in words), left / scale, top / scale, right / scale, bottom / scale))
    return lines


def read_rooms(data: bytes) -> PlanRooms:
    """The rooms of a plan image (see the module docstring). Raises as
    ocr_lines() does."""
    lines, box = ocr_lines(data)
    first = rooms_from_lines(lines, box)
    if len(first.rooms) >= MIN_ROOMS and first.sized == len(first.rooms):
        return first
    lines, box = ocr_lines(data, enlarge=2.0)
    second = rooms_from_lines(lines, box)
    return max((first, second), key=lambda p: (p.sized, len(p.rooms)))
