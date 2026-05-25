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

    @patch('scraper.pages.property_detail_page.has_property_details', new_callable=AsyncMock)
    async def test_is_removed_no_phrase(self, mock_has_details, mock_page):
        """No removal phrase in body text -> not removed."""
        mock_has_details.return_value = False
        detail_page = PropertyDetailPage(mock_page)
        mock_page.evaluate = AsyncMock(return_value="Normal property text")

        assert await detail_page.is_removed() is False

    @patch('scraper.pages.property_detail_page.has_property_details', new_callable=AsyncMock)
    async def test_is_removed_short_circuits_when_details_present(self, mock_has_details, mock_page):
        """
        Regression: when has_property_details() reports a live page,
        is_removed must return False even if removal-shaped text appears
        in the body (cookie banner, footer, save-search prompt, etc.).
        This is the SOLD-STC false-positive bug we shipped fixes for.
        """
        mock_has_details.return_value = True
        detail_page = PropertyDetailPage(mock_page)
        mock_page.evaluate = AsyncMock(return_value="property has been removed by the agent")

        assert await detail_page.is_removed() is False

    @patch('scraper.pages.property_detail_page.has_property_details', new_callable=AsyncMock)
    async def test_is_removed_phrase_and_no_details(self, mock_has_details, mock_page):
        """Phrase present and no property details on the page -> removed."""
        mock_has_details.return_value = False
        detail_page = PropertyDetailPage(mock_page)
        mock_page.evaluate = AsyncMock(return_value="property has been removed by the agent")

        assert await detail_page.is_removed() is True

    @patch('scraper.pages.property_detail_page.has_property_details', new_callable=AsyncMock)
    async def test_is_removed_recognises_all_removal_phrases(self, mock_has_details, mock_page):
        """is_removed fires for every phrase in REMOVED_PHRASES."""
        mock_has_details.return_value = False
        detail_page = PropertyDetailPage(mock_page)

        for phrase in PropertyDetailPage.REMOVED_PHRASES:
            mock_page.evaluate = AsyncMock(return_value=phrase)
            assert await detail_page.is_removed() is True, f"Failed to detect: {phrase}"

    @patch('scraper.pages.property_detail_page.has_property_details', new_callable=AsyncMock)
    async def test_off_the_market_alone_does_not_trigger_removed(self, mock_has_details, mock_page):
        """
        Regression: "off the market" appearing in body text alone (e.g. in a
        footer, FAQ, or 'similar properties off the market' widget) must
        NOT mark a live property as removed. This phrase belongs only to
        OFF_MARKET_PHRASES, not REMOVED_PHRASES.
        """
        mock_has_details.return_value = False
        detail_page = PropertyDetailPage(mock_page)
        mock_page.evaluate = AsyncMock(return_value="See properties currently off the market")

        assert await detail_page.is_removed() is False

    @patch('scraper.pages.property_detail_page.has_property_details', new_callable=AsyncMock)
    async def test_is_off_market_no_banner(self, mock_has_details, mock_page):
        """No banner phrase -> not off market."""
        mock_has_details.return_value = True  # would not matter, banner absent short-circuits
        detail_page = PropertyDetailPage(mock_page)
        mock_page.evaluate = AsyncMock(return_value="Normal property text")

        assert await detail_page.is_off_market() is False

    @patch('scraper.pages.property_detail_page.has_property_details', new_callable=AsyncMock)
    async def test_is_off_market_banner_with_details(self, mock_has_details, mock_page):
        """Banner phrase present AND page has property details -> off market."""
        mock_has_details.return_value = True
        detail_page = PropertyDetailPage(mock_page)
        mock_page.evaluate = AsyncMock(return_value="off the market")

        assert await detail_page.is_off_market() is True

    @patch('scraper.pages.property_detail_page.has_property_details', new_callable=AsyncMock)
    async def test_is_off_market_banner_no_details(self, mock_has_details, mock_page):
        """Banner phrase present but page exposes no property data -> not off market (treat as removed)."""
        mock_has_details.return_value = False
        detail_page = PropertyDetailPage(mock_page)
        mock_page.evaluate = AsyncMock(return_value="off the market")

        assert await detail_page.is_off_market() is False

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
