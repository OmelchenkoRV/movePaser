"""
Unit tests for PropertyDetailPage
"""
import pytest
from unittest.mock import AsyncMock, patch
from scraper.pages.property_detail_page import PropertyDetailPage

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@pytest.mark.asyncio
class TestPropertyDetailPage:
    """Tests for PropertyDetailPage class"""

    async def test_initialize_page(self, mock_page):
        """Test PropertyDetailPage initialization"""
        detail_page = PropertyDetailPage(mock_page)

        assert detail_page.page == mock_page
        assert detail_page.current_url is None

    async def test_load_property(self, mock_page):
        """Test loading property page"""
        detail_page = PropertyDetailPage(mock_page)
        url = "https://www.rightmove.co.uk/properties/123456789"

        await detail_page.load_property(url)

        assert detail_page.current_url == url
        mock_page.goto.assert_called_once_with(url, wait_until='domcontentloaded', timeout=30000)
        mock_page.wait_for_timeout.assert_called_once()

    @patch('scraper.utils.accept_cookies', new_callable=AsyncMock)
    async def test_load_property_accepts_cookies_once_per_instance(
        self, mock_accept, mock_page
    ):
        """Cookie banner scan must run at most once per page instance.

        Regression test: the scan was previously invoked inside
        extract_property_details for EVERY property, and when the banner
        was already accepted it burned ~80s in per-iframe selector
        timeouts, stretching a 56-property recheck to 78 minutes.
        """
        detail_page = PropertyDetailPage(mock_page)

        await detail_page.load_property("https://www.rightmove.co.uk/properties/111")
        await detail_page.load_property("https://www.rightmove.co.uk/properties/222")

        mock_accept.assert_awaited_once()

    @patch('scraper.pages.property_detail_page.has_property_details', new_callable=AsyncMock)
    async def test_is_removed_no_phrase(self, mock_has_details, mock_page):
        """No removal phrase in body text -> not removed."""
        mock_has_details.return_value = False
        detail_page = PropertyDetailPage(mock_page)
        mock_page.query_selector = AsyncMock(return_value=None)
        mock_page.evaluate = AsyncMock(return_value="Normal property text")

        assert await detail_page.is_removed() is False

    @patch('scraper.pages.property_detail_page.has_property_details', new_callable=AsyncMock)
    async def test_is_removed_tier1_semantic_selector_present(self, mock_has_details, mock_page):
        """
        Tier 1: the `propertyUnpublished*` BEM wrapper is decisive on its
        own. Mere existence wins - no need to read body text, no need to
        consult has_property_details.
        """
        detail_page = PropertyDetailPage(mock_page)
        mock_page.query_selector = AsyncMock(return_value="some-element-handle")

        assert await detail_page.is_removed() is True
        # Body text was never read.
        mock_page.evaluate.assert_not_called()
        # has_property_details was never consulted.
        mock_has_details.assert_not_called()

    @patch('scraper.pages.property_detail_page.has_property_details', new_callable=AsyncMock)
    async def test_is_removed_tier2_strong_phrase_with_data_present(self, mock_has_details, mock_page):
        """
        Tier 2 / "blurred details" mode: PAGE_MODEL still ships data
        (has_property_details=True), but the strong phrase is in the body.
        This is the bug for property 171096207 - the old ordering returned
        False here because has_property_details short-circuited.
        """
        mock_has_details.return_value = True
        detail_page = PropertyDetailPage(mock_page)
        mock_page.query_selector = AsyncMock(return_value=None)
        mock_page.evaluate = AsyncMock(return_value="This property has been removed by the agent.")

        assert await detail_page.is_removed() is True
        # has_property_details is not consulted in Tier 2.
        mock_has_details.assert_not_called()

    @patch('scraper.pages.property_detail_page.has_property_details', new_callable=AsyncMock)
    async def test_is_removed_tier2_strong_phrase_no_data(self, mock_has_details, mock_page):
        """Strong phrase present, no PAGE_MODEL data -> removed (fully-gone)."""
        mock_has_details.return_value = False
        detail_page = PropertyDetailPage(mock_page)
        mock_page.query_selector = AsyncMock(return_value=None)
        mock_page.evaluate = AsyncMock(return_value="property has been removed by the agent")

        assert await detail_page.is_removed() is True

    @patch('scraper.pages.property_detail_page.has_property_details', new_callable=AsyncMock)
    async def test_is_removed_tier3_weak_phrase_recognised(self, mock_has_details, mock_page):
        """Tier 3 weak phrases still fire when no property data is present."""
        mock_has_details.return_value = False
        detail_page = PropertyDetailPage(mock_page)
        mock_page.query_selector = AsyncMock(return_value=None)

        for phrase in PropertyDetailPage.REMOVED_PHRASES:
            mock_page.evaluate = AsyncMock(return_value=phrase)
            assert await detail_page.is_removed() is True, f"Failed to detect: {phrase}"

    @patch('scraper.pages.property_detail_page.has_property_details', new_callable=AsyncMock)
    async def test_is_removed_tier3_weak_phrase_blocked_by_data(self, mock_has_details, mock_page):
        """
        Tier 3 regression guard: weak phrases must NOT fire when
        has_property_details() reports a live page. This is the SOLD-STC
        false-positive class - a cookie banner or footer with "removed by
        the agent" substring must not down-flag a live listing.
        """
        mock_has_details.return_value = True
        detail_page = PropertyDetailPage(mock_page)
        mock_page.query_selector = AsyncMock(return_value=None)
        # Weak phrase only - the STRONG phrase is what would short-circuit
        # at Tier 2; here we deliberately use a weaker substring.
        mock_page.evaluate = AsyncMock(return_value="See properties removed by the agent recently")

        assert await detail_page.is_removed() is False

    @patch('scraper.pages.property_detail_page.has_property_details', new_callable=AsyncMock)
    async def test_off_the_market_alone_does_not_trigger_removed(self, mock_has_details, mock_page):
        """
        Regression: "off the market" appearing in body text alone (e.g. in a
        footer, FAQ, or 'similar properties off the market' widget) must
        NOT mark a live property as removed. The phrase is not in
        REMOVED_PHRASES because Rightmove no longer surfaces a distinct
        "off the market" state.
        """
        mock_has_details.return_value = False
        detail_page = PropertyDetailPage(mock_page)
        mock_page.query_selector = AsyncMock(return_value=None)
        mock_page.evaluate = AsyncMock(return_value="See properties currently off the market")

        assert await detail_page.is_removed() is False

    @patch('scraper.pages.property_detail_page.has_property_details', new_callable=AsyncMock)
    async def test_is_removed_tier1_selector_error_falls_through(self, mock_has_details, mock_page):
        """If the Tier-1 query_selector raises (e.g. page crashed mid-
        query), Tier 1 is skipped silently and the body-text tiers still
        get a chance to detect."""
        mock_has_details.return_value = False
        detail_page = PropertyDetailPage(mock_page)
        mock_page.query_selector = AsyncMock(side_effect=Exception("Target closed"))
        mock_page.evaluate = AsyncMock(return_value="property has been removed by the agent")

        # Tier 2 still catches it.
        assert await detail_page.is_removed() is True

    @patch('scraper.pages.property_detail_page.extract_property_details')
    async def test_extract_details(self, mock_extract, mock_page, sample_property_data):
        """Test extract_details delegates to property_parser"""
        detail_page = PropertyDetailPage(mock_page)
        detail_page.current_url = "https://www.rightmove.co.uk/properties/123456789"

        mock_extract.return_value = sample_property_data

        result = await detail_page.extract_details()

        assert result == sample_property_data
        mock_extract.assert_called_once_with(mock_page, detail_page.current_url)

    @patch('scraper.pages.property_detail_page.extract_property_details')
    async def test_get_price(self, mock_extract, mock_page, sample_property_data):
        """Test get_price extracts price from details"""
        detail_page = PropertyDetailPage(mock_page)
        detail_page.current_url = "https://www.rightmove.co.uk/properties/123456789"

        mock_extract.return_value = sample_property_data

        result = await detail_page.get_price()

        assert result == 350000

    @patch('scraper.pages.property_detail_page.extract_property_details')
    async def test_get_price_missing(self, mock_extract, mock_page):
        """Test get_price when price not in data"""
        detail_page = PropertyDetailPage(mock_page)
        detail_page.current_url = "https://www.rightmove.co.uk/properties/123456789"

        mock_extract.return_value = {}

        result = await detail_page.get_price()

        assert result is None

    @patch('scraper.pages.property_detail_page.extract_property_details')
    async def test_get_status(self, mock_extract, mock_page, sample_property_data):
        """Test get_status extracts status from details"""
        detail_page = PropertyDetailPage(mock_page)
        detail_page.current_url = "https://www.rightmove.co.uk/properties/123456789"

        mock_extract.return_value = sample_property_data

        result = await detail_page.get_status()

        assert result == "For Sale"

    @patch('scraper.pages.property_detail_page.extract_property_details')
    async def test_get_status_missing(self, mock_extract, mock_page):
        """Test get_status when status not in data"""
        detail_page = PropertyDetailPage(mock_page)
        detail_page.current_url = "https://www.rightmove.co.uk/properties/123456789"

        mock_extract.return_value = {}

        result = await detail_page.get_status()

        assert result is None
