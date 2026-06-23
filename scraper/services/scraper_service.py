"""
Scraper Service - Business logic for scraping workflow
Orchestrates page objects and managers
"""
import asyncio
from typing import Callable, Dict, List, Optional, Tuple
from scraper.pages.search_results_page import SearchResultsPage
from scraper.pages.property_detail_page import PropertyDetailPage
from scraper.services.property_state_service import PropertyStateService
from scraper.services.property_scrapes_service import PropertyScrapesService
from scraper.utils_pom.hash_utils import compute_scrape_hash, compute_scrape_hash_from_card
from db.database import DatabaseConnector

CRASH_PHRASES = ("Page crashed", "Target crashed", "Target closed", "Browser closed")


class ScraperService:
    """
    Main scraping orchestration service
    Implements two-phase scraping strategy using Page Objects
    """

    PAGE_RECYCLE_INTERVAL = 10  # close and reopen the page every N properties
    # Watchdog: cancel a property scrape after this many seconds. Bumped from
    # 90s after several legitimately active, image-heavy Rightmove listings
    # (verified via WebFetch as ACTIVE) were getting cancelled mid-render and
    # eventually drained their 5-retry budget. 120s buys headroom for heavy
    # pages without keeping a truly hung scrape alive much longer.
    PER_PROPERTY_TIMEOUT_SECONDS = 120

    def __init__(
        self,
        search_page: SearchResultsPage,
        detail_page: PropertyDetailPage,
        db: DatabaseConnector,
        state_service: PropertyStateService,
        scrapes_service: PropertyScrapesService,
        on_browser_crash: Optional[Callable] = None,
        on_page_recycle: Optional[Callable] = None
    ):
        """
        Initialize scraper service

        Args:
            search_page: Search results page object
            detail_page: Property detail page object
            db: Database connector
            state_service: Property state service
            scrapes_service: Property scrapes service
            on_browser_crash: Async callable that restarts the browser and returns
                              new (search_page, detail_page) objects. When provided,
                              browser crashes are recovered inside smart_scrape so
                              the remaining properties in the batch continue processing.
            on_page_recycle: Async callable that closes and reopens the page and
                             returns new (search_page, detail_page) objects. Called
                             every PAGE_RECYCLE_INTERVAL properties to release
                             accumulated JS heap and event listeners.
        """
        self.search_page = search_page
        self.detail_page = detail_page
        self.db = db
        self.state_service = state_service
        self.scrapes_service = scrapes_service
        self.on_browser_crash = on_browser_crash
        self.on_page_recycle = on_page_recycle

    async def discover_urls(
        self,
        base_url: str,
        page_size: int = 24,
        max_pages: int = 50
    ) -> List[Tuple[str, str]]:
        """
        Phase 1: URL Discovery with hash-based change detection.

        Extracts price and status from each search result card and computes a
        hash. Only properties whose hash has changed (or are new) are reset to
        idle — avoiding pointless re-scrapes of unchanged properties.

        Args:
            base_url: Search URL
            page_size: Results per page
            max_pages: Maximum pages to scrape

        Returns:
            List of (property_id, url) tuples for all discovered properties
        """
        print("\n[PHASE 1] URL DISCOVERY (hash-based change detection)")
        print("=" * 60)

        all_cards = []  # (property_id, url, scrape_hash)
        seen_ids: set = set()

        for page_num in range(max_pages):
            print(f"  [Page {page_num + 1}] Scraping search results (index={page_num * page_size})")

            await self.search_page.load_search_page(base_url, page_num, page_size)

            if not await self.search_page.has_property_cards():
                print(f"  [Page {page_num + 1}] Warning: No property cards found")

            # Get cards with price + status for hash computation
            cards = await self.search_page.get_property_cards()

            if not cards:
                print(f"  [Page {page_num + 1}] No properties found. Ending pagination.")
                break

            new_cards = []
            for property_id, url, price, status in cards:
                if property_id not in seen_ids:
                    seen_ids.add(property_id)
                    scrape_hash = compute_scrape_hash_from_card(price, status)
                    new_cards.append((property_id, url, scrape_hash))

            all_cards.extend(new_cards)
            print(f"  [Page {page_num + 1}] New properties found: {len(new_cards)}")

            if not new_cards:
                print(f"  [Page {page_num + 1}] No new properties. Pagination complete.")
                break

        print(f"\n[PHASE 1] Discovered {len(all_cards)} properties")
        print("[PHASE 1] Inserting into property_state...")

        stats = await self.state_service.insert_discovered_urls_with_hash(all_cards)
        print(f"[PHASE 1] Inserted {stats['inserted']} new properties")
        print(f"[PHASE 1] Reset {stats['reset']} changed properties to idle")
        print(f"[PHASE 1] Skipped {stats['skipped']} unchanged properties")

        return [(pid, url) for pid, url, _ in all_cards]

    async def smart_scrape(self, max_properties: int = None) -> Dict:
        """
        Phase 2: Smart Scraping
        Only scrape changed properties using hash comparison

        Args:
            max_properties: Maximum properties to scrape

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
            # Recycle the page every PAGE_RECYCLE_INTERVAL properties to release
            # accumulated JS heap and event listeners before they cause an OOM.
            if i > 1 and (i - 1) % self.PAGE_RECYCLE_INTERVAL == 0 and self.on_page_recycle:
                try:
                    self.search_page, self.detail_page = await self.on_page_recycle()
                    print(f"[MEM] Page recycled after {i - 1} properties")
                except Exception as recycle_e:
                    print(f"[MEM] Page recycle failed: {recycle_e}")

            property_id = prop['property_id']
            try:
                result = await asyncio.wait_for(
                    self._scrape_property(i, len(properties), prop),
                    timeout=self.PER_PROPERTY_TIMEOUT_SECONDS,
                )
            except asyncio.TimeoutError:
                # Watchdog: the scrape stalled (e.g. Playwright frame detached,
                # then waited forever on a selector that will never resolve).
                # Mark failed so the property gets retried on the next cycle,
                # then swap in a fresh browser - the current page is poisoned.
                error_msg = (
                    f"Scrape timeout (>{self.PER_PROPERTY_TIMEOUT_SECONDS}s) - watchdog"
                )
                print(
                    f"[WATCHDOG] {property_id} exceeded "
                    f"{self.PER_PROPERTY_TIMEOUT_SECONDS}s, marking failed"
                )
                await self.state_service.mark_failed(property_id, error_msg)
                # Also persist a property_scrapes row. Without this the
                # watchdog path is invisible to the audit feed and "what
                # failed today" queries return empty even when the run had
                # timeouts (the symptom that surfaced this gap).
                await self.scrapes_service.record_error(property_id, error_msg)
                if self.on_browser_crash:
                    try:
                        self.search_page, self.detail_page = await self.on_browser_crash()
                        print("[WATCHDOG] Browser restarted after timeout")
                    except Exception as restart_e:
                        print(f"[WATCHDOG] Browser restart failed: {restart_e}")
                        break
                result = {"errors": True}
            except Exception as e:
                if any(phrase in str(e) for phrase in CRASH_PHRASES) and self.on_browser_crash:
                    print(f"[CRASH] Browser crash on property {property_id}, restarting browser...")
                    try:
                        self.search_page, self.detail_page = await self.on_browser_crash()
                        print("[CRASH] Browser restarted, continuing with next property")
                    except Exception as restart_e:
                        print(f"[CRASH] Browser restart failed: {restart_e}")
                        break
                    result = {"errors": True}
                else:
                    raise

            # Update stats
            for key in ["inserted", "skipped", "errors", "no_change"]:
                if result.get(key):
                    stats[key] += 1

        return stats

    async def _scrape_property(self, index: int, total: int, prop: Dict) -> Dict:
        """
        Scrape single property with change detection

        Args:
            index: Current property index
            total: Total properties
            prop: Property dictionary

        Returns:
            Result dict with status flag
        """
        property_id = prop['property_id']
        url = prop['url']

        print(f"\n[{index}/{total}] Checking: {property_id}")

        # Atomic claim
        if not await self.state_service.claim_property(property_id):
            print("  [SKIP] Already being scraped")
            return {"skipped": True}

        try:
            # Load property page
            await self.detail_page.load_property(url)

            # Check if removed
            if await self.detail_page.is_removed():
                return await self._handle_removed_property(property_id)

            # Extract details
            data = await self.detail_page.extract_details()

            price = data.get('price', 0)
            status = data.get('status', 'Unknown')

            # Recompute the state hash so Phase 1 can compare cards next cycle.
            # Whether to write a snapshot is decided by has_changes() inside
            # insert_property, which compares against the latest snapshot - not
            # against stored_hash, which Phase 1 overwrites with the card state.
            new_hash = compute_scrape_hash(price, status)

            return await self._handle_changed_property(property_id, data, price, status, new_hash)

        except Exception as e:
            error_msg = str(e)
            # Playwright page/browser crashes cannot be recovered on the same page
            # instance – mark this property as failed first so it is not retried
            # on the next run, then re-raise so the caller can restart the browser.
            # Also persist a property_scrapes row so the crash appears in the audit
            # feed; without this, "what failed today" SQL returns nothing for
            # crashes (the same gap that previously hid watchdog timeouts).
            if any(phrase in error_msg for phrase in CRASH_PHRASES):
                await self.state_service.mark_failed(property_id, error_msg)
                await self.scrapes_service.record_error(property_id, error_msg)
                raise
            return await self._handle_error(property_id, error_msg)

    async def _handle_removed_property(self, property_id: str) -> Dict:
        """
        Handle property that has been removed by agent.

        Inherits display fields from the last-known snapshot (price,
        bedrooms, property_type, address, description, etc.) so the
        notification email card stays recognisable. The REMOVED badge
        alone signals the withdrawal; the rest of the card should show
        what the property WAS, not a wall of "Price not available - N/A
        bed Unknown type" placeholders.

        Status is intentionally NOT inherited - we set it to 'removed'
        so the snapshot's status_id points at the removed row, which is
        what is_removed and the email suppression rule key off.

        Args:
            property_id: Property ID

        Returns:
            Result dictionary
        """
        print("  [REMOVED] Property has been removed - saving tracking record")

        # Inherit from the most recent snapshot if one exists.
        latest = await self.db.get_latest_snapshot(property_id)

        data: Dict = {
            'property_id': property_id,
            'removed': True,
            # Canonical name in DB is 'OFF THE MARKET' since Alembic 007.
            # 'removed' is the Rightmove-side label we detect; internally
            # we collapse it into the broader OFF THE MARKET status.
            'status': 'OFF THE MARKET',
        }

        if latest:
            # Inherit scalar display fields when present.
            for key in (
                'price', 'bedrooms', 'bathrooms', 'description',
                'added_on', 'reduced_on', 'size', 'council_tax_band',
                'full_address',
            ):
                value = latest.get(key)
                if value is not None:
                    data[key] = value
            # Coordinates expected as a dict by insert_property.
            lat, lon = latest.get('latitude'), latest.get('longitude')
            if lat is not None and lon is not None:
                data['coordinates'] = {'latitude': lat, 'longitude': lon}
            # Lookup NAMES so insert_property's get_or_create paths reuse
            # the same rows. offer_type maps to price_qualifier on data.
            if latest.get('property_type'):
                data['property_type'] = latest['property_type']
            if latest.get('offer_type'):
                data['price_qualifier'] = latest['offer_type']
            if latest.get('tenure'):
                data['tenure'] = latest['tenure']
            # Inherit the address pointer directly. Without this, the
            # downstream insert_property() call goes through
            # get_or_create_address(building=None, place_id=None, ...),
            # which returns None due to its early-out guard, and the
            # snapshot ends up with address_id=NULL. The email then
            # renders "Location not available" even though every other
            # display field inherited correctly. (Bug observed for
            # properties 171537146 / 171522491 / 171513197.)
            if latest.get('address_id') is not None:
                data['address_id'] = latest['address_id']
        else:
            # First-ever observation is already gone - we have no prior
            # data to inherit. Fall back to the placeholder so the email
            # has SOMETHING to render rather than NULLs everywhere.
            data['description'] = 'Property off the market'

        success, _ = await self.db.insert_property(data)

        if success:
            print("  [OK] Removed property record saved")
            await self.scrapes_service.record_removed(property_id)
            await self.state_service.mark_completed_removed(property_id)
            return {"inserted": True}
        else:
            print("  [ERROR] Failed to save removed property")
            await self.state_service.mark_failed(property_id, "Save failed")
            return {"errors": True}

    async def _handle_changed_property(
        self,
        property_id: str,
        data: Dict,
        price: int,
        status: str,
        new_hash: str
    ) -> Dict:
        """
        Persist a scraped property.

        insert_property() runs has_changes() internally and only writes a new
        snapshot when the data differs from the latest one; otherwise it reports
        'skipped' and no snapshot is created.

        Args:
            property_id: Property ID
            data: Full property data
            price: Property price
            status: Property status
            new_hash: Content hash

        Returns:
            Result dictionary
        """
        print("  [CHECK] Saving to database")

        success, db_status = await self.db.insert_property(data)

        if not success:
            await self.scrapes_service.record_failure(
                property_id,
                price,
                status,
                "Database save failed"
            )
            await self.state_service.mark_failed(property_id, "Save failed")
            print("  [ERROR] Database save failed")
            return {"errors": True}

        await self.scrapes_service.record_success(property_id, price, status)
        await self.state_service.mark_completed(property_id, new_hash)

        if db_status == 'inserted':
            await self._queue_images(property_id, data)
            print("  [OK] New snapshot saved")
            return {"inserted": True}

        print("  [NO CHANGE] Identical to latest snapshot")
        return {"no_change": True}

    async def _handle_error(self, property_id: str, error: str) -> Dict:
        """
        Handle scraping error

        Args:
            property_id: Property ID
            error: Error message

        Returns:
            Result dictionary
        """
        print(f"  [ERROR] Failed to scrape: {error}")

        await self.scrapes_service.record_error(property_id, error)
        await self.state_service.mark_failed(property_id, error)

        return {"errors": True}

    async def _queue_images(self, property_id: str, data: Dict):
        """
        Queue image download task

        Args:
            property_id: Property ID
            data: Property data containing images
        """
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
        """
        Return empty result stats

        Returns:
            Empty statistics dictionary
        """
        return {
            "inserted": 0,
            "skipped": 0,
            "errors": 0,
            "no_change": 0,
            "total_checked": 0
        }
