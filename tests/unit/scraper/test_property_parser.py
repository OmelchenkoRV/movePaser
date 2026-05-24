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


@pytest.fixture
def removed_page():
    """Page where property is fully removed: has removal text but NO price/address data-testid elements."""
    page = _make_page(body_text="property has been removed by the agent", price_text=None)

    # Override query_selector so data-testid="price" and data-testid="address-label" return None
    # (property is fully gone), but still return None for everything
    async def query_selector(selector):
        return None

    page.query_selector = AsyncMock(side_effect=query_selector)
    return page


@pytest.fixture
def off_market_page():
    """Page that has 'off the market' text AND still has price/address elements (details present)."""
    page = _make_page(body_text="off the market")
    # price element present for data-testid="price" → check_if_off_market returns True
    price_el = AsyncMock()
    price_el.inner_text = AsyncMock(return_value="£300,000")

    async def query_selector(selector):
        # Return price element for data-testid="price" selector
        if 'data-testid="price"' in selector or "primaryPrice" in selector:
            return price_el
        return None

    page.query_selector = AsyncMock(side_effect=query_selector)
    return page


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
    async def test_removed_property_returns_removed_flag(self, mock_cookies, removed_page):
        data = await extract_property_details(removed_page, self.URL)
        assert data["removed"] is True
        assert data["status"] == "removed"

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_removed_property_has_null_price(self, mock_cookies, removed_page):
        data = await extract_property_details(removed_page, self.URL)
        assert data["price"] is None

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_normal_property_not_removed(self, mock_cookies, basic_page):
        data = await extract_property_details(basic_page, self.URL)
        assert data["removed"] is False

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_live_page_with_generic_phrase_not_marked_removed(self, mock_cookies):
        """
        Regression: a normal property page that contains a removal-shaped
        phrase in unrelated DOM (cookie banner, save-search prompt, footer)
        must not be flagged as removed when property details are present.
        """
        page = _make_page(body_text="Save the property you're looking for to your shortlist")
        data = await extract_property_details(page, self.URL)
        assert data["removed"] is False

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_new_page_model_rescues_page_with_removal_phrase(self, mock_cookies):
        """
        Regression: Rightmove now serves the packed window.__PAGE_MODEL.data
        instead of the legacy window.PAGE_MODEL. A page that exposes the new
        format must be recognised as live even when (a) the legacy model is
        absent, (b) every DOM selector misses, and (c) body text contains a
        real removal phrase elsewhere on the page.
        """
        page = _make_page(
            body_text="property has been removed by the agent",
            has_new_page_model=True,
        )
        # Strip every DOM signal so only __PAGE_MODEL.data can save it
        async def query_selector(selector):
            return None
        page.query_selector = AsyncMock(side_effect=query_selector)

        data = await extract_property_details(page, self.URL)
        assert data["removed"] is False

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_long_body_text_overrides_removal_phrase(self, mock_cookies):
        """
        Final safety net: when neither PAGE_MODEL nor any known selectors
        are detected, a page whose body innerText is substantial (>3000 chars)
        is treated as live, not removed. Guards against future selector
        renames that would otherwise re-introduce false positives.
        """
        long_text = ("x" * 5000) + " property has been removed by the agent"
        page = _make_page(body_text=long_text)
        async def query_selector(selector):
            return None
        page.query_selector = AsyncMock(side_effect=query_selector)

        data = await extract_property_details(page, self.URL)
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
    async def test_off_market_not_removed(self, mock_cookies, off_market_page):
        """Off-market property: removed flag is False, property details still scraped."""
        data = await extract_property_details(off_market_page, self.URL)
        assert data["removed"] is False

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_price_qualifier_captured(self, mock_cookies):
        page = _make_page(qualifier="Guide Price")
        data = await extract_property_details(page, self.URL)
        assert data["price_qualifier"] == "Guide Price"

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_goto_called_with_url(self, mock_cookies, basic_page):
        await extract_property_details(basic_page, self.URL)
        basic_page.goto.assert_called_once_with(self.URL, wait_until="domcontentloaded")
