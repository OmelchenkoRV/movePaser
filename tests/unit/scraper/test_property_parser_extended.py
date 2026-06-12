"""
Extended unit tests for scraper/property_parser.py

Supplements test_property_parser.py with coverage of:
- parse_address edge cases not covered by the base tests
- extract_property_details: bedrooms, property_type, status, added_on,
  reduced_on, size, tenure, council_tax_band data extraction
- parse_price helper (via extract_property_details)
- Multiple selectors fallback behaviour
"""
import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from scraper.property_parser import parse_address, extract_property_details

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]

URL = "https://www.rightmove.co.uk/properties/999/something"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_element(text=""):
    """Build a mock page element that returns ``text`` from inner_text()."""
    el = AsyncMock()
    el.inner_text = AsyncMock(return_value=text)
    el.get_attribute = AsyncMock(return_value=None)
    return el


def _make_page(
    body_text="",
    price_text="£300,000",
    address_text=None,
    description_heading_text=None,
    description_page_model_text=None,
):
    """Minimal Playwright page mock for extract_property_details.

    ``description_heading_text``/``description_page_model_text`` let tests
    stub the heading-based and __PAGE_MODEL description fallbacks; both default
    to None (fallbacks miss).
    """
    page = AsyncMock()
    page.goto = AsyncMock()
    page.wait_for_timeout = AsyncMock()
    page.wait_for_load_state = AsyncMock()
    page.frames = []

    async def evaluate(script, *args):
        # Description heading-based fallback (matches <h1-h4>Description</h1>)
        if "querySelectorAll" in script and "h1, h2, h3, h4" in script:
            return description_heading_text
        # Description __PAGE_MODEL fallback (walks data[] for description ptr)
        if "PAGE_MODEL" in script and "description" in script:
            return description_page_model_text
        if "document.body.innerText" in script:
            return body_text
        if "PAGE_MODEL" in script and "location" in script:
            return None
        if "PAGE_MODEL" in script and "displayPriceQualifier" in script:
            return None
        if "PAGE_MODEL" in script and "councilTaxBand" in script:
            return None
        # council tax JS search
        if "council" in script.lower() or "document.body" in script:
            return None
        return None

    page.evaluate = AsyncMock(side_effect=evaluate)

    price_el = _make_element(price_text) if price_text else None
    address_el = _make_element(address_text or "1 Test Road, Town, CM1 2AB")

    async def query_selector(selector):
        if 'data-testid="price"' in selector or "primaryPrice" in selector:
            return price_el
        if 'data-testid="address"' in selector or "streetAddress" in selector or "address" in selector.lower():
            return address_el
        return None

    page.query_selector = AsyncMock(side_effect=query_selector)
    page.query_selector_all = AsyncMock(return_value=[])
    return page


# ---------------------------------------------------------------------------
# parse_address – additional edge cases
# ---------------------------------------------------------------------------

class TestParseAddressEdgeCases:
    def test_whitespace_only_string(self):
        result = parse_address("   ")
        # After strip, split by comma yields [''], len(parts)==1, no postcode
        assert result["postcode"] is None

    def test_trailing_comma(self):
        result = parse_address("10 Elm St, London, ")
        # Last part is empty string – no postcode match
        assert result["postcode"] is None
        assert result["line1"] == "10 Elm St"

    def test_multiple_words_in_line1(self):
        result = parse_address("Flat 4B, Rosewood Court, Bristol, BS1 6NX")
        assert result["line1"] == "Flat 4B"
        assert result["postcode"] == "BS1 6NX"

    def test_postcode_case_preserved(self):
        result = parse_address("5 Oak Ave, Reading, rg1 2ab")
        assert result["postcode"] == "rg1 2ab"

    def test_single_letter_area_code_postcode(self):
        result = parse_address("2 High St, Bath, BA1 1AA")
        assert result["postcode"] == "BA1 1AA"

    def test_alphanumeric_outward_code(self):
        result = parse_address("8 Baker St, London, W1U 6TL")
        assert result["postcode"] == "W1U 6TL"

    def test_address_without_comma_gives_line1(self):
        result = parse_address("No Comma Address")
        assert result["line1"] == "No Comma Address"
        assert result["postcode"] is None

    def test_numeric_only_last_part_is_not_a_postcode(self):
        result = parse_address("Flat 2, 15 High Road, 12345")
        # "12345" does not match postcode pattern
        assert result["postcode"] is None

    def test_district_only_not_accepted(self):
        # "E1" is district-only (no inward code), must be rejected
        result = parse_address("10 Mile End Road, London, E1")
        assert result["postcode"] is None

    def test_full_london_postcode_accepted(self):
        result = parse_address("10 Mile End Road, London, E1 6RF")
        assert result["postcode"] == "E1 6RF"


