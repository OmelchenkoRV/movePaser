"""
Unit tests for BasePage
"""
import pytest
from unittest.mock import AsyncMock
from scraper.pages.base_page import BasePage

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@pytest.mark.asyncio
class TestBasePage:
    """Tests for BasePage class"""

    async def test_initialize_page(self, mock_page):
        """Test BasePage initialization"""
        base_page = BasePage(mock_page)

        assert base_page.page == mock_page
        assert base_page._cookies_accepted is False

    async def test_navigate(self, mock_page):
        """Test navigation to URL"""
        base_page = BasePage(mock_page)
        url = "https://www.rightmove.co.uk/test"

        await base_page.navigate(url)

        mock_page.goto.assert_called_once_with(
            url,
            wait_until="domcontentloaded",
            timeout=30000
        )

    async def test_navigate_with_custom_params(self, mock_page):
        """Test navigation with custom parameters"""
        base_page = BasePage(mock_page)
        url = "https://www.rightmove.co.uk/test"

        await base_page.navigate(url, wait_until="load", timeout=60000)

        mock_page.goto.assert_called_once_with(
            url,
            wait_until="load",
            timeout=60000
        )

    async def test_wait(self, mock_page):
        """Test wait functionality"""
        base_page = BasePage(mock_page)

        await base_page.wait(5000)

        mock_page.wait_for_timeout.assert_called_once_with(5000)

    async def test_wait_default_timeout(self, mock_page):
        """Test wait with default timeout"""
        base_page = BasePage(mock_page)

        await base_page.wait()

        mock_page.wait_for_timeout.assert_called_once_with(2000)

    async def test_accept_cookies_once(self, mock_page):
        """Test cookies are accepted only once"""
        base_page = BasePage(mock_page)

        await base_page.accept_cookies()
        await base_page.accept_cookies()

        # Should only run once due to idempotency
        assert base_page._cookies_accepted is True

    async def test_is_visible_element_present(self, mock_page):
        """Test element visibility check when element present"""
        base_page = BasePage(mock_page)
        mock_page.wait_for_selector = AsyncMock()

        result = await base_page.is_visible(".test-selector")

        assert result is True
        mock_page.wait_for_selector.assert_called_once()

    async def test_is_visible_element_not_present(self, mock_page):
        """Test element visibility check when element not present"""
        base_page = BasePage(mock_page)
        mock_page.wait_for_selector = AsyncMock(side_effect=Exception())

        result = await base_page.is_visible(".test-selector")

        assert result is False

    async def test_get_text_element_exists(self, mock_page, mock_element):
        """Test getting text when element exists"""
        base_page = BasePage(mock_page)
        mock_element.inner_text = AsyncMock(return_value="Test Text")
        mock_page.query_selector = AsyncMock(return_value=mock_element)

        result = await base_page.get_text(".test-selector")

        assert result == "Test Text"

    async def test_get_text_element_not_exists(self, mock_page):
        """Test getting text when element doesn't exist"""
        base_page = BasePage(mock_page)
        mock_page.query_selector = AsyncMock(return_value=None)

        result = await base_page.get_text(".test-selector")

        assert result is None

    async def test_get_attribute_element_exists(self, mock_page, mock_element):
        """Test getting attribute when element exists"""
        base_page = BasePage(mock_page)
        mock_element.get_attribute = AsyncMock(return_value="/properties/123")
        mock_page.query_selector = AsyncMock(return_value=mock_element)

        result = await base_page.get_attribute("a", "href")

        assert result == "/properties/123"

    async def test_get_attribute_element_not_exists(self, mock_page):
        """Test getting attribute when element doesn't exist"""
        base_page = BasePage(mock_page)
        mock_page.query_selector = AsyncMock(return_value=None)

        result = await base_page.get_attribute("a", "href")

        assert result is None

    async def test_query_selector(self, mock_page, mock_element):
        """Test querying single element"""
        base_page = BasePage(mock_page)
        mock_page.query_selector = AsyncMock(return_value=mock_element)

        result = await base_page.query_selector(".test")

        assert result == mock_element

    async def test_query_selector_all(self, mock_page, mock_element):
        """Test querying multiple elements"""
        base_page = BasePage(mock_page)
        elements = [mock_element, mock_element]
        mock_page.query_selector_all = AsyncMock(return_value=elements)

        result = await base_page.query_selector_all(".test")

        assert len(result) == 2

    async def test_evaluate(self, mock_page):
        """Test JavaScript evaluation"""
        base_page = BasePage(mock_page)
        mock_page.evaluate = AsyncMock(return_value="result")

        result = await base_page.evaluate("() => document.body.innerText")

        assert result == "result"
        mock_page.evaluate.assert_called_once()
