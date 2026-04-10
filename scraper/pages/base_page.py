"""
Base Page - Common functionality for all page objects
Follows Selenium/Playwright Page Object Model pattern
"""
from playwright.async_api import Page
from typing import Optional


class BasePage:
    """
    Base class for all page objects
    Provides common functionality like navigation, waiting, cookie handling
    """

    def __init__(self, page: Page):
        """
        Initialize base page

        Args:
            page: Playwright page instance
        """
        self.page = page
        self._cookies_accepted = False

    async def navigate(self, url: str, wait_until: str = "domcontentloaded", timeout: int = 30000):
        """
        Navigate to URL with configurable wait strategy

        Args:
            url: URL to navigate to
            wait_until: When to consider navigation complete
            timeout: Navigation timeout in milliseconds
        """
        await self.page.goto(url, wait_until=wait_until, timeout=timeout)

    async def wait(self, milliseconds: int = 2000):
        """
        Wait for specified milliseconds

        Args:
            milliseconds: Time to wait
        """
        await self.page.wait_for_timeout(milliseconds)

    async def accept_cookies(self):
        """
        Accept cookie consent (idempotent - only runs once per session)
        Uses existing accept_cookies utility
        """
        if not self._cookies_accepted:
            from scraper.utils import accept_cookies
            await accept_cookies(self.page)
            self._cookies_accepted = True

    async def is_visible(self, selector: str, timeout: int = 5000) -> bool:
        """
        Check if element is visible

        Args:
            selector: CSS selector
            timeout: Timeout in milliseconds

        Returns:
            True if element is visible, False otherwise
        """
        try:
            await self.page.wait_for_selector(selector, timeout=timeout)
            return True
        except Exception:
            return False

    async def get_text(self, selector: str) -> Optional[str]:
        """
        Get text content of element

        Args:
            selector: CSS selector

        Returns:
            Element text or None if not found
        """
        element = await self.page.query_selector(selector)
        return await element.inner_text() if element else None

    async def get_attribute(self, selector: str, attribute: str) -> Optional[str]:
        """
        Get attribute value of element

        Args:
            selector: CSS selector
            attribute: Attribute name

        Returns:
            Attribute value or None if not found
        """
        element = await self.page.query_selector(selector)
        return await element.get_attribute(attribute) if element else None

    async def query_selector(self, selector: str):
        """
        Query single element

        Args:
            selector: CSS selector

        Returns:
            Element or None
        """
        return await self.page.query_selector(selector)

    async def query_selector_all(self, selector: str):
        """
        Query multiple elements

        Args:
            selector: CSS selector

        Returns:
            List of elements
        """
        return await self.page.query_selector_all(selector)

    async def evaluate(self, script: str):
        """
        Execute JavaScript in page context

        Args:
            script: JavaScript code to execute

        Returns:
            Script result
        """
        return await self.page.evaluate(script)