# ---------------------------------------------------------------------------
# extract_property_details – data extraction helpers
# ---------------------------------------------------------------------------

class TestExtractDetailsDataFields:
    """Tests for fields extracted by the nested async helpers."""

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_bedrooms_extracted_from_element(self, _cookies):
        bed_el = _make_element("3")
        page = _make_page()

        async def qsa(selector):
            if "BEDROOMS" in selector or "beds" in selector:
                return [bed_el]
            return []

        page.query_selector_all = AsyncMock(side_effect=qsa)

        async def qs(selector):
            if "BEDROOMS" in selector or "beds" in selector:
                return bed_el
            if "address" in selector.lower() or "streetAddress" in selector:
                return _make_element("1 St, Town, AB1 2CD")
            return None

        page.query_selector = AsyncMock(side_effect=qs)
        data = await extract_property_details(page, URL)
        assert data["bedrooms"] == "3"

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_property_type_extracted(self, _cookies):
        pt_el = _make_element("Semi-detached house")
        page = _make_page()

        async def qs(selector):
            if "PROPERTY_TYPE" in selector or "property-type" in selector:
                return pt_el
            if "address" in selector.lower() or "streetAddress" in selector:
                return _make_element("1 St, Town, AB1 2CD")
            return None

        page.query_selector = AsyncMock(side_effect=qs)
        data = await extract_property_details(page, URL)
        assert data["property_type"] == "Semi-detached house"

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_description_extracted(self, _cookies):
        desc_el = _make_element("A lovely family home.")
        page = _make_page()

        async def qs(selector):
            if "description" in selector.lower():
                return desc_el
            if "address" in selector.lower() or "streetAddress" in selector:
                return _make_element("1 St, Town, AB1 2CD")
            return None

        page.query_selector = AsyncMock(side_effect=qs)
        data = await extract_property_details(page, URL)
        assert data["description"] == "A lovely family home."

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_bathrooms_extracted(self, _cookies):
        bath_el = _make_element("2")
        page = _make_page()

        async def qs(selector):
            if "BATHROOMS" in selector:
                return bath_el
            if "address" in selector.lower() or "streetAddress" in selector:
                return _make_element("1 St, Town, AB1 2CD")
            return None

        page.query_selector = AsyncMock(side_effect=qs)
        data = await extract_property_details(page, URL)
        assert data["bathrooms"] == "2"

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_added_on_explicit_date_extracted(self, _cookies):
        date_el = _make_element("Added on 15/03/2026")
        page = _make_page()

        async def qsa(selector):
            if selector in ("div, p, span", "div, p, span"):
                return [date_el]
            return []

        page.query_selector_all = AsyncMock(side_effect=qsa)
        data = await extract_property_details(page, URL)
        assert data["added_on"] == "15/03/2026"

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_added_today_returns_todays_date(self, _cookies):
        from datetime import datetime
        today = datetime.now().strftime('%d/%m/%Y')
        date_el = _make_element("Added today")
        page = _make_page()

        async def qsa(selector):
            if selector in ("div, p, span",):
                return [date_el]
            return []

        page.query_selector_all = AsyncMock(side_effect=qsa)
        data = await extract_property_details(page, URL)
        assert data["added_on"] == today

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_reduced_on_explicit_date_extracted(self, _cookies):
        date_el = _make_element("Reduced on 10/02/2026")
        page = _make_page()

        async def qsa(selector):
            if selector in ("div, p, span",):
                return [date_el]
            return []

        page.query_selector_all = AsyncMock(side_effect=qsa)
        data = await extract_property_details(page, URL)
        assert data["reduced_on"] == "10/02/2026"

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_size_sqft_extracted(self, _cookies):
        size_el = _make_element("1,250 sq ft")
        page = _make_page()

        async def qsa(selector):
            if selector in ("dt, dd, p, span, div",):
                return [size_el]
            return []

        page.query_selector_all = AsyncMock(side_effect=qsa)
        data = await extract_property_details(page, URL)
        assert data["size"] == 1250

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_size_sqm_extracted(self, _cookies):
        size_el = _make_element("85 sq m")
        page = _make_page()

        async def qsa(selector):
            if selector in ("dt, dd, p, span, div",):
                return [size_el]
            return []

        page.query_selector_all = AsyncMock(side_effect=qsa)
        data = await extract_property_details(page, URL)
        assert data["size"] == 85

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_size_none_when_not_found(self, _cookies):
        page = _make_page()
        data = await extract_property_details(page, URL)
        assert data["size"] is None

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_tenure_freehold_extracted(self, _cookies):
        tenure_el = _make_element("Freehold")
        page = _make_page()

        async def qsa(selector):
            if selector in ("dt, dd, p, span, div",):
                return [tenure_el]
            return []

        page.query_selector_all = AsyncMock(side_effect=qsa)
        data = await extract_property_details(page, URL)
        assert data["tenure"] == "Freehold"

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_tenure_leasehold_extracted(self, _cookies):
        tenure_el = _make_element("Leasehold")
        page = _make_page()

        async def qsa(selector):
            if selector in ("dt, dd, p, span, div",):
                return [tenure_el]
            return []

        page.query_selector_all = AsyncMock(side_effect=qsa)
        data = await extract_property_details(page, URL)
        assert data["tenure"] == "Leasehold"

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_tenure_none_when_not_found(self, _cookies):
        page = _make_page()
        data = await extract_property_details(page, URL)
        assert data["tenure"] is None

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_status_sold_stc_extracted(self, _cookies):
        status_el = _make_element("SOLD STC")
        page = _make_page()

        async def qsa(selector):
            # Return element for the "span, div, p..." catch-all scan
            return [status_el]

        page.query_selector_all = AsyncMock(side_effect=qsa)
        data = await extract_property_details(page, URL)
        assert data["status"] == "SOLD STC"

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_status_under_offer_extracted(self, _cookies):
        status_el = _make_element("UNDER OFFER")
        page = _make_page()

        async def qsa(selector):
            return [status_el]

        page.query_selector_all = AsyncMock(side_effect=qsa)
        data = await extract_property_details(page, URL)
        assert data["status"] == "UNDER OFFER"

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_price_text_stored_as_raw(self, _cookies):
        page = _make_page(price_text="£450,000")
        data = await extract_property_details(page, URL)
        assert data["price_text"] == "£450,000"
        assert data["price"] == 450000

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_price_id_extracted_from_url(self, _cookies):
        page = _make_page()
        data = await extract_property_details(
            page, "https://www.rightmove.co.uk/properties/12345/sold-house-prices"
        )
        assert data["property_id"] == "12345"

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_url_stored_in_data(self, _cookies):
        page = _make_page()
        data = await extract_property_details(page, URL)
        assert data["url"] == URL

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_timestamp_is_datetime(self, _cookies):
        from datetime import datetime
        page = _make_page()
        data = await extract_property_details(page, URL)
        assert isinstance(data["timestamp"], datetime)

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_images_only_rightmove_urls_accepted(self, _cookies):
        """Non-rightmove image URLs should be filtered out."""
        ok_img = "https://media.rightmove.co.uk/property-photo/img1.jpg"
        bad_img = "https://cdn.other.com/img2.jpg"

        ok_meta = AsyncMock()
        ok_meta.get_attribute = AsyncMock(return_value=ok_img)
        bad_meta = AsyncMock()
        bad_meta.get_attribute = AsyncMock(return_value=bad_img)

        page = _make_page()

        async def qsa(selector):
            if 'itemprop="contentUrl"' in selector:
                return [ok_meta, bad_meta]
            return []

        page.query_selector_all = AsyncMock(side_effect=qsa)
        data = await extract_property_details(page, URL)
        assert ok_img in data["images"]["full"]
        assert bad_img not in data["images"]["full"]

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_images_non_jpeg_png_filtered(self, _cookies):
        """Images without .jpg/.jpeg/.png suffix should be excluded."""
        bad_img = "https://media.rightmove.co.uk/property-photo/img1.gif"

        meta = AsyncMock()
        meta.get_attribute = AsyncMock(return_value=bad_img)
        page = _make_page()

        async def qsa(selector):
            if 'itemprop="contentUrl"' in selector:
                return [meta]
            return []

        page.query_selector_all = AsyncMock(side_effect=qsa)
        data = await extract_property_details(page, URL)
        assert bad_img not in data["images"]["full"]


