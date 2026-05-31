"""
Unit tests for scraper/property_parser.py

Tests parse_address() purely (no I/O) and extract_property_details()
via a fully-mocked Playwright page.
"""
import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from scraper.property_parser import parse_address, extract_property_details

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


# ---------------------------------------------------------------------------
# parse_address – pure function, no mocks needed
# ---------------------------------------------------------------------------

class TestParseAddress:
    def test_full_postcode_extracted(self):
        result = parse_address("123 High Street, Chelmsford, CM3 1NZ")
        assert result["postcode"] == "CM3 1NZ"
        assert result["line1"] == "123 High Street"

    def test_partial_postcode_ignored(self):
        result = parse_address("Wandle Court, West Ewell, Epsom, KT19")
        assert result["postcode"] is None
        assert result["line1"] == "Wandle Court"

    def test_london_postcode(self):
        result = parse_address("10 Downing Street, London, SW1A 2AA")
        assert result["postcode"] == "SW1A 2AA"
        assert result["line1"] == "10 Downing Street"

    def test_postcode_without_space(self):
        """Full postcode without internal space should still match."""
        result = parse_address("5 Oak Avenue, Bristol, BS1 4DJ")
        assert result["postcode"] == "BS1 4DJ"

    def test_no_postcode_at_all(self):
        result = parse_address("Some Road, Some Town")
        assert result["postcode"] is None
        assert result["line1"] == "Some Road"

    def test_empty_string(self):
        result = parse_address("")
        assert result == {"line1": None, "postcode": None}

    def test_none_input(self):
        result = parse_address(None)
        assert result == {"line1": None, "postcode": None}

    def test_single_part_address(self):
        result = parse_address("Flat 3")
        assert result["line1"] == "Flat 3"
        assert result["postcode"] is None

    def test_postcode_case_insensitive(self):
        result = parse_address("1 Test Street, cm3 1nz")
        assert result["postcode"] == "cm3 1nz"

    def test_two_letter_area_code(self):
        result = parse_address("22 Broad Lane, Leeds, LS2 7EX")
        assert result["postcode"] == "LS2 7EX"
        assert result["line1"] == "22 Broad Lane"


# ---------------------------------------------------------------------------
# extract_property_details – requires mocked Playwright page
# ---------------------------------------------------------------------------

def _make_page(
    body_text="",
    price_text="£350,000",
    address_text="123 High Street, Town, CM1 1AB",
    coords=None,
    bedrooms=None,
    property_type=None,
    description=None,
    qualifier=None,
    elements=None,
    has_new_page_model=False,
):
    """Build an AsyncMock Playwright page for extract_property_details tests."""
    page = AsyncMock()
    page.goto = AsyncMock()
    page.wait_for_timeout = AsyncMock()
    page.wait_for_load_state = AsyncMock()
    page.frames = []

    # page.evaluate – used for body text, coordinates, qualifier, __PAGE_MODEL
    # Order matters: more specific patterns (location, displayPriceQualifier)
    # must be matched before the broader __PAGE_MODEL probe used by
    # has_property_details(), because the coordinate script mentions both.
    async def evaluate(script, *args):
        if "innerText.length" in script:
            return len(body_text)
        if "innerText" in script:
            return body_text
        if "PAGE_MODEL" in script and "location" in script:
            return coords
        if "PAGE_MODEL" in script and "displayPriceQualifier" in script:
            return qualifier
        if "__PAGE_MODEL" in script:
            return has_new_page_model
        return None

    page.evaluate = AsyncMock(side_effect=evaluate)

    # price element
    price_el = AsyncMock()
    price_el.inner_text = AsyncMock(return_value=price_text)

    # address element
    address_el = AsyncMock()
    address_el.inner_text = AsyncMock(return_value=address_text)

    async def query_selector(selector):
        if "price" in selector.lower() or "primaryPrice" in selector:
            return price_el
        if "address" in selector.lower() or "streetAddress" in selector:
            return address_el
        return None

    page.query_selector = AsyncMock(side_effect=query_selector)

    # query_selector_all – used for meta images and element scanning
    async def query_selector_all(selector):
        if elements is not None:
            return elements
        return []

    page.query_selector_all = AsyncMock(side_effect=query_selector_all)

    return page


