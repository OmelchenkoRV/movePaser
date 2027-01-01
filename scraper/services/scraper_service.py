"""
Scraper Service - Business logic for scraping workflow
Orchestrates page objects and managers
"""
import asyncio
import logging
from typing import Callable, Dict, List, Optional, Tuple

from scraper.pages.search_results_page import SearchResultsPage
from scraper.pages.property_detail_page import PropertyDetailPage
from scraper.services.property_state_service import PropertyStateService
from scraper.services.property_scrapes_service import PropertyScrapesService
from scraper.utils_pom.hash_utils import compute_scrape_hash, compute_scrape_hash_from_card
from db.database import DatabaseConnector
from db.repositories.listings import CREATED


logger = logging.getLogger(__name__)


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
        max_pages: int = 50,
        search: Optional[str] = None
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
            search: The search's name, recorded with what it found

        Returns:
            List of (listing_id, url) tuples for all discovered properties
        """
        logger.info(
            "Phase 1: URL discovery starting (hash-based change detection)",
            extra={"base_url": base_url, "page_size": page_size, "max_pages": max_pages},
        )

        all_cards = []  # (listing_id, url, scrape_hash)
        seen_ids: set = set()

        for page_num in range(max_pages):
            logger.info(
                "Phase 1: scraping search results page",
                extra={
                    "page_number": page_num + 1,
                    "index": page_num * page_size,
                },
            )

            await self.search_page.load_search_page(base_url, page_num, page_size)

            if not await self.search_page.has_property_cards():
                # A page with no cards after the first is how a search's
                # results end, every day; only an empty first page means
                # the search is broken or Rightmove changed the page.
                logger.log(
                    logging.WARNING if page_num == 0 else logging.INFO,
                    "Phase 1: no property cards found on page",
                    extra={"page_number": page_num + 1},
                )

            # Get cards with price + status for hash computation
            cards = await self.search_page.get_property_cards()

            if not cards:
                logger.info(
                    "Phase 1: no properties on page; ending pagination",
                    extra={"page_number": page_num + 1},
                )
                break

            new_cards = []
            for listing_id, url, price, status in cards:
                if listing_id not in seen_ids:
                    seen_ids.add(listing_id)
                    scrape_hash = compute_scrape_hash_from_card(price, status)
                    new_cards.append((listing_id, url, scrape_hash))

            all_cards.extend(new_cards)
            logger.info(
                "Phase 1: page complete",
                extra={
                    "page_number": page_num + 1,
                    "new_properties": len(new_cards),
                    "running_total": len(all_cards),
                },
            )

            if not new_cards:
                logger.info(
                    "Phase 1: no new properties on page; pagination complete",
                    extra={"page_number": page_num + 1},
                )
                break

        # One structured summary covering the full Phase 1 outcome:
        # how many cards we saw vs. what the state-service insert
        # categorised them as. Replaces five separate prints whose
        # numbers a reader had to mentally reassemble.
        if search is not None and all_cards:
            await self.state_service.note_search(search, [card[0] for card in all_cards])
        stats = await self.state_service.insert_discovered_urls_with_hash(all_cards)
        logger.info(
            "Phase 1 complete",
            extra={
                "discovered": len(all_cards),
                "inserted_new": stats["inserted"],
                "reset_changed": stats["reset"],
                "skipped_unchanged": stats["skipped"],
            },
        )

        return [(pid, url) for pid, url, _ in all_cards]

    async def smart_scrape(
        self,
        max_properties: int = None,
        listing_ids: Optional[List[str]] = None,
    ) -> Dict:
        """
        Phase 2: Smart Scraping
        Only scrape changed properties using hash comparison

        Args:
            max_properties: Maximum properties to scrape
            listing_ids: For a targeted scrape (FR-2.9), exactly the listings
                to scrape, instead of the idle pool the daily run picks.

        Returns:
            Statistics dict with inserted, skipped, errors, no_change counts
        """
        logger.info(
            "Phase 2: smart scraping with change detection starting",
            extra={
                "max_properties": max_properties,
                "targeted": listing_ids is not None,
                "listing_id_count": len(listing_ids) if listing_ids is not None else None,
            },
        )

        # Crash recovery
        recovered = await self.state_service.recover_crashed_scrapes()
        if recovered > 0:
            logger.info(
                "Phase 2: recovered crashed scrapes",
                extra={"recovered_count": recovered},
            )

        # Get properties to check
        if listing_ids is not None:
            properties = await self.state_service.get_properties_by_ids(listing_ids)
            missing = [i for i in listing_ids if i not in {p['listing_id'] for p in properties}]
            if missing:
                logger.warning(
                    "Targeted scrape: listings not in listing_state, skipped",
                    extra={"listing_ids": ",".join(missing)},
                )
            if max_properties:
                properties = properties[:max_properties]
        else:
            properties = await self.state_service.get_properties_to_check(
                limit=max_properties or 1000
            )
        logger.info(
            "Phase 2: properties to recheck",
            extra={"property_count": len(properties)},
        )

        if not properties:
            logger.info("Phase 2: no properties need rechecking")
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
                    logger.info(
                        "Page recycled",
                        extra={"after_properties": i - 1},
                    )
                except Exception:
                    logger.warning(
                        "Page recycle failed",
                        extra={"after_properties": i - 1},
                        exc_info=True,
                    )

            listing_id = prop['listing_id']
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
                logger.warning(
                    "Watchdog: scrape exceeded timeout",
                    extra={
                        "listing_id": listing_id,
                        "timeout_seconds": self.PER_PROPERTY_TIMEOUT_SECONDS,
                    },
                )
                await self.state_service.mark_failed(listing_id, error_msg)
                # Also persist a listing_scrapes row. Without this the
                # watchdog path is invisible to the audit feed and "what
                # failed today" queries return empty even when the run had
                # timeouts (the symptom that surfaced this gap).
                await self.scrapes_service.record_error(listing_id, error_msg)
                if self.on_browser_crash:
                    try:
                        self.search_page, self.detail_page = await self.on_browser_crash()
                        logger.info(
                            "Browser restarted after watchdog timeout",
                            extra={"listing_id": listing_id},
                        )
                    except Exception:
                        logger.error(
                            "Browser restart failed after watchdog timeout; aborting batch",
                            extra={"listing_id": listing_id},
                            exc_info=True,
                        )
                        break
                result = {"errors": True}
            except Exception as e:
                if any(phrase in str(e) for phrase in CRASH_PHRASES) and self.on_browser_crash:
                    logger.warning(
                        "Browser crash detected on property; restarting browser",
                        extra={"listing_id": listing_id, "crash_message": str(e)},
                    )
                    try:
                        self.search_page, self.detail_page = await self.on_browser_crash()
                        logger.info(
                            "Browser restarted; continuing with next property",
                            extra={"listing_id": listing_id},
                        )
                    except Exception:
                        logger.error(
                            "Browser restart failed after crash; aborting batch",
                            extra={"listing_id": listing_id},
                            exc_info=True,
                        )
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
        listing_id = prop['listing_id']
        url = prop['url']

        logger.info(
            "Checking property",
            extra={
                "listing_id": listing_id,
                "index": index,
                "total": total,
            },
        )

        # Atomic claim
        if not await self.state_service.claim_property(listing_id):
            # Debug level: expected race condition outcome, not a
            # warning. Another worker is already scraping this one.
            logger.debug(
                "Skip: already being scraped",
                extra={"listing_id": listing_id},
            )
            return {"skipped": True}

        try:
            # Load property page
            await self.detail_page.load_property(url)

            # Check if removed
            if await self.detail_page.is_removed():
                return await self._handle_removed_property(listing_id)

            # Extract details
            data = await self.detail_page.extract_details()

            # Empty-extraction guard: when the page rendered something other
            # than a listing (consent interstitial, bot-block page), every
            # extractor misses but the description fallback can still latch
            # onto cookie-policy text under its own "Description" heading.
            # Persisting that produces a "Price not available - N/A bed
            # Unknown type" snapshot AND an email. Mark failed instead so
            # the property is retried next cycle.
            if self._extraction_is_empty(data):
                return await self._handle_error(
                    listing_id,
                    "Extraction returned no property data "
                    "(price/address/bedrooms/type all missing) - "
                    "page likely failed to render"
                )

            price = data.get('price', 0)
            status = data.get('status', 'Unknown')

            # Recompute the state hash so Phase 1 can compare cards next cycle.
            # Whether to write a snapshot is decided by has_changes() inside
            # insert_property, which compares against the latest snapshot - not
            # against stored_hash, which Phase 1 overwrites with the card state.
            new_hash = compute_scrape_hash(price, status)

            return await self._handle_changed_property(listing_id, data, price, status, new_hash)

        except Exception as e:
            error_msg = str(e)
            # Playwright page/browser crashes cannot be recovered on the same page
            # instance – mark this property as failed first so it is not retried
            # on the next run, then re-raise so the caller can restart the browser.
            # Also persist a listing_scrapes row so the crash appears in the audit
            # feed; without this, "what failed today" SQL returns nothing for
            # crashes (the same gap that previously hid watchdog timeouts).
            if any(phrase in error_msg for phrase in CRASH_PHRASES):
                await self.state_service.mark_failed(listing_id, error_msg)
                await self.scrapes_service.record_error(listing_id, error_msg)
                raise
            return await self._handle_error(listing_id, error_msg)

    async def _handle_removed_property(self, listing_id: str) -> Dict:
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
            listing_id: Property ID

        Returns:
            Result dictionary
        """
        logger.info(
            "Property removed; saving tracking record",
            extra={"listing_id": listing_id},
        )

        # Inherit from the most recent snapshot if one exists.
        latest = await self.db.get_latest_snapshot(listing_id)

        data: Dict = {
            'listing_id': listing_id,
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
                'full_address', 'is_auction',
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
            logger.info(
                "Removed-property record saved",
                extra={"listing_id": listing_id},
            )
            await self.scrapes_service.record_removed(listing_id)
            await self.state_service.mark_completed_removed(listing_id)
            return {"inserted": True}
        else:
            logger.error(
                "Failed to save removed property",
                extra={"listing_id": listing_id},
            )
            await self.state_service.mark_failed(listing_id, "Save failed")
            return {"errors": True}

    async def _handle_changed_property(
        self,
        listing_id: str,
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
            listing_id: Property ID
            data: Full property data
            price: Property price
            status: Property status
            new_hash: Content hash

        Returns:
            Result dictionary
        """
        # Debug: chatty per-property tracer, off at INFO. The
        # outcome ("New snapshot saved" / "no change" / error) gets
        # logged at info level below.
        logger.debug(
            "Saving property to database",
            extra={"listing_id": listing_id, "price": price, "status": status},
        )

        success, db_status = await self.db.insert_property(data)

        if not success:
            await self.scrapes_service.record_failure(
                listing_id,
                price,
                status,
                "Database save failed"
            )
            await self.state_service.mark_failed(listing_id, "Save failed")
            logger.error(
                "Database save failed",
                extra={"listing_id": listing_id, "price": price, "status": status},
            )
            return {"errors": True}

        await self.scrapes_service.record_success(listing_id, price, status)
        await self.state_service.mark_completed(listing_id, new_hash)
        await self._record_listing(listing_id, data.get("agent"))
        await self._queue_new_floorplans(listing_id, data)

        if db_status == 'inserted':
            await self._queue_images(listing_id, data)
            logger.info(
                "New snapshot saved",
                extra={"listing_id": listing_id, "price": price, "status": status},
            )
            return {"inserted": True}

        # Debug: hot path no-op, off at INFO so the per-property
        # "identical" line doesn't flood Loki on a stable day.
        logger.debug(
            "No change vs. latest snapshot",
            extra={"listing_id": listing_id},
        )
        await self._queue_images_if_gallery_grew(listing_id, data)
        return {"no_change": True}

    async def _queue_images_if_gallery_grew(self, listing_id: str, data: Dict) -> None:
        """FR-7.1: photos are fetched with each new snapshot, and the image
        URLs are not part of a snapshot, so photos an agent adds later would
        wait for the next change. Fetch them now when the gallery holds more
        photos than the last image task saw. Only listings whose photos
        were fetched before qualify: the first fetch comes with the first
        snapshot. A failure costs only the extra fetch, never the scrape."""
        urls = (data.get('images') or {}).get('full') or []
        if not urls:
            return
        try:
            stored = await self.db.stored_gallery_size(listing_id)
        except Exception:
            logger.warning(
                "Could not read the stored gallery size",
                extra={"listing_id": listing_id},
                exc_info=True,
            )
            return
        if not isinstance(stored, int) or isinstance(stored, bool) or len(urls) <= stored:
            return
        logger.info(
            "Gallery grew; fetching the photos again",
            extra={"listing_id": listing_id, "photos_seen": len(urls), "photos_before": stored},
        )
        await self._queue_images(listing_id, data)

    async def _queue_new_floorplans(self, listing_id: str, data: Dict) -> None:
        """FR-7.15: at every full scrape, queue a floorplan task for the
        page's floorplans that are not stored yet. They are not part of a
        snapshot, so this runs whether the snapshot changed or not. A
        failure costs only the fetch, never the scrape: the next scrape or
        light check tries again."""
        urls = data.get('floorplans') or []
        if not urls:
            return
        try:
            new = await self.db.new_floorplan_urls(listing_id, urls)
            if not new:
                return
            from workers.task_queue import trigger_floorplan_download
            task_id = await trigger_floorplan_download(listing_id, new)
            logger.info(
                "Queued floorplan task",
                extra={"listing_id": listing_id, "floorplans": len(new), "task_id": task_id},
            )
        except Exception:
            logger.warning(
                "Could not queue the floorplans",
                extra={"listing_id": listing_id},
                exc_info=True,
            )

    async def _record_listing(self, listing_id: str, agent: Optional[Dict]) -> None:
        """Give a live-scraped listing its listings row, dwelling and agent,
        and run the matcher when the row is new.

        Runs after every successful save, changed or not, so a listing
        created by revision 021 without an agent gets one from its next full
        scrape. A failure here is logged and does not fail the scrape: the
        snapshot is already saved, and the next scrape tries again.
        """
        try:
            outcome = await self.db.record_live_listing(listing_id, agent)
        except Exception:
            logger.warning(
                "Could not record the listing row or agent",
                extra={"listing_id": listing_id},
                exc_info=True,
            )
            return

        # FR-4.2: a listing that just got its row is compared with the
        # listings it might share a house with. A matcher failure costs
        # only the match, never the scrape.
        if outcome == CREATED:
            try:
                await self.db.match_new_listing(listing_id)
            except Exception:
                logger.warning(
                    "Could not run the matcher for a new listing",
                    extra={"listing_id": listing_id},
                    exc_info=True,
                )

    async def _handle_error(self, listing_id: str, error: str) -> Dict:
        """
        Handle scraping error

        Args:
            listing_id: Property ID
            error: Error message

        Returns:
            Result dictionary
        """
        # Warning level: non-crash extraction failure. The error text
        # is the field of interest for triage. Re-raised crash paths
        # bypass this method entirely (handled by _scrape_property).
        logger.warning(
            "Failed to scrape property",
            extra={"listing_id": listing_id, "error_message": error},
        )

        await self.scrapes_service.record_error(listing_id, error)
        await self.state_service.mark_failed(listing_id, error)

        return {"errors": True}

    async def _queue_images(self, listing_id: str, data: Dict):
        """
        Queue image download task

        Args:
            listing_id: Property ID
            data: Property data containing images
        """
        if data.get('images') and data['images'].get('full'):
            try:
                from workers.task_queue import trigger_image_download
                task_id = await trigger_image_download(
                    listing_id=listing_id,
                    image_urls=data['images']['full']
                )
                logger.info(
                    "Queued image download task",
                    extra={
                        "listing_id": listing_id,
                        "image_count": len(data['images']['full']),
                        "task_id": task_id,
                    },
                )
            except Exception:
                logger.warning(
                    "Failed to queue images",
                    extra={
                        "listing_id": listing_id,
                        "image_count": len(data['images']['full']),
                    },
                    exc_info=True,
                )

    @staticmethod
    def _extraction_is_empty(data: Dict) -> bool:
        """True when no core listing field was extracted - not a real listing page."""
        return all(
            data.get(key) is None
            for key in ("price", "full_address", "bedrooms", "property_type")
        )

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
