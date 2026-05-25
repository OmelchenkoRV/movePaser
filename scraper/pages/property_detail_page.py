"""
Property Detail Page - Encapsulates individual property page structure
"""
from typing import Dict, Optional
from scraper.pages.base_page import BasePage
from scraper.property_parser import extract_property_details
from scraper.utils_pom.page_signals import has_property_details


class PropertyDetailPage(BasePage):
    """
    Represents individual Rightmove property detail page
    Encapsulates selectors and extraction logic
    """

    # Specific Rightmove removal wording. "off the market" is deliberately
    # excluded - it appears in unrelated UI on live property pages and is
    # only a meaningful signal alongside the property-details check below.
    REMOVED_PHRASES = (
        "property has been removed by the agent",
        "removed by the agent",
        "couldn't find the property",
        "removed the details",
        "agent marketing the property has removed",
        "link you have used is incorrect",
    )

    # Off-market also includes the "off the market" wording, but it only
    # counts as off-market when the page still exposes property details.
    OFF_MARKET_PHRASES = REMOVED_PHRASES + ("off the market",)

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
        Check if property has been completely removed (no details available).

        Authoritative signal first: if real property data is present on the
        page, it is not removed - regardless of any removal-shaped text
        elsewhere in the DOM (cookie banners, save-search prompts, footer
        copy, etc.). Only when no property data is detected do we fall back
        to scanning for specific Rightmove removal phrases.
        """
        if await has_property_details(self.page):
            return False

        page_text = await self.evaluate("() => document.body.innerText")
        page_text_lower = page_text.lower()
        return any(phrase in page_text_lower for phrase in self.REMOVED_PHRASES)

    async def is_off_market(self) -> bool:
        """
        Check if property is OFF THE MARKET (removal banner shown but
        property details are still on the page).
        """
        page_text = await self.evaluate("() => document.body.innerText")
        page_text_lower = page_text.lower()

        has_banner = any(
            phrase in page_text_lower for phrase in self.OFF_MARKET_PHRASES
        )
        if not has_banner:
            return False

        return await has_property_details(self.page)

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
