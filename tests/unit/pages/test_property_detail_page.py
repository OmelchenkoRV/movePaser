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
        assert detail_page.PRICE_SELECTOR == '[data-testid="price"]'

    async def test_load_property(self, mock_page):
        """Test loading property page"""
        detail_page = PropertyDetailPage(mock_page)
        url = "https://www.rightmove.co.uk/properties/123456789"

        await detail_page.load_property(url)

        assert detail_page.current_url == url
        mock_page.goto.assert_called_once_with(url, wait_until='domcontentloaded', timeout=30000)
        mock_page.wait_for_timeout.assert_called_once()

    async def test_is_removed_no_banner(self, mock_page):
        """Test is_removed when no removal banner"""
        detail_page = PropertyDetailPage(mock_page)
        mock_page.evaluate = AsyncMock(return_value="Normal property text")

        result = await detail_page.is_removed()

        assert result is False

    async def test_is_removed_banner_with_details(self, mock_page, mock_element):
        """Test is_removed when banner present but details available (OFF THE MARKET)"""
        detail_page = PropertyDetailPage(mock_page)

        # Banner text present
        mock_page.evaluate = AsyncMock(return_value="property has been removed by the agent")

        # But price and address still available
        mock_page.query_selector = AsyncMock(return_value=mock_element)

        result = await detail_page.is_removed()

        # Not completely removed, just off market
        assert result is False

    async def test_is_removed_banner_no_details(self, mock_page):
        """Test is_removed when banner present and no details (completely removed)"""
        detail_page = PropertyDetailPage(mock_page)

        # Banner text present
        mock_page.evaluate = AsyncMock(return_value="property has been removed by the agent")

        # No price or address
        mock_page.query_selector = AsyncMock(return_value=None)

        result = await detail_page.is_removed()

        # Completely removed
        assert result is True

    async def test_is_removed_different_banner_phrases(self, mock_page):
        """Test is_removed recognizes different banner phrases"""
        detail_page = PropertyDetailPage(mock_page)

        phrases = [
            "property has been removed by the agent",
            "removed by the agent",
            "off the market"
        ]

        for phrase in phrases:
            mock_page.evaluate = AsyncMock(return_value=phrase)
            mock_page.query_selector = AsyncMock(return_value=None)

            result = await detail_page.is_removed()

            assert result is True, f"Failed to detect phrase: {phrase}"

    async def test_is_off_market_no_banner(self, mock_page):
        """Test is_off_market when no banner"""
        detail_page = PropertyDetailPage(mock_page)
        mock_page.evaluate = AsyncMock(return_value="Normal property text")

        result = await detail_page.is_off_market()

        assert result is False

    async def test_is_off_market_banner_with_details(self, mock_page, mock_element):
        """Test is_off_market when banner and details present"""
        detail_page = PropertyDetailPage(mock_page)

        # Banner present
        mock_page.evaluate = AsyncMock(return_value="off the market")

        # Price and address available
        mock_page.query_selector = AsyncMock(return_value=mock_element)

        result = await detail_page.is_off_market()

        assert result is True

    async def test_is_off_market_banner_no_details(self, mock_page):
        """Test is_off_market when banner but no details"""
        detail_page = PropertyDetailPage(mock_page)

        # Banner present
        mock_page.evaluate = AsyncMock(return_value="off the market")

        # No details
        mock_page.query_selector = AsyncMock(return_value=None)

        result = await detail_page.is_off_market()

        assert result is False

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
