"""
The Rightmove searches of the daily scrape (FR-10.7).

A search is a definition, not a URL: the area, Rightmove's region ID, the
price cap, the minimum bedrooms and the property types. build_url() turns
one into the search URL, with the filters every search shares written
once in SHARED_FILTERS, and urllib.parse.urlencode doing the escaping.
The URL keeps displayLocationIdentifier ("Reading.html"), because
scraper/utils_pom/url_utils.py reads the town from it.

A region ID follows no rule from the town name. Copy it once from a
Rightmove search URL: locationIdentifier=REGION%5E1114 is region 1114.

To add a search, add a SearchDefinition to SEARCHES; to pause one, give it
enabled=False. The search results page adds the page index itself
(scraper/pages/search_results_page.py), so a built URL has none.
"""
import re
from dataclasses import dataclass
from typing import Dict, List, Tuple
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

    def __post_init__(self):
        if not _AREA.match(self.area):
            raise ValueError(f"Not an area name Rightmove uses in its URLs: {self.area!r}")
        for name in ("region_id", "max_price"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{name} must be a positive whole number: {value!r}")
        if isinstance(self.min_bedrooms, bool) or not isinstance(self.min_bedrooms, int) \
                or not 0 <= self.min_bedrooms <= 10:
            raise ValueError(f"min_bedrooms must be from 0 to 10: {self.min_bedrooms!r}")
        if not self.property_types:
            raise ValueError("A search needs at least one property type")
        unknown = set(self.property_types) - KNOWN_PROPERTY_TYPES
        if unknown:
            raise ValueError(f"Unknown property types: {', '.join(sorted(unknown))}")

    @property
    def description(self) -> str:
        types = "houses" if tuple(self.property_types) == HOUSE_TYPES else ", ".join(self.property_types)
        return f"{self.area} - {types}, {self.min_bedrooms}+ beds, max £{self.max_price:,}"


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


SEARCHES: List[SearchDefinition] = [
    SearchDefinition("Stevenage", region_id=1263, max_price=400_000),
    SearchDefinition("Woking", region_id=1474, max_price=400_000),
    SearchDefinition("Reading", region_id=1114, max_price=400_000),
    SearchDefinition("Epsom", region_id=488, max_price=450_000),
    SearchDefinition("Guildford", region_id=580, max_price=400_000),
    SearchDefinition("Chelmsford", region_id=307, max_price=400_000),
]


def get_enabled_urls(searches: List[SearchDefinition] = None) -> List[Dict]:
    """The enabled searches as the scraper reads them: url, enabled and
    description, plus the area."""
    return [
        {"url": build_url(s), "enabled": True, "description": s.description, "area": s.area}
        for s in (SEARCHES if searches is None else searches)
        if s.enabled
    ]


def get_url_count() -> int:
    """Number of enabled searches."""
    return len(get_enabled_urls())
