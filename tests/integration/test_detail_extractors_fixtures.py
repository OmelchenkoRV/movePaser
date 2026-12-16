"""
Every detail-page extractor in a real browser, against the saved Rightmove
pages in tests/fixtures/rightmove/ (FR-2, FR-4.3, FR-9): address, rooms,
type, size, tenure, council tax band, coordinates, dates, description,
photos, price and its qualifier, the status lozenge, and the "is this a
property page" signal. The values are what the pages show; when Rightmove
changes its page format, save new pages (the fixtures' README) and update
them here.

Search-result cards are read from a small page written in Rightmove's
card markup: the parsing of price and status is the code under test, not
Rightmove's layout.

Network requests are blocked. Set CHROMIUM_EXECUTABLE to use a browser
other than the one `playwright install chromium` provides.
"""
import gzip
import os
from pathlib import Path

import pytest

from scraper.extractors.address import extract_address
from scraper.extractors.attributes import extract_council_tax_band, extract_size, extract_tenure
from scraper.extractors.coordinates import extract_coordinates
from scraper.extractors.dates import extract_added_on, extract_reduced_on
from scraper.extractors.description import extract_description
from scraper.extractors.images import extract_images
from scraper.extractors.info_reel import extract_bathrooms, extract_bedrooms, extract_property_type
from scraper.extractors.price import extract_price, extract_price_qualifier
from scraper.extractors.status import extract_status
from scraper.pages.search_results_page import SearchResultsPage
from scraper.utils_pom.page_signals import has_property_details

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "rightmove"

# name: (street, bedrooms, bathrooms, type, size sq ft, tenure, council tax, price, qualifier, status,
#        added on, reduced on, latitude, longitude, description starts)
PAGES = {
    "available": ("Heron Way, Reading, Berkshire", "3", "1", "Terraced", 928, "Freehold", "C", 360000, None,
                  None, "13/10/2026", None, 51.442288, -0.990867, "A well proportioned three bedroom terrace"),
    "sold_stc": ("Pitford Road, Woodley, Reading, RG5", "3", "1", "Terraced", None, "Freehold", "D", 350000, None,
                 "SOLD STC", "21/10/2026", None, 51.457444, -0.893017, "A three bedroom mid terraced"),
    "under_offer": ("Edgehill Street, Reading, United Kingdom, RG1", "3", "1", "Terraced", None, "Freehold", "B",
                    300000, None, "UNDER OFFER", "20/10/2026", None, 51.446847, -0.968272,
                    "Situated within easy reach of Reading"),
    "reserved": ("Oxford Road, Tilehurst, Reading, Berkshire, RG31", "4", "2", "Terraced", 1101, "Freehold", None,
                 400000, "Guide Price", "RESERVED", None, "18/05/2026", 51.473766, -1.035291,
                 "Spacious 4-Bedroom Townhouse"),
    "removed": ("Aldridge Close, Chelmer Village, Chelmsford", "3", "1", "End of Terrace", None, "Freehold", "C",
                350000, "Guide Price", None, None, "22/10/2026", 51.739944, 0.509628, "Guide price £350,000"),
}


@pytest.fixture
async def page():
    playwright_api = pytest.importorskip("playwright.async_api")
    async with playwright_api.async_playwright() as p:
        executable = os.environ.get("CHROMIUM_EXECUTABLE")
        try:
            browser = await p.chromium.launch(executable_path=executable) if executable \
                else await p.chromium.launch()
        except Exception as e:  # browser not installed here
            pytest.skip(f"Chromium not available: {e}")
        page = await browser.new_page()
        await page.route("**/*", lambda route: route.abort())
        try:
            yield page
        finally:
            await browser.close()


async def _load(page, name):
    html = gzip.decompress((FIXTURES / f"{name}.html.gz").read_bytes()).decode("utf-8")
    await page.set_content(html, wait_until="domcontentloaded")


@pytest.mark.parametrize("name", sorted(PAGES))
async def test_every_detail_extractor_reads_the_saved_page(page, name):
    (street, beds, baths, kind, size, tenure, band, price, qualifier, status, added, reduced, lat, lon,
     opening) = PAGES[name]
    await _load(page, name)

    assert await has_property_details(page) is True
    address = await extract_address(page, name)
    assert address["full_address"] == street
    assert address["address_parts"]["line1"] == street.split(",")[0]
    assert (await extract_bedrooms(page, name), await extract_bathrooms(page, name),
            await extract_property_type(page, name)) == (beds, baths, kind)
    assert await extract_size(page, name, beds) == size
    assert (await extract_tenure(page, name), await extract_council_tax_band(page, name)) == (tenure, band)
    assert await extract_coordinates(page, name) == {"latitude": lat, "longitude": lon}
    assert (await extract_added_on(page, name), await extract_reduced_on(page, name)) == (added, reduced)
    assert (await extract_description(page, name)).startswith(opening)
    photos = await extract_images(page, name)
    assert photos["count"] == len(photos["full"]) > 0
    assert all("media.rightmove.co.uk" in url for url in photos["full"])
    assert (await extract_price(page, name))["price"] == price
    assert await extract_price_qualifier(page, name) == qualifier
    assert (await extract_status(page, name))[0] == status


async def test_a_page_that_is_no_listing_has_no_property_details(page):
    await page.set_content("<html><body><h1>We couldn't find that page</h1><p>Try another search.</p></body></html>")
    assert await has_property_details(page) is False


CARDS = """
<html><body>
  <div class="PropertyCard_propertyCardContainerWrapper__x">
    <a href="/properties/111111111#/?channel=RES_BUY">3 bed</a>
    <div class="PropertyPrice_price__a">£360,000</div>
  </div>
  <div class="PropertyCard_propertyCardContainerWrapper__x">
    <a href="/properties/222222222?search=1">4 bed</a>
    <div class="PropertyPrice_price__a">£425,000</div>
    <span class="Lozenge_tagContainer__b"> Sold STC </span>
  </div>
  <div class="PropertyCard_propertyCardContainerWrapper__x">
    <a href="/properties/333333333">Plot</a>
    <div class="PropertyPrice_price__a">POA</div>
  </div>
  <div class="PropertyCard_propertyCardContainerWrapper__x"><p>An advert, no link</p></div>
  <div class="PropertyCard_propertyCardContainerWrapper__x"><a href="/properties/new-homes">Not a listing</a></div>
</body></html>
"""


async def test_search_result_cards_give_each_listing_s_price_and_status(page):
    await page.set_content(CARDS)
    cards = await SearchResultsPage(page).get_property_cards()
    assert cards == [
        ("111111111", "https://www.rightmove.co.uk/properties/111111111", 360000, None),
        ("222222222", "https://www.rightmove.co.uk/properties/222222222", 425000, "SOLD STC"),
        ("333333333", "https://www.rightmove.co.uk/properties/333333333", None, None),   # no price to read
    ]