# ---------------------------------------------------------------------------
# get_status – regression tests for false-positive SOLD STC / UNDER OFFER
# (see https://www.rightmove.co.uk/properties/89628750 and 89626386 for the
# original incident: the "Recently sold & under offer - See similar nearby
# properties" widget heading was being scraped as the property's status.)
# ---------------------------------------------------------------------------


class TestStatusFalsePositives:
    """The status scan must not pick up similar-properties section text."""

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_recently_sold_section_header_is_not_status(self, _cookies):
        """Section heading 'Recently sold & under offer' must NOT be treated
        as the property's status, even though it contains 'SOLD' and
        'UNDER OFFER' substrings."""
        heading_el = _make_element("Recently sold & under offer - See similar nearby properties")
        page = _make_page()

        async def qsa(selector):
            # Simulate that the heading element shows up in every selector
            # query (worst case for the old broad-selector logic).
            return [heading_el]

        page.query_selector_all = AsyncMock(side_effect=qsa)
        data = await extract_property_details(page, URL)
        assert data["status"] is None
        assert data["status_extraction_failed"] is False

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_substring_sold_no_longer_matches(self, _cookies):
        """Free text containing 'sold' as a substring must not be a status."""
        text_el = _make_element("Recently sold houses in your area")
        page = _make_page()

        async def qsa(selector):
            return [text_el]

        page.query_selector_all = AsyncMock(side_effect=qsa)
        data = await extract_property_details(page, URL)
        assert data["status"] is None

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_substring_under_offer_no_longer_matches(self, _cookies):
        """Substring 'under offer' inside a longer phrase must not match."""
        text_el = _make_element("Find homes under offer near you")
        page = _make_page()

        async def qsa(selector):
            return [text_el]

        page.query_selector_all = AsyncMock(side_effect=qsa)
        data = await extract_property_details(page, URL)
        assert data["status"] is None

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_status_lozenge_case_insensitive_exact_match(self, _cookies):
        """Lozenge text with mixed case still maps to the canonical form."""
        sold_el = _make_element("Sold STC")
        page = _make_page()

        async def qsa(selector):
            if selector == 'span.ksc_lozenge':
                return [sold_el]
            return []

        page.query_selector_all = AsyncMock(side_effect=qsa)
        data = await extract_property_details(page, URL)
        assert data["status"] == "SOLD STC"

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_no_badge_active_listing(self, _cookies):
        """No status elements anywhere -> available listing, not extraction
        failure (so change detection won't see a phantom badge removal)."""
        page = _make_page()
        page.query_selector_all = AsyncMock(return_value=[])
        data = await extract_property_details(page, URL)
        assert data["status"] is None
        assert data["status_extraction_failed"] is False

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_status_only_from_specific_lozenge_selectors(self, _cookies):
        """The previously-broad selectors (e.g. *[class*="propertyStatus"])
        must no longer be queried - if they were, the status_el below would
        leak through. We assert by recording which selectors were used."""
        called_selectors = []
        sold_el = _make_element("SOLD STC")
        page = _make_page()

        async def qsa(selector):
            called_selectors.append(selector)
            return []

        page.query_selector_all = AsyncMock(side_effect=qsa)
        await extract_property_details(page, URL)
        # The dropped selectors must not appear.
        forbidden = {
            'span[class*="sold"]',
            'div[class*="sold"]',
            'span[class*="STC"]',
            'div[class*="STC"]',
            '*[class*="propertyStatus"]',
            '*[data-testid*="status"]',
            'span, div, p, h1, h2, h3',
        }
        assert not (set(called_selectors) & forbidden), (
            f"Broad selectors must be removed; saw: {set(called_selectors) & forbidden}"
        )


