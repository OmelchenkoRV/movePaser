"""
Unit tests for SearchResultsPage
"""
import pytest
from unittest.mock import AsyncMock
from scraper.pages.search_results_page import SearchResultsPage

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@pytest.mark.asyncio
class TestSearchResultsPage:
    """Tests for SearchResultsPage class"""

    async def test_initialize_page(self, mock_page):
        """Test SearchResultsPage initialization"""
        search_page = SearchResultsPage(mock_page)

        assert search_page.page == mock_page
        assert search_page.base_url is None
        assert search_page.PROPERTY_LINKS == 'a[href^="/properties/"]'

    async def test_load_search_page_first_page(self, mock_page):
        """Test loading first search page"""
        search_page = SearchResultsPage(mock_page)
        base_url = "https://www.rightmove.co.uk/property-for-sale/find.html"

        await search_page.load_search_page(base_url, page_index=0)

        # Should navigate to page with index=0
        mock_page.goto.assert_called_once()
        call_args = mock_page.goto.call_args[0][0]
        assert "&index=0" in call_args

        # Should wait
        mock_page.wait_for_timeout.assert_called()

    async def test_load_search_page_second_page(self, mock_page):
        """Test loading second search page (pagination)"""
        search_page = SearchResultsPage(mock_page)
        base_url = "https://www.rightmove.co.uk/property-for-sale/find.html"

        await search_page.load_search_page(base_url, page_index=1, page_size=24)

        # Should navigate with index=24
        call_args = mock_page.goto.call_args[0][0]
        assert "&index=24" in call_args

    async def test_load_search_page_removes_existing_index(self, mock_page):
        """Test that existing index parameter is removed"""
        search_page = SearchResultsPage(mock_page)
        base_url = "https://www.rightmove.co.uk/property-for-sale/find.html?index=48"

        await search_page.load_search_page(base_url, page_index=0)

        # Should replace old index with new one
        call_args = mock_page.goto.call_args[0][0]
        assert "&index=0" in call_args
        assert "index=48" not in call_args

    async def test_has_property_cards_true(self, mock_page):
        """Test property cards detection when present"""
        search_page = SearchResultsPage(mock_page)
        mock_page.wait_for_selector = AsyncMock()

        result = await search_page.has_property_cards()

        assert result is True

    async def test_has_property_cards_false(self, mock_page):
        """Test property cards detection when not present"""
        search_page = SearchResultsPage(mock_page)
        mock_page.wait_for_selector = AsyncMock(side_effect=Exception())

        result = await search_page.has_property_cards()

        assert result is False

    async def test_get_property_links_empty(self, mock_page):
        """Test getting property links when none present"""
        search_page = SearchResultsPage(mock_page)
        mock_page.query_selector_all = AsyncMock(return_value=[])

        result = await search_page.get_property_links()

        assert result == []

    async def test_get_property_links_single(self, mock_page, mock_element):
        """Test getting single property link"""
        search_page = SearchResultsPage(mock_page)

        mock_element.get_attribute = AsyncMock(return_value="/properties/123456789")
        mock_page.query_selector_all = AsyncMock(return_value=[mock_element])

        result = await search_page.get_property_links()

        assert len(result) == 1
        assert result[0] == ("123456789", "https://www.rightmove.co.uk/properties/123456789")

    async def test_get_property_links_multiple(self, mock_page):
        """Test getting multiple property links"""
        search_page = SearchResultsPage(mock_page)

        # Create mock elements
        element1 = AsyncMock()
        element1.get_attribute = AsyncMock(return_value="/properties/111111111")

        element2 = AsyncMock()
        element2.get_attribute = AsyncMock(return_value="/properties/222222222")

        element3 = AsyncMock()
        element3.get_attribute = AsyncMock(return_value="/properties/333333333")

        mock_page.query_selector_all = AsyncMock(return_value=[element1, element2, element3])

        result = await search_page.get_property_links()

        assert len(result) == 3
        assert result[0][0] == "111111111"
        assert result[1][0] == "222222222"
        assert result[2][0] == "333333333"

    async def test_get_property_links_filters_invalid(self, mock_page):
        """Test that invalid links are filtered out"""
        search_page = SearchResultsPage(mock_page)

        # Create mock elements with various invalid hrefs
        valid = AsyncMock()
        valid.get_attribute = AsyncMock(return_value="/properties/123456789")

        no_href = AsyncMock()
        no_href.get_attribute = AsyncMock(return_value=None)

        wrong_path = AsyncMock()
        wrong_path.get_attribute = AsyncMock(return_value="/search/find.html")

        mock_page.query_selector_all = AsyncMock(return_value=[valid, no_href, wrong_path])

        result = await search_page.get_property_links()

        # Only valid link should be returned
        assert len(result) == 1
        assert result[0][0] == "123456789"

    async def test_get_property_links_cleans_urls(self, mock_page, mock_element):
        """Test that URLs are properly cleaned"""
        search_page = SearchResultsPage(mock_page)

        # URL with hash and query params
        mock_element.get_attribute = AsyncMock(return_value="/properties/123456789#/?channel=RES_BUY")
        mock_page.query_selector_all = AsyncMock(return_value=[mock_element])

        result = await search_page.get_property_links()

        # Should strip hash and query params
        assert result[0][1] == "https://www.rightmove.co.uk/properties/123456789"
