"""
The Rightmove searches of the daily scrape (FR-10.7, FR-10.8).

A search is a definition, not a URL: the area, Rightmove's region ID, the
price cap, the bedrooms and the property types. An area may have several,
told apart by name ("Reading", "Reading-2-bed-semis"); the name is the
area when none is given. A search with notify off is quiet: its listings
are stored and left out of the daily email. build_url() turns one into the search URL, with the filters every search shares written
once in SHARED_FILTERS, and urllib.parse.urlencode doing the escaping.
The URL keeps displayLocationIdentifier ("Reading.html"), because
scraper/utils_pom/url_utils.py reads the town from it.

The definitions are the rows of search_areas (Alembic 030, seeded with
the six searches of 20 Nov 2026), which the daily scrape reads when it
starts (db/repositories/search_areas.py) and the API lists and changes
(/api/search-areas). SearchDefinition holds the rules a row must follow;
the table's checks are the same.

A region ID follows no rule from the town name. Copy it once from a
Rightmove search URL: locationIdentifier=REGION%5E1114 is region 1114.
The search results page adds the page index itself
(scraper/pages/search_results_page.py), so a built URL has none.
"""
import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlencode

SEARCH_BASE_URL = "https://www.rightmove.co.uk/property-for-sale/find.html"

# Rightmove's propertyTypes values.
KNOWN_PROPERTY_TYPES = frozenset({
    "detached", "semi-detached", "terraced", "flat", "bungalow", "land", "park-home",
})
HOUSE_TYPES: Tuple[str, ...] = ("detached", "semi-detached", "terraced", "bungalow", "park-home")

# What every search asks for besides its own area, cap, bedrooms and
# types: exactly the area, sale listings including Sold STC, freehold
# and leasehold, newest first, no retirement or shared-ownership homes.
SHARED_FILTERS: Dict[str, str] = {
    "radius": "0.0",
    "_includeSSTC": "on",
    "includeSSTC": "true",
    "tenureTypes": "FREEHOLD,LEASEHOLD",
    "sortType": "6",
    "channel": "BUY",
    "transactionType": "BUY",
    "dontShow": "retirement,sharedOwnership",
}

# "Reading", "Milton-Keynes": the part of displayLocationIdentifier before ".html".
_AREA = re.compile(r"^[A-Za-z][A-Za-z-]*$")
# A search's own name, in the API's path: an area's characters and digits.
_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9-]*$")

PAGE_SIZE = 24
MAX_PAGES = 50  # Maximum pages to scrape per search URL


@dataclass(frozen=True)
class SearchDefinition:
    area: str
    region_id: int
    max_price: int
    min_bedrooms: int = 3
    property_types: Tuple[str, ...] = HOUSE_TYPES
    enabled: bool = True
    max_bedrooms: Optional[int] = None      # None: no upper limit
    name: Optional[str] = None              # None: the area
    notify: bool = True                     # False: collected, and not in the daily email

    def __post_init__(self):
        if self.name is None:
            object.__setattr__(self, "name", self.area)
        object.__setattr__(self, "property_types", tuple(self.property_types))
        if not isinstance(self.area, str) or not _AREA.match(self.area):
            raise ValueError(f"Not an area name Rightmove uses in its URLs: {self.area!r}")
        if not isinstance(self.name, str) or not _NAME.match(self.name):
            raise ValueError(f"A search's name is letters, digits and hyphens, a letter first: {self.name!r}")
        for name in ("region_id", "max_price"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{name} must be a positive whole number: {value!r}")
        if isinstance(self.min_bedrooms, bool) or not isinstance(self.min_bedrooms, int) \
                or not 0 <= self.min_bedrooms <= 10:
            raise ValueError(f"min_bedrooms must be from 0 to 10: {self.min_bedrooms!r}")
        if self.max_bedrooms is not None and (
                isinstance(self.max_bedrooms, bool) or not isinstance(self.max_bedrooms, int)
                or not self.min_bedrooms <= self.max_bedrooms <= 10):
            raise ValueError(f"max_bedrooms must be from min_bedrooms to 10: {self.max_bedrooms!r}")
        if not self.property_types:
            raise ValueError("A search needs at least one property type")
        unknown = set(self.property_types) - KNOWN_PROPERTY_TYPES
        if unknown:
            raise ValueError(f"Unknown property types: {', '.join(sorted(unknown))}")

    @property
    def description(self) -> str:
        types = "houses" if tuple(self.property_types) == HOUSE_TYPES else ", ".join(self.property_types)
        beds = (f"{self.min_bedrooms}+" if self.max_bedrooms is None
                else f"{self.min_bedrooms}" if self.max_bedrooms == self.min_bedrooms
                else f"{self.min_bedrooms}-{self.max_bedrooms}")
        return f"{self.area} - {types}, {beds} beds, max £{self.max_price:,}"


def build_url(search: SearchDefinition) -> str:
    """The Rightmove search URL of a definition, in the order Rightmove's
    own search form writes it."""
    filters = SHARED_FILTERS
    params = [
        ("useLocationIdentifier", "true"),
        ("locationIdentifier", f"REGION^{search.region_id}"),
        ("radius", filters["radius"]),
        ("maxPrice", str(search.max_price)),
        ("minBedrooms", str(search.min_bedrooms)),
        *([("maxBedrooms", str(search.max_bedrooms))] if search.max_bedrooms is not None else []),
        ("_includeSSTC", filters["_includeSSTC"]),
        ("includeSSTC", filters["includeSSTC"]),
        ("tenureTypes", filters["tenureTypes"]),
        ("sortType", filters["sortType"]),
        ("channel", filters["channel"]),
        ("transactionType", filters["transactionType"]),
        ("displayLocationIdentifier", f"{search.area}.html"),
        ("dontShow", filters["dontShow"]),
        ("propertyTypes", ",".join(search.property_types)),
    ]
    return f"{SEARCH_BASE_URL}?{urlencode(params)}"


def get_enabled_urls(searches: List[SearchDefinition]) -> List[Dict]:
    """The enabled searches as the scraper reads them: url, enabled and
    description, plus the area and the name."""
    return [
        {"url": build_url(s), "enabled": True, "description": s.description, "area": s.area, "name": s.name}
        for s in searches
        if s.enabled
    ]
