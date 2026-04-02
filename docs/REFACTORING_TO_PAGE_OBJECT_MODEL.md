# Refactoring Proposal: Page Object Model for run_v2.py

## Executive Summary

This document proposes refactoring `scraper/run_v2.py` from a procedural/functional style to a **Page Object Model (POM)** architecture, commonly used in automated testing frameworks.

**Current State**: Procedural with functions handling both page interactions and business logic
**Proposed State**: Object-oriented with clear separation of concerns using POM pattern

---

## Current Architecture Analysis

### Problems with Current Approach

1. **Tight Coupling**: Page interactions mixed with business logic
2. **Low Reusability**: Functions are specific to the scraping workflow
3. **Hard to Test**: Difficult to unit test without full browser context
4. **Selector Duplication**: Selectors scattered across functions
5. **No Clear Abstraction**: Page structure not explicitly modeled
6. **Difficult Maintenance**: Changes to website structure require changes throughout code

### Current Structure

```python
# run_v2.py - Procedural style
async def phase1_discover_urls(page, base_url, manager, ...):
    # Direct page interactions mixed with business logic
    await page.goto(page_url)
    links = await page.query_selector_all('a[href^="/properties/"]')
    # ... processing ...

async def phase2_smart_scrape(page, db, manager, ...):
    # More mixed concerns
    await page.goto(url)
    data = await extract_property_details(page, url)
    # ... database logic ...
```

---

## Proposed Page Object Model Architecture

### Core Principles

1. **Separation of Concerns**: Page interactions, business logic, and data models separated
2. **Single Responsibility**: Each class has one clear purpose
3. **Encapsulation**: Page structure and selectors hidden within page objects
4. **Testability**: Easy to mock and unit test components
5. **Maintainability**: Website changes isolated to page objects

### Proposed Structure

```
scraper/
├── pages/                      # Page Object classes
│   ├── __init__.py
│   ├── base_page.py           # Base page with common functionality
│   ├── search_results_page.py # Search result listing page
│   └── property_detail_page.py # Individual property page
│
├── services/                   # Business logic layer
│   ├── __init__.py
│   ├── scraper_service.py     # Main scraping orchestration
│   ├── property_state_service.py
│   └── property_scrapes_service.py
│
├── models/                     # Data transfer objects
│   ├── __init__.py
│   ├── property_data.py       # Property data model
│   ├── search_config.py       # Search configuration
│   └── scraping_result.py     # Result statistics
│
├── utils/                      # Utilities
│   ├── __init__.py
│   ├── hash_utils.py          # Hash computation
│   └── url_utils.py           # URL parsing helpers
│
└── run_v2_pom.py              # Main entry point (refactored)
```

---

## Detailed Implementation

### 1. Base Page Object

**File**: `scraper/pages/base_page.py`

```python
"""
Base Page - Common functionality for all pages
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
        self.page = page
        self._cookies_accepted = False

    async def navigate(self, url: str, wait_until: str = "domcontentloaded", timeout: int = 30000):
        """Navigate to URL with configurable wait strategy"""
        await self.page.goto(url, wait_until=wait_until, timeout=timeout)

    async def wait(self, milliseconds: int = 2000):
        """Wait for specified milliseconds"""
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
        """Check if element is visible"""
        try:
            await self.page.wait_for_selector(selector, timeout=timeout)
            return True
        except:
            return False

    async def get_text(self, selector: str) -> Optional[str]:
        """Get text content of element"""
        element = await self.page.query_selector(selector)
        return await element.inner_text() if element else None

    async def get_attribute(self, selector: str, attribute: str) -> Optional[str]:
        """Get attribute value of element"""
        element = await self.page.query_selector(selector)
        return await element.get_attribute(attribute) if element else None

    async def query_selector(self, selector: str):
        """Query single element"""
        return await self.page.query_selector(selector)

    async def query_selector_all(self, selector: str):
        """Query multiple elements"""
        return await self.page.query_selector_all(selector)

    async def evaluate(self, script: str):
        """Execute JavaScript in page context"""
        return await self.page.evaluate(script)
```

---

### 2. Search Results Page Object

**File**: `scraper/pages/search_results_page.py`

