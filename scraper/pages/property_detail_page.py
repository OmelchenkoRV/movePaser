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

    # Tier 1 signal: stable BEM class Rightmove ships on the unpublished
    # banner. Existence of any element matching this prefix is decisive -
    # the wrapper is purpose-built for the removed state and never
    # appears on live listings.
    UNPUBLISHED_BANNER_SELECTOR = "div[class*='propertyUnpublished']"

    # Tier 2 signal: exact wording Rightmove only renders on the agent-
    # withdrawal banner, even in the "blurred details" mode where
    # PAGE_MODEL still ships data alongside the banner. Safe to trust
    # the phrase regardless of has_property_details.
    STRONG_REMOVAL_PHRASE = "property has been removed by the agent"

    # Tier 3 signals: generic removal-shaped wording that could appear on
    # cookie banners or footer copy on live pages. Only trusted when no
    # property data is detected. Generic phrases such as "off the market"
    # or "property you're looking for" are deliberately excluded - they
    # appear in unrelated UI on live property pages.
    REMOVED_PHRASES = (
        "removed by the agent",
        "couldn't find the property",
        "removed the details",
        "agent marketing the property has removed",
        "link you have used is incorrect",
    )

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
        # Guarded by BasePage._cookies_accepted: runs the banner scan at
        # most once per page instance. The raw util scans every ad iframe
        # with wait_for_selector timeouts (~80s when the banner is absent),
        # which used to run on EVERY property via extract_property_details
        # and dominated scrape-task runtime.
        await self.accept_cookies()
        await self.wait(2000)

    async def is_removed(self) -> bool:
        """
        Three-tier removal detection, ordered most-specific to most-lenient.

        Tier 1: stable BEM class selector. Existence of any element
        matching `div[class*='propertyUnpublished']` is decisive - the
        wrapper is purpose-built for the removed state.

        Tier 2: strong phrase in body text. Catches the "blurred details"
        mode where Rightmove still ships PAGE_MODEL data alongside an
        obfuscated-class banner. The phrase is specific to the agent-
        withdrawal banner, so it's safe to trust even when
        has_property_details() returns True - which is why the old
        ordering (has_property_details first) silently missed this case.

        Tier 3: weak phrases with no-data guard. Catches any 404-shaped
        page that doesn't render either of the above signals; the no-data
        guard prevents cookie-banner false positives on live pages.
        """
        # Tier 1
        try:
            if await self.page.query_selector(self.UNPUBLISHED_BANNER_SELECTOR):
                return True
        except Exception:
            pass

        # Tier 2 + Tier 3 share one body-text read.
        page_text = await self.evaluate("() => document.body.innerText")
        page_text_lower = page_text.lower()

        if self.STRONG_REMOVAL_PHRASE in page_text_lower:
            return True

        if await has_property_details(self.page):
            return False

        return any(phrase in page_text_lower for phrase in self.REMOVED_PHRASES)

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