# ---------------------------------------------------------------------------
# get_description – fallbacks when obfuscated CSS classes rotate
# (see https://www.rightmove.co.uk/properties/89640738 for the original case:
# all four direct selectors missed and the email shipped without a body.)
# ---------------------------------------------------------------------------


class TestDescriptionFallbacks:
    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_heading_based_fallback_used_when_selectors_miss(self, _cookies):
        """When CSS-class selectors all return null, the heading-based
        evaluate() must supply the description text."""
        page = _make_page(
            description_heading_text="A spacious three-bedroom converted workshop "
            "in West Reading with refurbished kitchen, courtyard garden and "
            "modern fittings throughout - ideal for couples, families and investors."
        )
        data = await extract_property_details(page, URL)
        assert data["description"] is not None
        assert "three-bedroom converted workshop" in data["description"]

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_page_model_fallback_used_when_heading_misses(self, _cookies):
        """When both the selectors AND the heading fallback miss, the
        __PAGE_MODEL fallback must supply the description."""
        page = _make_page(
            description_page_model_text="Description sourced from __PAGE_MODEL. "
            "Substantial property summary stored in the packed Rightmove data "
            "structure when the DOM heading is not present."
        )
        data = await extract_property_details(page, URL)
        assert data["description"] is not None
        assert "__PAGE_MODEL" in data["description"]

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_direct_selector_preferred_over_fallbacks(self, _cookies):
        """When the direct CSS selector hits, fallbacks must not override."""
        desc_el = _make_element("Direct selector description.")
        page = _make_page(
            description_heading_text="Heading fallback description.",
            description_page_model_text="PAGE_MODEL fallback description.",
        )

        async def qs(selector):
            if 'data-testid="description"' in selector:
                return desc_el
            if "address" in selector.lower() or "streetAddress" in selector:
                return _make_element("1 St, Town, AB1 2CD")
            return None

        page.query_selector = AsyncMock(side_effect=qs)
        data = await extract_property_details(page, URL)
        assert data["description"] == "Direct selector description."

    @patch("scraper.property_parser.accept_cookies", new_callable=AsyncMock)
    async def test_description_none_when_all_sources_miss(self, _cookies):
        """No description from any source -> None, not empty string."""
        page = _make_page()
        data = await extract_property_details(page, URL)
        assert data["description"] is None