```python
"""
Search Results Page - Encapsulates search result listing page structure
"""
from typing import List, Tuple
from scraper.pages.base_page import BasePage


class SearchResultsPage(BasePage):
    """
    Represents Rightmove search results listing page
    Encapsulates all selectors and interactions for search results
    """

    # Selectors (centralized)
    PROPERTY_CARD_WRAPPER = '.propertyCard-wrapper, .propertyCard'
    PROPERTY_LINKS = 'a[href^="/properties/"]'

    def __init__(self, page):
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
        """Check if property cards are present on page"""
        return await self.is_visible(self.PROPERTY_CARD_WRAPPER, timeout=5000)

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
            property_id = self._extract_property_id(full_url)
            if property_id:
                properties.append((property_id, full_url))

        return properties

    @staticmethod
    def _extract_property_id(url: str) -> str:
        """
        Extract property ID from URL
        Example: https://www.rightmove.co.uk/properties/123456789#/ -> 123456789
        """
        parts = url.split('/properties/')
        if len(parts) > 1:
            return parts[1].split('#')[0].split('?')[0].split('/')[0]
        return None
```

---

### 3. Property Detail Page Object

**File**: `scraper/pages/property_detail_page.py`

```python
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
        super().__init__(page)
        self.current_url = None

    async def load_property(self, url: str):
        """Navigate to property detail page"""
        self.current_url = url
        await self.navigate(url, timeout=30000)
        await self.wait(2000)

    async def is_removed(self) -> bool:
        """
        Check if property has been completely removed (no details available)
        Returns True if property is completely gone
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
        Returns True if off market but scrapable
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
        """
        return await extract_property_details(self.page, self.current_url)

    async def get_price(self) -> Optional[int]:
        """Extract price from page"""
        # This would eventually replace parsing logic in property_parser
        # For now, use extract_details()
        data = await self.extract_details()
        return data.get('price')

    async def get_status(self) -> Optional[str]:
        """Extract status from page"""
        data = await self.extract_details()
        return data.get('status')
```

---

### 4. Services Layer

**File**: `scraper/services/scraper_service.py`

