"""
House numbers and street names in listing addresses (FR-4.3, FR-8.5 to
FR-8.7).

Rightmove's display address starts with the street, and sometimes with a
house number: "67 Cumberland Road, Reading, RG1 3JT". The scraper stores
that first part as addresses.building. These helpers split the number
from the street, as Land Registry's PAON (house number or name) and
street, and compare streets written differently by two agents
("Tyle Rd" and "Tyle Road").
"""
import re
from typing import Optional, Tuple

# "67", "14a", "12-14" at the start, followed by the street.
_LEADING_NUMBER = re.compile(
    r"^\s*(\d+\s*[a-z]?(?:\s*-\s*\d+\s*[a-z]?)?)(?=[\s,])[\s,]+(.*\S)\s*$",
    re.IGNORECASE,
)

# The last word of a street name, abbreviated -> written out. Only the
# last word, so "St Peters Road" keeps its "St".
_STREET_TYPES = {
    "rd": "road", "st": "street", "ave": "avenue", "av": "avenue",
    "cl": "close", "dr": "drive", "ln": "lane", "cres": "crescent",
    "cresc": "crescent", "gdns": "gardens", "ct": "court", "pl": "place",
    "sq": "square", "ter": "terrace", "terr": "terrace", "pk": "park",
    "grn": "green", "hl": "hill", "wy": "way", "mws": "mews",
}


def split_house_number(building: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    """(PAON, street) from the first part of a display address.

    '67 Cumberland Road' -> ('67', 'Cumberland Road'),
    '14a Tyle Rd' -> ('14A', 'Tyle Rd'), 'Tyle Road' -> (None, 'Tyle Road').
    A number followed by no real street name is not taken as a house
    number.
    """
    if not building or not building.strip():
        return None, None
    text = building.strip()
    match = _LEADING_NUMBER.match(text)
    if match and re.search(r"[a-z]{3}", match.group(2), re.IGNORECASE):
        return normalise_house_number(match.group(1)), match.group(2).strip(" ,")
    return None, text


def normalise_house_number(number: Optional[str]) -> Optional[str]:
    """'14 a' -> '14A', ' 12 - 14 ' -> '12-14'; None for nothing."""
    if number is None:
        return None
    value = re.sub(r"\s+", "", str(number)).upper()
    return value or None


def normalise_street(street: Optional[str]) -> Optional[str]:
    """A street name for comparison: no house number, lower case, no
    punctuation, the street type written out. None when there is no
    street."""
    _, name = split_house_number(street)
    if not name:
        return None
    words = re.sub(r"[^\w\s]", "", name.casefold()).split()
    if not words:
        return None
    words[-1] = _STREET_TYPES.get(words[-1], words[-1])
    return " ".join(words)


def normalise_postcode(postcode: Optional[str]) -> Optional[str]:
    """'rg30 4tf' -> 'RG304TF'; None for nothing."""
    if not postcode:
        return None
    value = re.sub(r"\s+", "", postcode).upper()
    return value or None
