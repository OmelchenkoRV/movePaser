"""
Unit tests for the search definitions and the URL builder (FR-10.7,
AC-39). TODAY holds the six search URLs as they were written by hand
before the builder, copied from scraper/search_urls.py. The definitions
are now the seed of search_areas (Alembic 030, FR-10.8).
"""
import importlib.util
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from scraper.search_urls import (
    HOUSE_TYPES, KNOWN_PROPERTY_TYPES, SHARED_FILTERS, SearchDefinition, build_url, get_enabled_urls,
)
from scraper.utils_pom.url_utils import extract_town_from_url

pytestmark = [pytest.mark.unit]

TODAY = {
    "Stevenage": (
        "https://www.rightmove.co.uk/property-for-sale/find.html?useLocationIdentifier=true&locationIden"
        "tifier=REGION%5E1263&radius=0.0&maxPrice=400000&minBedrooms=3&_includeSSTC=on&includeSSTC=true&"
        "tenureTypes=FREEHOLD%2CLEASEHOLD&sortType=6&channel=BUY&transactionType=BUY&displayLocationIden"
        "tifier=Stevenage.html&dontShow=retirement%2CsharedOwnership&propertyTypes=detached%2Csemi-detac"
        "hed%2Cterraced%2Cbungalow%2Cpark-home&index=0"
    ),
    "Woking": (
        "https://www.rightmove.co.uk/property-for-sale/find.html?useLocationIdentifier=true&locationIden"
        "tifier=REGION%5E1474&radius=0.0&maxPrice=400000&minBedrooms=3&_includeSSTC=on&includeSSTC=true&"
        "tenureTypes=FREEHOLD%2CLEASEHOLD&sortType=6&channel=BUY&transactionType=BUY&displayLocationIden"
        "tifier=Woking.html&dontShow=retirement%2CsharedOwnership&propertyTypes=detached%2Csemi-detached"
        "%2Cterraced%2Cbungalow%2Cpark-home&index=0"
    ),
    "Reading": (
        "https://www.rightmove.co.uk/property-for-sale/find.html?searchLocation=Reading%2C+Berkshire&use"
        "LocationIdentifier=true&locationIdentifier=REGION%5E1114&radius=0.0&maxPrice=400000&minBedrooms"
        "=3&_includeSSTC=on&includeSSTC=true&tenureTypes=FREEHOLD%2CLEASEHOLD&sortType=6&channel=BUY&tra"
        "nsactionType=BUY&displayLocationIdentifier=Reading.html&dontShow=retirement%2CsharedOwnership&p"
        "ropertyTypes=detached%2Csemi-detached%2Cterraced%2Cbungalow%2Cpark-home"
    ),
    "Epsom": (
        "https://www.rightmove.co.uk/property-for-sale/find.html?useLocationIdentifier=true&locationIden"
        "tifier=REGION%5E488&radius=0.0&maxPrice=450000&minBedrooms=3&_includeSSTC=on&includeSSTC=true&t"
        "enureTypes=FREEHOLD%2CLEASEHOLD&sortType=6&channel=BUY&transactionType=BUY&displayLocationIdent"
        "ifier=Epsom.html&dontShow=retirement%2CsharedOwnership&propertyTypes=detached%2Csemi-detached%2"
        "Cterraced%2Cbungalow%2Cpark-home&index=0"
    ),
    "Guildford": (
        "https://www.rightmove.co.uk/property-for-sale/find.html?useLocationIdentifier=true&locationIden"
        "tifier=REGION%5E580&radius=0.0&maxPrice=400000&minBedrooms=3&_includeSSTC=on&includeSSTC=true&t"
        "enureTypes=FREEHOLD%2CLEASEHOLD&sortType=6&channel=BUY&transactionType=BUY&displayLocationIdent"
        "ifier=Guildford.html&dontShow=retirement%2CsharedOwnership&propertyTypes=detached%2Csemi-detach"
        "ed%2Cterraced%2Cbungalow%2Cpark-home&index=0"
    ),
    "Chelmsford": (
        "https://www.rightmove.co.uk/property-for-sale/find.html?useLocationIdentifier=true&locationIden"
        "tifier=REGION%5E307&radius=0.0&maxPrice=400000&minBedrooms=3&_includeSSTC=on&includeSSTC=true&t"
        "enureTypes=FREEHOLD%2CLEASEHOLD&sortType=6&channel=BUY&transactionType=BUY&displayLocationIdent"
        "ifier=Chelmsford.html&dontShow=retirement%2CsharedOwnership&propertyTypes=detached%2Csemi-detac"
        "hed%2Cterraced%2Cbungalow%2Cpark-home"
    ),
}