@pytest.fixture
def basic_page():
    return _make_page()


class TestExtractPropertyDetails:
    URL = "https://www.rightmove.co.uk/properties/123456/something"

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_returns_dict_with_required_keys(self, mock_cookies, basic_page):
        data = await extract_property_details(basic_page, self.URL)
        for key in ("url", "property_id", "timestamp", "removed", "price",
                    "full_address", "address_parts", "coordinates", "images"):
            assert key in data

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_property_id_extracted_from_url(self, mock_cookies, basic_page):
        data = await extract_property_details(basic_page, self.URL)
        assert data["property_id"] == "123456"

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_price_parsed_to_int(self, mock_cookies):
        page = _make_page(price_text="£350,000")
        data = await extract_property_details(page, self.URL)
        assert data["price"] == 350000

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_price_none_when_not_found(self, mock_cookies):
        page = _make_page(price_text=None)
        data = await extract_property_details(page, self.URL)
        assert data["price"] is None

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_normal_property_not_removed(self, mock_cookies, basic_page):
        data = await extract_property_details(basic_page, self.URL)
        assert data["removed"] is False

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_address_parsed(self, mock_cookies):
        page = _make_page(address_text="1 Test Road, London, SW1A 2AA")
        data = await extract_property_details(page, self.URL)
        assert data["full_address"] == "1 Test Road, London, SW1A 2AA"
        assert data["address_parts"]["postcode"] == "SW1A 2AA"

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_coordinates_from_page_model(self, mock_cookies):
        coords = {"latitude": 51.5, "longitude": -0.12}
        page = _make_page(coords=coords)
        data = await extract_property_details(page, self.URL)
        assert data["coordinates"]["latitude"] == 51.5
        assert data["coordinates"]["longitude"] == -0.12

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_coordinates_none_when_missing(self, mock_cookies, basic_page):
        data = await extract_property_details(basic_page, self.URL)
        assert data["coordinates"]["latitude"] is None
        assert data["coordinates"]["longitude"] is None

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_images_empty_when_no_meta_tags(self, mock_cookies, basic_page):
        data = await extract_property_details(basic_page, self.URL)
        assert data["images"]["count"] == 0
        assert data["images"]["full"] == []

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_images_collected_from_meta_tags(self, mock_cookies):
        img_url = "https://media.rightmove.co.uk/property-photo/img1.jpg"
        meta_el = AsyncMock()
        meta_el.get_attribute = AsyncMock(return_value=img_url)

        async def query_selector_all(sel):
            if "itemprop" in sel and "contentUrl" in sel:
                return [meta_el]
            return []

        page = _make_page()
        page.query_selector_all = AsyncMock(side_effect=query_selector_all)
        data = await extract_property_details(page, self.URL)
        assert data["images"]["count"] == 1
        assert img_url in data["images"]["full"]

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_images_deduplicated(self, mock_cookies):
        img_url = "https://media.rightmove.co.uk/property-photo/img1.jpg"
        meta_el = AsyncMock()
        meta_el.get_attribute = AsyncMock(return_value=img_url)

        async def query_selector_all(sel):
            if "itemprop" in sel and "contentUrl" in sel:
                return [meta_el, meta_el]  # same URL twice
            return []

        page = _make_page()
        page.query_selector_all = AsyncMock(side_effect=query_selector_all)
        data = await extract_property_details(page, self.URL)
        assert data["images"]["count"] == 1

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_price_qualifier_captured(self, mock_cookies):
        page = _make_page(qualifier="Guide Price")
        data = await extract_property_details(page, self.URL)
        assert data["price_qualifier"] == "Guide Price"

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_goto_called_with_url(self, mock_cookies, basic_page):
        await extract_property_details(basic_page, self.URL)
        basic_page.goto.assert_called_once_with(self.URL, wait_until="domcontentloaded")
