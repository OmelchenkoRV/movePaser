"""
Search Results Page - Encapsulates search result listing page structure
"""
from typing import List, Tuple, Optional
from scraper.pages.base_page import BasePage
from scraper.utils_pom.url_utils import extract_property_id


class SearchResultsPage(BasePage):
    """
    Represents Rightmove search results listing page
    Encapsulates all selectors and interactions for search results
    """

    # Selectors (centralized)
    PROPERTY_CARD_WRAPPER = '.propertyCard-wrapper, .propertyCard'
    PROPERTY_LINKS = 'a[href^="/properties/"]'
    CARD_WRAPPER = '[class*="PropertyCard_propertyCardContainerWrapper"]'
    CARD_PRICE = '[class*="PropertyPrice_price__"]'
    CARD_STATUS = 'span[class*="Lozenge_tagContainer"]'
    CARD_LINK = 'a[href*="/properties/"]'

    def __init__(self, page):
        """
        Initialize search results page

        Args:
            page: Playwright page instance
        """
        super().__init__(page)
        self.base_url = None

    async def load_search_page(self, base_url: str, page_index: int = 0, page_size: int = 24):
        """
        Load search results page with pagination

        Args:
            base_url: Base search URL
            page_index: Pagination index (0-based)
            page_size: Results per page (default 24)
        """
        self.base_url = base_url
        offset = page_index * page_size

        # Remove existing index parameter
        clean_url = base_url.split('&index=')[0].split('?index=')[0]
        page_url = f"{clean_url}&index={offset}"

        await self.navigate(page_url)

        # Accept cookies on first page
        if page_index == 0:
            await self.accept_cookies()

        await self.wait(3000)

    async def has_property_cards(self) -> bool:
        """
        Check if property cards are present on page

        Returns:
            True if property cards found, False otherwise
        """
        return await self.is_visible(self.CARD_WRAPPER, timeout=5000)

    async def get_property_links(self) -> List[Tuple[str, str]]:
        """
        Extract all property links from current page

        Returns:
            List of tuples: (property_id, full_url)
        """
        links = await self.query_selector_all(self.PROPERTY_LINKS)

        properties = []
        for link in links:
            href = await link.get_attribute("href")
            if not href or "/properties/" not in href:
                continue

            # Clean URL
            clean = href.split("#")[0].split("?")[0]
            full_url = "https://www.rightmove.co.uk" + clean

            # Extract property ID
            property_id = extract_property_id(full_url)
            if property_id:
                properties.append((property_id, full_url))

        return properties

    async def get_property_cards(self) -> List[Tuple[str, str, Optional[int], Optional[str]]]:
        """
        Extract property cards with price and status for hash-based change detection.

        Returns:
            List of tuples: (property_id, url, price, status)
            price is an integer (pence stripped) or None if not found
            status is a string (e.g. 'SOLD STC') or None for normal listings
        """
        wrappers = await self.query_selector_all(self.CARD_WRAPPER)

        cards = []
        for wrapper in wrappers:
            # Extract link and property ID
            link_el = await wrapper.query_selector(self.CARD_LINK)
            if not link_el:
                continue
            href = await link_el.get_attribute('href')
            if not href or '/properties/' not in href:
                continue
            match = __import__('re').search(r'/properties/(\d+)', href)
            if not match:
                continue
            property_id = match.group(1)
            full_url = 'https://www.rightmove.co.uk' + href.split('#')[0].split('?')[0]

            # Extract price
            price = None
            price_el = await wrapper.query_selector(self.CARD_PRICE)
            if price_el:
                price_text = await price_el.inner_text()
                if price_text:
                    try:
                        price = int(price_text.replace('£', '').replace(',', '').strip())
                    except ValueError:
                        pass

            # Extract status (only present for SOLD STC, UNDER OFFER, etc.)
            # Uppercased to match the detail-page badge so Phase 1/Phase 2 hashes
            # stay consistent and SOLD STC properties are not re-scraped needlessly.
            status = None
            status_el = await wrapper.query_selector(self.CARD_STATUS)
            if status_el:
                status_text = await status_el.inner_text()
                if status_text and status_text.strip():
                    status = status_text.strip().upper()

            cards.append((property_id, full_url, price, status))

        return cards