def _revision_030():
    path = Path(__file__).resolve().parents[3] / "alembic" / "versions" / "030_add_search_areas.py"
    spec = importlib.util.spec_from_file_location("revision_030", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


REVISION_030 = _revision_030()
SEARCHES = [SearchDefinition(area, region_id=region, max_price=cap) for area, region, cap in REVISION_030.SEED]

# AC-39 leaves these aside: the page index, which the search results page
# adds itself, and the search box's label, which only Reading's URL had.
SET_ASIDE = {"index", "searchLocation"}


def _query(url):
    parsed = urlparse(url)
    return (parsed.scheme, parsed.netloc, parsed.path), {
        k: v for k, v in parse_qs(parsed.query, keep_blank_values=True).items() if k not in SET_ASIDE}


def test_ac39_there_is_a_definition_for_each_search_of_today():
    assert [s.area for s in SEARCHES] == list(TODAY)


def test_the_table_s_rules_are_the_definition_s():
    assert set(REVISION_030.PROPERTY_TYPES) == KNOWN_PROPERTY_TYPES
    assert tuple(REVISION_030.HOUSE_TYPES) == HOUSE_TYPES


@pytest.mark.parametrize("search", SEARCHES, ids=lambda s: s.area)
def test_ac39_each_built_url_asks_what_today_s_url_asks(search):
    assert _query(build_url(search)) == _query(TODAY[search.area])


@pytest.mark.parametrize("search", SEARCHES, ids=lambda s: s.area)
def test_the_town_is_still_read_from_the_url(search):
    assert extract_town_from_url(build_url(search)) == search.area


def test_the_url_is_escaped_as_rightmove_writes_it():
    url = build_url(SearchDefinition("Reading", region_id=1114, max_price=400_000))
    assert "locationIdentifier=REGION%5E1114" in url
    assert "propertyTypes=detached%2Csemi-detached%2Cterraced%2Cbungalow%2Cpark-home" in url
    assert "displayLocationIdentifier=Reading.html" in url
    assert "index=" not in url                     # the search results page adds it


def test_a_definition_sets_only_its_own_fields():
    url = build_url(SearchDefinition("Milton-Keynes", region_id=99, max_price=325_000, min_bedrooms=2,
                                     property_types=("flat",)))
    _, query = _query(url)
    assert query["maxPrice"] == ["325000"] and query["minBedrooms"] == ["2"]
    assert query["propertyTypes"] == ["flat"]
    assert query["displayLocationIdentifier"] == ["Milton-Keynes.html"]
    shared = {k: [v] for k, v in SHARED_FILTERS.items()}
    assert shared.items() <= query.items()


def test_a_second_search_of_an_area_has_its_own_name_and_an_upper_limit():
    search = SearchDefinition("Reading", region_id=1114, max_price=400_000, min_bedrooms=2, max_bedrooms=2,
                              property_types=("semi-detached",), name="Reading-2-bed-semis")
    url = build_url(search)
    _, query = _query(url)
    assert (query["minBedrooms"], query["maxBedrooms"]) == (["2"], ["2"])
    assert query["propertyTypes"] == ["semi-detached"]
    assert extract_town_from_url(url) == "Reading"                # the area's, not the name
    assert search.description == "Reading - semi-detached, 2 beds, max £400,000"


def test_a_search_is_named_after_its_area_and_has_no_upper_limit_by_default():
    search = SearchDefinition("Reading", region_id=1114, max_price=400_000)
    assert (search.name, search.max_bedrooms) == ("Reading", None)
    assert "maxBedrooms" not in build_url(search)
    upto = SearchDefinition("Reading", region_id=1114, max_price=400_000, min_bedrooms=2, max_bedrooms=3)
    assert upto.description == "Reading - houses, 2-3 beds, max £400,000"


def test_the_scraper_gets_the_enabled_searches():
    searches = [SearchDefinition("Woking", region_id=1474, max_price=400_000),
                SearchDefinition("Epsom", region_id=488, max_price=450_000, enabled=False)]
    assert get_enabled_urls(searches) == [{
        "url": build_url(searches[0]), "enabled": True, "area": "Woking", "name": "Woking",
        "description": "Woking - houses, 3+ beds, max £400,000",
    }]
    assert get_enabled_urls([]) == []


def test_property_types_from_the_database_are_a_list():
    search = SearchDefinition("Reading", region_id=1114, max_price=400_000, property_types=["flat", "terraced"])
    assert search.property_types == ("flat", "terraced")
    assert "propertyTypes=flat%2Cterraced" in build_url(search)


@pytest.mark.parametrize("changes, problem", [
    (dict(area="Reading, Berkshire"), "area"),
    (dict(area=""), "area"),
    (dict(region_id=0), "region_id"),
    (dict(region_id="1114"), "region_id"),
    (dict(max_price=-1), "max_price"),
    (dict(max_price=True), "max_price"),
    (dict(min_bedrooms=11), "min_bedrooms"),
    (dict(max_bedrooms=2), "max_bedrooms"),                       # under the minimum, 3
    (dict(max_bedrooms=11), "max_bedrooms"),
    (dict(max_bedrooms=True), "max_bedrooms"),
    (dict(name="2 bed semis"), "name"),
    (dict(name=""), "name"),
    (dict(property_types=()), "property type"),
    (dict(property_types=("castle",)), "castle"),
])
def test_a_definition_that_rightmove_would_not_take_is_refused(changes, problem):
    fields = dict(area="Reading", region_id=1114, max_price=400_000, min_bedrooms=3, property_types=HOUSE_TYPES)
    fields.update(changes)
    with pytest.raises(ValueError, match=problem):
        SearchDefinition(**fields)
