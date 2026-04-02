"""
Property Detail Page - Encapsulates individual property page structure
"""
from typing import Dict, Optional
from scraper.pages.base_page import BasePage
from scraper.property_parser import extract_property_details


class PropertyDetailPage(BasePage):
    """
    Represents individual Rightmove property detail page
    Encapsulates selectors and extraction logic
    """

    # Selectors
    PRICE_SELECTOR = '[data-testid="price"]'
    ADDRESS_SELECTOR = '[data-testid="address-label"]'
    REMOVED_BANNER_PHRASES = [
        "property has been removed by the agent",
        "removed by the agent",
        "off the market"
    ]

    def __init__(self, page):
        """
        Initialize property detail page

        Args:
            page: Playwright page instance
        """
        super().__init__(page)
        self.current_url = None

    async def load_property(self, url: str):
        """
        Navigate to property detail page

        Args:
            url: Property URL
        """
        self.current_url = url
        await self.navigate(url, timeout=30000)
        await self.wait(2000)

    async def is_removed(self) -> bool:
        """
        Check if property has been completely removed (no details available)

        Returns:
            True if property is completely gone, False otherwise
        """
        page_text = await self.evaluate("() => document.body.innerText")
        page_text_lower = page_text.lower()

        has_removal_banner = any(
            phrase in page_text_lower
            for phrase in self.REMOVED_BANNER_PHRASES
        )

        if not has_removal_banner:
            return False

        # Check if details still exist (OFF THE MARKET vs completely removed)
        has_price = await self.query_selector(self.PRICE_SELECTOR) is not None
        has_address = await self.query_selector(self.ADDRESS_SELECTOR) is not None

        # If has banner but NO details, it's completely removed
        return not (has_price or has_address)

    async def is_off_market(self) -> bool:
        """
        Check if property is OFF THE MARKET (has banner but details present)

        Returns:
            True if off market but scrapable, False otherwise
        """
        page_text = await self.evaluate("() => document.body.innerText")
        page_text_lower = page_text.lower()

        has_removal_banner = any(
            phrase in page_text_lower
            for phrase in self.REMOVED_BANNER_PHRASES
        )

        if has_removal_banner:
            # Check if details still present
            has_price = await self.query_selector(self.PRICE_SELECTOR) is not None
            has_address = await self.query_selector(self.ADDRESS_SELECTOR) is not None
            return has_price or has_address

        return False

    async def extract_details(self) -> Dict:
        """
        Extract all property details using existing parser
        Delegates to property_parser.extract_property_details()

        Returns:
            Dictionary with property data
        """
        return await extract_property_details(self.page, self.current_url)

    async def get_price(self) -> Optional[int]:
        """
        Extract price from page

        Returns:
            Property price or None
        """
        data = await self.extract_details()
        return data.get('price')

    async def get_status(self) -> Optional[str]:
        """
        Extract status from page

        Returns:
            Property status or None
        """
        data = await self.extract_details()
        return data.get('status')