```python
"""
Scraper Service - Business logic for scraping workflow
Orchestrates page objects and managers
"""
from typing import Dict, List, Tuple
from scraper.pages.search_results_page import SearchResultsPage
from scraper.pages.property_detail_page import PropertyDetailPage
from scraper.services.property_state_service import PropertyStateService
from scraper.services.property_scrapes_service import PropertyScrapesService
from scraper.utils.hash_utils import compute_scrape_hash
from db.database import DatabaseConnector


class ScraperService:
    """
    Main scraping orchestration service
    Implements two-phase scraping strategy using Page Objects
    """

    def __init__(
        self,
        search_page: SearchResultsPage,
        detail_page: PropertyDetailPage,
        db: DatabaseConnector,
        state_service: PropertyStateService,
        scrapes_service: PropertyScrapesService
    ):
        self.search_page = search_page
        self.detail_page = detail_page
        self.db = db
        self.state_service = state_service
        self.scrapes_service = scrapes_service

    async def discover_urls(
        self,
        base_url: str,
        page_size: int = 24,
        max_pages: int = 50
    ) -> List[Tuple[str, str]]:
        """
        Phase 1: URL Discovery
        Collect property URLs from search pages

        Returns:
            List of (property_id, url) tuples
        """
        print("\n[PHASE 1] URL DISCOVERY")
        print("=" * 60)

        all_properties = []

        for page_num in range(max_pages):
            print(f"  [Page {page_num + 1}] Scraping search results")

            await self.search_page.load_search_page(base_url, page_num, page_size)

            # Check if page has results
            if not await self.search_page.has_property_cards():
                print(f"  [Page {page_num + 1}] Warning: No property cards found")

            # Get property links
            properties = await self.search_page.get_property_links()

            if not properties:
                print(f"  [Page {page_num + 1}] No properties found. Ending pagination.")
                break

            before_count = len(all_properties)
            all_properties.extend(properties)
            after_count = len(all_properties)

            print(f"  [Page {page_num + 1}] Found {after_count - before_count} new properties")

            if after_count == before_count:
                print(f"  [Page {page_num + 1}] No new properties. Ending pagination.")
                break

        # Save discovered URLs
        print(f"\n[PHASE 1] Discovered {len(all_properties)} properties")
        print("[PHASE 1] Inserting into property_state...")

        inserted = await self.state_service.insert_discovered_urls(all_properties)
        print(f"[PHASE 1] Inserted {inserted} new properties")
        print(f"[PHASE 1] Skipped {len(all_properties) - inserted} existing")

        return all_properties

    async def smart_scrape(self, max_properties: int = None) -> Dict:
        """
        Phase 2: Smart Scraping
        Only scrape changed properties using hash comparison

        Returns:
            Statistics dict with inserted, skipped, errors, no_change counts
        """
        print("\n[PHASE 2] SMART SCRAPING WITH CHANGE DETECTION")
        print("=" * 60)

        # Crash recovery
        recovered = await self.state_service.recover_crashed_scrapes()
        if recovered > 0:
            print(f"[PHASE 2] Recovered {recovered} crashed scrapes")

        # Get properties to check
        properties = await self.state_service.get_properties_to_check(
            limit=max_properties or 1000
        )
        print(f"[PHASE 2] Found {len(properties)} properties to recheck")

        if not properties:
            print("[PHASE 2] No properties need rechecking")
            return self._empty_result()

        stats = {
            "inserted": 0,
            "skipped": 0,
            "errors": 0,
            "no_change": 0,
            "total_checked": len(properties)
        }

        for i, prop in enumerate(properties, 1):
            result = await self._scrape_property(i, len(properties), prop)

            # Update stats
            for key in ["inserted", "skipped", "errors", "no_change"]:
                if result.get(key):
                    stats[key] += 1

        return stats

    async def _scrape_property(self, index: int, total: int, prop: Dict) -> Dict:
        """
        Scrape single property with change detection

        Returns:
            Result dict with status flag
        """
        property_id = prop['property_id']
        url = prop['url']
        stored_hash = prop['scrape_hash']

        print(f"\n[{index}/{total}] Checking: {property_id}")

        # Atomic claim
        if not await self.state_service.claim_property(property_id):
            print(f"  [SKIP] Already being scraped")
            return {"skipped": True}

        try:
            # Load property page
            await self.detail_page.load_property(url)

            # Check if removed
            if await self.detail_page.is_removed():
                return await self._handle_removed_property(property_id)

            # Extract details
            data = await self.detail_page.extract_details()

            # Compute hash for change detection
            price = data.get('price', 0)
            status = data.get('status', 'Unknown')
            new_hash = compute_scrape_hash(price, status)

            print(f"  Hash: old={stored_hash}, new={new_hash}")

            # Check if changed
            if new_hash == stored_hash:
                return await self._handle_no_change(property_id, price, status, new_hash)

            # Changed - save to database
            return await self._handle_changed_property(property_id, data, price, status, new_hash)

        except Exception as e:
            return await self._handle_error(property_id, str(e))

    async def _handle_removed_property(self, property_id: str) -> Dict:
        """Handle property that has been removed by agent"""
        print(f"  [REMOVED] Property has been removed - saving tracking record")

        data = {
            'property_id': property_id,
            'removed': True,
            'status': 'removed',
            'description': 'Property removed by agent'
        }

        success, _ = await self.db.insert_property(data)

        if success:
            print(f"  [OK] Removed property record saved")
            await self.scrapes_service.record_removed(property_id)
            await self.state_service.mark_completed_removed(property_id)
            return {"inserted": True}
        else:
            print(f"  [ERROR] Failed to save removed property")
            await self.state_service.mark_failed(property_id, "Save failed")
            return {"errors": True}

    async def _handle_no_change(
        self,
        property_id: str,
        price: int,
        status: str,
        new_hash: str
    ) -> Dict:
        """Handle property with no changes"""
        print(f"  [NO CHANGE] Skipping full scrape")

        await self.scrapes_service.record_no_change(property_id, price, status)
        await self.state_service.mark_completed(property_id, new_hash)

        return {"no_change": True}

    async def _handle_changed_property(
        self,
        property_id: str,
        data: Dict,
        price: int,
        status: str,
        new_hash: str
    ) -> Dict:
        """Handle property with changes"""
        print(f"  [CHANGED] Saving to database")

        success, db_status = await self.db.insert_property(data)

        if success:
            await self.scrapes_service.record_success(property_id, price, status)
            await self._queue_images(property_id, data)
            await self.state_service.mark_completed(property_id, new_hash)

            if db_status == 'inserted':
                print(f"  [OK] New snapshot saved")
                return {"inserted": True}
            else:
                print(f"  [SKIP] No DB changes")
                return {"skipped": True}
        else:
            await self.scrapes_service.record_failure(
                property_id,
                price,
                status,
                "Database save failed"
            )
            await self.state_service.mark_failed(property_id, "Save failed")
            print(f"  [ERROR] Database save failed")
            return {"errors": True}

    async def _handle_error(self, property_id: str, error: str) -> Dict:
        """Handle scraping error"""
        print(f"  [ERROR] Failed to scrape: {error}")

        await self.scrapes_service.record_error(property_id, error)
        await self.state_service.mark_failed(property_id, error)

        return {"errors": True}

    async def _queue_images(self, property_id: str, data: Dict):
        """Queue image download task"""
        if data.get('images') and data['images'].get('full'):
            try:
                from workers.task_queue import trigger_image_download
                task_id = await trigger_image_download(
                    property_id=property_id,
                    image_urls=data['images']['full']
                )
                print(f"  [IMAGES] Queued {len(data['images']['full'])} images (Task: #{task_id})")
            except Exception as e:
                print(f"  [WARNING] Failed to queue images: {e}")

    @staticmethod
    def _empty_result() -> Dict:
        """Return empty result stats"""
        return {
            "inserted": 0,
            "skipped": 0,
            "errors": 0,
            "no_change": 0,
            "total_checked": 0
        }
```

