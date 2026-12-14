"""
Floor sizes (FR-4.3, FR-4.14): read together with their unit, stored in
square feet, and checked for sense against the number of bedrooms.

Rightmove shows a size as "928 sq ft" with "86 sq m" under it, and keeps
the same figures in the page model's sizings list, one entry per unit.
The agent types the figure by hand, so it can be in the wrong unit:
square metres typed into the square-feet box give "81 sq ft" for a
three-bedroom house.

A size is plausible when it lies between 100 and 1,500 square feet for
each room, counting the bedrooms and one more room for the living space:
400 to 6,000 sq ft for three bedrooms, 100 to 1,500 for a studio. With
the bedrooms unknown only the lower bound of a studio applies. Square
metres in the square-feet box land below the lower bound, and a plot
given in acres, or a figure with a digit too many, above the upper one.
An implausible size is stored as unknown, and so is a range
("850 - 1,100 sq ft"), which is a listing for several homes.

Revision 032 applies the same bounds to the stored sizes in SQL; a change
to them here does not change what it did.
"""
import re
from typing import Any, Iterable, List, Optional, Sequence, Tuple

SQ_FT_PER_SQ_M = 1 / 0.3048 ** 2        # 10.7639...: a foot is 0.3048 m
MIN_SQ_FT_PER_ROOM = 100
MAX_SQ_FT_PER_ROOM = 1500
MAX_STORED_SIZE = 99_999                # listing_snapshots.size < 100000 (revision 027)

SQ_FT = "sqft"
SQ_M = "sqm"

_NUMBER = r"\d[\d,]*(?:\.\d+)?"
_FEET = r"sq\.?\s*f(?:ee)?t\.?|square\s+f(?:ee|oo)t|ft²"
_METRES = r"sq\.?\s*m(?:etres?|eters?)?\.?|square\s+met(?:re|er)s?|m²"

# A number with its unit, and the low end before it when the text gives a
# range: "1,101 sq ft", "86 sq m", "850 - 1,100 sq ft".
SIZE_PATTERN = re.compile(
    rf"(?:(?P<low>{_NUMBER})\s*(?:-|–|to)\s*)?(?P<number>{_NUMBER})\s*"
    rf"(?:(?P<feet>{_FEET})|(?P<metres>{_METRES}))(?![a-z])",
    re.IGNORECASE,
)


def _number(value: Any) -> Optional[float]:
    """A number from an int, a float or a text such as '1,101'; None otherwise."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str) and re.fullmatch(_NUMBER, value.strip()):
        return float(value.strip().replace(",", ""))
    return None


def to_square_feet(value: float, unit: str) -> int:
    """85 sq m -> 915; square feet are only rounded."""
    return round(value * SQ_FT_PER_SQ_M) if unit == SQ_M else round(value)


def parse_size(text: Any) -> Optional[int]:
    """Square feet from the first size with a unit in the text:
    '928 sq ft' -> 928, '85 sq m' -> 915. None for a text with no size
    ('Ask agent'), for a range and for zero."""
    if not isinstance(text, str):
        return None
    m = SIZE_PATTERN.search(text)
    if not m:
        return None
    number = _number(m.group("number"))
    low = _number(m.group("low")) if m.group("low") else number
    if not number or low != number:
        return None
    return to_square_feet(number, SQ_FT if m.group("feet") else SQ_M)


def size_from_sizings(sizings: Iterable[Any]) -> Optional[int]:
    """Square feet from the page model's sizings: entries such as
    {"unit": "sqft", "minimumSize": 928, "maximumSize": 928}. The
    square-feet entry is Rightmove's own figure, so it comes first; the
    square-metre entry is used when it is missing. None when neither is
    there, for a range and for zero. A missing maximum means a single
    figure."""
    by_unit = {s.get("unit"): s for s in sizings if isinstance(s, dict)}
    for unit in (SQ_FT, SQ_M):
        entry = by_unit.get(unit)
        if entry is None:
            continue
        low, high = _number(entry.get("minimumSize")), _number(entry.get("maximumSize"))
        if not high:
            high = low
        if not low:
            low = high
        if not low or low != high:
            return None
        return to_square_feet(low, unit)
    return None


def bedroom_count(bedrooms: Any) -> Optional[int]:
    """3 or '3' -> 3, 'Studio' -> 0; None when unknown."""
    if isinstance(bedrooms, bool):
        return None
    if isinstance(bedrooms, int):
        return bedrooms if bedrooms >= 0 else None
    text = str(bedrooms or "")
    m = re.search(r"\d+", text)
    if m:
        return int(m.group(0))
    if "studio" in text.lower():
        return 0
    return None


def plausible_range(bedrooms: Any) -> Tuple[int, int]:
    """The lowest and highest plausible size in square feet."""
    count = bedroom_count(bedrooms)
    if count is None:
        return MIN_SQ_FT_PER_ROOM, MAX_STORED_SIZE
    rooms = count + 1
    return MIN_SQ_FT_PER_ROOM * rooms, min(MAX_SQ_FT_PER_ROOM * rooms, MAX_STORED_SIZE)


def is_plausible(size: int, bedrooms: Any) -> bool:
    low, high = plausible_range(bedrooms)
    return low <= size <= high


def trusted_size(size: Any, bedrooms: Any) -> Optional[int]:
    """The size when it is known and plausible, else None."""
    if isinstance(size, bool) or not isinstance(size, int) or not is_plausible(size, bedrooms):
        return None
    return size


def preferred_size(measured: Any, size: Any, bedrooms: Any) -> Optional[int]:
    """FR-4.14: the floor area printed on the listing's floorplan
    (FR-7.19) when it is plausible, else the agent's size when that is.
    The agent types the size by hand and sometimes counts a garage or an
    outbuilding in it."""
    return trusted_size(measured, bedrooms) or trusted_size(size, bedrooms)


def listing_sizes(measured: Any, living: Any, size: Any, bedrooms: Any, gross: Any = None) -> List[int]:
    """FR-4.14: the figures a listing's size may be, each when plausible.
    With a size from its floorplans (FR-7.19): the printed total, the
    living area, the total less the garage and porch (Alembic 043), and
    the total with the garage when the plan prints it apart (gross), since
    some plans count the garage in their total and others leave it out, and
    agents' sizes go either way. Else the agent's size. Empty when none is
    known."""
    plan = [s for s in (trusted_size(measured, bedrooms), trusted_size(living, bedrooms),
                        trusted_size(gross, bedrooms)) if s]
    if plan:
        return sorted(set(plan))
    agent = trusted_size(size, bedrooms)
    return [agent] if agent else []


def sizes_agree(a: Sequence[int], b: Sequence[int], tolerance: float) -> bool:
    """Whether any figure of one listing's size is within tolerance of
    any of the other's (listing_sizes); true when either is unknown."""
    if not a or not b:
        return True
    return any(abs(x - y) <= tolerance * max(x, y) for x in a for y in b)