---

### 5. Main Entry Point (Refactored)

**File**: `scraper/run_v2_pom.py`

```python
"""
Scraper V2 - Page Object Model Implementation
Clean separation of concerns using POM pattern
"""
import asyncio
from playwright.async_api import async_playwright
from scraper.pages.search_results_page import SearchResultsPage
from scraper.pages.property_detail_page import PropertyDetailPage
from scraper.services.scraper_service import ScraperService
from scraper.services.property_state_service import PropertyStateService
from scraper.services.property_scrapes_service import PropertyScrapesService
from scraper.search_urls import get_enabled_urls
from db.database import DatabaseConnector
from db.config import DB_CONFIG
import asyncpg


async def main():
    """Main entry point - Page Object Model style"""

    # Get enabled search URLs
    search_configs = get_enabled_urls()
    if not search_configs:
        print("[ERROR] No enabled search URLs found!")
        return

    print("\n" + "=" * 80)
    print("RIGHTMOVE SCRAPER V2 - PAGE OBJECT MODEL")
    print("=" * 80)
    print(f"Search URLs to process: {len(search_configs)}")
    for i, config in enumerate(search_configs, 1):
        print(f"  {i}. {config.get('description', 'No description')}")
    print("=" * 80)

    # Initialize database
    db = DatabaseConnector()
    try:
        await db.connect(**DB_CONFIG)
        await db.init_schema()
        print("[OK] Database connected")
    except Exception as e:
        print(f"[ERROR] Database connection failed: {e}")
        return

    # Initialize services
    pool = await asyncpg.create_pool(**DB_CONFIG)
    state_service = PropertyStateService(pool)
    scrapes_service = PropertyScrapesService(pool)
    print("[OK] Services initialized")

    # Initialize browser and page objects
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page()

        # Create page objects
        search_page = SearchResultsPage(page)
        detail_page = PropertyDetailPage(page)

        # Create scraper service
        scraper = ScraperService(
            search_page=search_page,
            detail_page=detail_page,
            db=db,
            state_service=state_service,
            scrapes_service=scrapes_service
        )

        # Process each search URL
        all_results = []
        for i, config in enumerate(search_configs, 1):
            try:
                result = await process_search(scraper, config, i, len(search_configs))
                all_results.append(result)
            except Exception as e:
                print(f"[ERROR] Search {i} failed: {e}")
                import traceback
                traceback.print_exc()

        await browser.close()

    # Print summary
    print_summary(all_results, len(search_configs))

    # Cleanup
    await pool.close()
    await db.disconnect()


async def process_search(scraper: ScraperService, config: dict, num: int, total: int) -> dict:
    """Process single search URL"""
    url = config["url"]
    description = config.get("description", "No description")

    print("\n" + "=" * 80)
    print(f"SEARCH {num}/{total}: {description}")
    print("=" * 80)

    # Phase 1: Discover URLs
    discovered = await scraper.discover_urls(url)

    # Phase 2: Smart scraping
    stats = await scraper.smart_scrape()

    # Print search summary
    print("\n" + "-" * 80)
    print(f"SEARCH {num} COMPLETE: {description}")
    print("-" * 80)
    print(f"  • Discovered: {len(discovered)}")
    print(f"  • Checked: {stats['total_checked']}")
    print(f"  • No changes: {stats['no_change']}")
    print(f"  • New snapshots: {stats['inserted']}")
    print(f"  • Skipped: {stats['skipped']}")
    print(f"  • Errors: {stats['errors']}")
    print("-" * 80)

    return stats


def print_summary(results: list, total_searches: int):
    """Print overall summary"""
    print("\n" + "=" * 80)
    print("SCRAPING COMPLETE - OVERALL SUMMARY")
    print("=" * 80)

    total_checked = sum(r.get('total_checked', 0) for r in results)
    total_no_change = sum(r.get('no_change', 0) for r in results)
    total_inserted = sum(r.get('inserted', 0) for r in results)
    total_skipped = sum(r.get('skipped', 0) for r in results)
    total_errors = sum(r.get('errors', 0) for r in results)

    print(f"Searches processed: {len(results)}/{total_searches}")
    print(f"Properties checked: {total_checked}")
    print(f"No changes: {total_no_change}")
    print(f"New snapshots: {total_inserted}")
    print(f"Skipped: {total_skipped}")
    print(f"Errors: {total_errors}")
    print("=" * 80)


if __name__ == "__main__":
    asyncio.run(main())
```

---

## Benefits of Page Object Model

### 1. Separation of Concerns

**Before**:
```python
# Mixed concerns in one function
async def phase1_discover_urls(page, base_url, manager, ...):
    await page.goto(page_url)  # Page interaction
    links = await page.query_selector_all('a')  # Page interaction
    property_urls.append((id, url))  # Business logic
    await manager.insert_discovered_urls(urls)  # Database logic
```

**After**:
```python
# Page Object - handles ONLY page interactions
class SearchResultsPage:
    async def get_property_links(self):
        return await self.query_selector_all(self.PROPERTY_LINKS)

# Service - handles ONLY business logic
class ScraperService:
    async def discover_urls(self):
        properties = await self.search_page.get_property_links()
        await self.state_service.insert_discovered_urls(properties)
```

### 2. Improved Testability

**Before**: Hard to test without full browser
```python
# Can't test without launching browser
async def phase1_discover_urls(page, base_url, ...):
    # Requires real page object
```

**After**: Easy to mock page objects
```python
# Unit test with mocked page
async def test_scraper_service():
    mock_search_page = Mock(SearchResultsPage)
    mock_search_page.get_property_links.return_value = [("123", "url")]

    scraper = ScraperService(search_page=mock_search_page, ...)
    result = await scraper.discover_urls("http://...")

    assert len(result) == 1
```

### 3. Centralized Selectors

**Before**: Selectors scattered
```python
links = await page.query_selector_all('a[href^="/properties/"]')  # Line 96
price = await page.query_selector('[data-testid="price"]')  # Line 245
```

**After**: Selectors in one place
```python
class SearchResultsPage:
    PROPERTY_LINKS = 'a[href^="/properties/"]'  # Centralized

class PropertyDetailPage:
    PRICE_SELECTOR = '[data-testid="price"]'  # Centralized
```

**When website changes, update selectors in ONE place!**

### 4. Reusability

**Before**: Functions specific to workflow
```python
# Can only be used in this exact workflow
async def phase1_discover_urls(page, base_url, manager, page_size, max_pages):
    ...
```

**After**: Page objects reusable
```python
# Can be reused in any workflow
search_page = SearchResultsPage(page)
properties = await search_page.get_property_links()

# Use in different contexts
detail_page = PropertyDetailPage(page)
price = await detail_page.get_price()
```

### 5. Better Maintenance

**Website Structure Change Example**:

**Before**: Update in multiple places
```python
# Line 96
links = await page.query_selector_all('a[href^="/properties/"]')
# Line 245
more_links = await page.query_selector_all('a[href^="/properties/"]')
# Line 380
even_more = await page.query_selector_all('a[href^="/properties/"]')
```

**After**: Update in ONE place
```python
class SearchResultsPage:
    PROPERTY_LINKS = 'a[href^="/property-details/"]'  # Changed once!
```

---

## Migration Strategy

### Phase 1: Create Infrastructure (No Breaking Changes)

1. Create `scraper/pages/` directory
2. Create `scraper/services/` directory
3. Create `scraper/models/` directory
4. Implement base classes
5. **Keep existing run_v2.py working**

### Phase 2: Implement Page Objects

1. Implement `BasePage`
2. Implement `SearchResultsPage`
3. Implement `PropertyDetailPage`
4. Add tests for page objects

### Phase 3: Implement Services

1. Create wrapper services for managers
2. Implement `ScraperService`
3. Add tests for services

### Phase 4: Create New Entry Point

1. Create `run_v2_pom.py`
2. Test alongside `run_v2.py`
3. Compare results

### Phase 5: Cutover

1. Verify `run_v2_pom.py` works correctly
2. Deprecate `run_v2.py`
3. Update documentation

---

## Testing Strategy

### Unit Tests

```python
# tests/test_search_results_page.py
import pytest
from unittest.mock import AsyncMock, Mock

@pytest.mark.asyncio
async def test_get_property_links():
    # Mock page
    mock_page = AsyncMock()
    mock_link = AsyncMock()
    mock_link.get_attribute.return_value = "/properties/123456789"
    mock_page.query_selector_all.return_value = [mock_link]

    # Test
    search_page = SearchResultsPage(mock_page)
    properties = await search_page.get_property_links()

    # Assert
    assert len(properties) == 1
    assert properties[0][0] == "123456789"
```

### Integration Tests

```python
# tests/test_scraper_service.py
@pytest.mark.asyncio
async def test_discover_urls_integration():
    # Use real browser with test search page
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        page = await browser.new_page()

        search_page = SearchResultsPage(page)
        # ... test with real page
```

---

## Comparison: Before vs After

### Code Organization

**Before**:
```
scraper/
├── run_v2.py (436 lines)
├── property_parser.py
└── utils.py
```

**After**:
```
scraper/
├── pages/
│   ├── base_page.py (60 lines)
│   ├── search_results_page.py (80 lines)
│   └── property_detail_page.py (100 lines)
├── services/
│   ├── scraper_service.py (200 lines)
│   └── ...
├── run_v2_pom.py (100 lines)
└── property_parser.py (reused)
```

### Readability

**Before**: Mixed concerns, hard to follow
```python
async def phase1_discover_urls(page, base_url, manager, page_size, max_pages):
    # 60 lines mixing page interactions, parsing, database logic
```

**After**: Clear responsibilities
```python
# Page Object - ONLY page interactions (30 lines)
class SearchResultsPage:
    async def get_property_links(self): ...

# Service - ONLY business logic (40 lines)
class ScraperService:
    async def discover_urls(self): ...
```

### Maintenance Cost

**Website Change (Rightmove updates HTML)**:

**Before**: Find and update selectors in 5+ places
**After**: Update selector constant in ONE page object class

---

## Conclusion

The Page Object Model refactoring provides:

✅ **Better separation of concerns**
✅ **Improved testability**
✅ **Centralized selectors**
✅ **Reusable components**
✅ **Easier maintenance**
✅ **Industry-standard pattern**

**Recommendation**: Implement gradually using the proposed migration strategy. Start with Phase 1 (infrastructure) without breaking existing code.

---

## Next Steps

1. Review this proposal with team
2. Create feature branch: `feature/pom-refactoring`
3. Implement Phase 1 (infrastructure)
4. Implement Phase 2 (page objects)
5. Write tests as you go
6. Implement Phase 3-5 after validation

---

**Document Version**: 1.0
**Date**: 2026-04-02
**Author**: Refactoring Proposal
