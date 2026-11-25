"""
Unit tests for ScraperService
"""
import asyncio
import pytest
from unittest.mock import AsyncMock, patch
from scraper.services.scraper_service import ScraperService

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@pytest.mark.asyncio
class TestScraperService:
    """Tests for ScraperService class"""

    @pytest.fixture
    def scraper_service(
        self,
        mock_search_results_page,
        mock_property_detail_page,
        mock_database,
        mock_property_state_service,
        mock_property_scrapes_service
    ):
        """Create ScraperService with mocked dependencies"""
        return ScraperService(
            search_page=mock_search_results_page,
            detail_page=mock_property_detail_page,
            db=mock_database,
            state_service=mock_property_state_service,
            scrapes_service=mock_property_scrapes_service
        )

    async def test_discover_urls_single_page(
        self,
        scraper_service,
        mock_search_results_page,
        mock_property_state_service,
        sample_property_urls
    ):
        """Test URL discovery with single page"""
        # Convert (id, url) fixtures to (id, url, price, status) card tuples
        sample_cards = [(pid, url, 300000, None) for pid, url in sample_property_urls]

        mock_search_results_page.get_property_cards = AsyncMock(
            side_effect=[sample_cards, []]
        )

        mock_property_state_service.manager.insert_discovered_urls_batch_with_hash = AsyncMock(
            return_value={'inserted': len(sample_cards), 'reset': 0, 'skipped': 0}
        )

        result = await scraper_service.discover_urls("https://test.url")

        assert len(result) == len(sample_property_urls)
        mock_search_results_page.load_search_page.assert_called()

    async def test_discover_urls_multiple_pages(
        self,
        scraper_service,
        mock_search_results_page,
        mock_property_state_service
    ):
        """Test URL discovery with multiple pages"""
        # Page 1: 3 properties
        page1_cards = [
            ('111', 'url1', 100000, None),
            ('222', 'url2', 200000, None),
            ('333', 'url3', 300000, 'SOLD STC'),
        ]

        # Page 2: 2 properties
        page2_cards = [
            ('444', 'url4', 400000, None),
            ('555', 'url5', 500000, 'UNDER OFFER'),
        ]

        # Page 3: empty (stop)
        mock_search_results_page.get_property_cards = AsyncMock(
            side_effect=[page1_cards, page2_cards, []]
        )

        mock_property_state_service.manager.insert_discovered_urls_batch_with_hash = AsyncMock(
            return_value={'inserted': 5, 'reset': 0, 'skipped': 0}
        )

        result = await scraper_service.discover_urls("https://test.url")

        assert len(result) == 5
        assert mock_search_results_page.load_search_page.call_count == 3

    async def test_discover_urls_no_results(
        self,
        scraper_service,
        mock_search_results_page,
        mock_property_state_service
    ):
        """Test URL discovery when no properties found"""
        mock_search_results_page.get_property_cards = AsyncMock(return_value=[])
        mock_property_state_service.manager.insert_discovered_urls_batch_with_hash = AsyncMock(
            return_value={'inserted': 0, 'reset': 0, 'skipped': 0}
        )

        result = await scraper_service.discover_urls("https://test.url")

        assert len(result) == 0

    @pytest.mark.parametrize("empty_page, level", [(1, "WARNING"), (2, "INFO")])
    async def test_an_empty_page_warns_only_when_it_is_the_first(
        self, scraper_service, mock_search_results_page, mock_property_state_service, caplog, empty_page, level
    ):
        """An empty page after the first is how the results end; only an
        empty first page means the search is broken."""
        import logging
        pages = [[("1", "https://www.rightmove.co.uk/properties/1", 300000, None)]] * (empty_page - 1) + [[]]
        mock_search_results_page.get_property_cards = AsyncMock(side_effect=pages)
        mock_search_results_page.has_property_cards = AsyncMock(side_effect=[True] * (empty_page - 1) + [False])
        mock_property_state_service.manager.insert_discovered_urls_batch_with_hash = AsyncMock(
            return_value={'inserted': 0, 'reset': 0, 'skipped': 0}
        )

        with caplog.at_level(logging.INFO):
            await scraper_service.discover_urls("https://test.url")

        records = [r for r in caplog.records if r.getMessage() == "Phase 1: no property cards found on page"]
        assert [(r.levelname, r.page_number) for r in records] == [(level, empty_page)]

    async def test_discover_urls_stops_at_max_pages(
        self,
        scraper_service,
        mock_search_results_page,
        mock_property_state_service
    ):
        """Test URL discovery respects max_pages limit"""
        # Return a unique property card each call so deduplication never stops the loop early
        call_count = 0

        async def unique_cards():
            nonlocal call_count
            call_count += 1
            return [(str(call_count * 100), f'url{call_count}', call_count * 10000, None)]

        mock_search_results_page.get_property_cards = AsyncMock(side_effect=unique_cards)

        mock_property_state_service.manager.insert_discovered_urls_batch_with_hash = AsyncMock(
            return_value={'inserted': 1, 'reset': 0, 'skipped': 0}
        )

        result = await scraper_service.discover_urls(
            "https://test.url",
            max_pages=5
        )

        # Should stop at 5 pages
        assert mock_search_results_page.load_search_page.call_count == 5

    async def test_smart_scrape_no_properties(
        self,
        scraper_service,
        mock_property_state_service
    ):
        """Test smart scrape when no properties need checking"""
        mock_property_state_service.manager.get_properties_to_recheck = AsyncMock(
            return_value=[]
        )

        result = await scraper_service.smart_scrape()

        assert result['total_checked'] == 0
        assert result['inserted'] == 0
        assert result['no_change'] == 0

    async def test_smart_scrape_with_crash_recovery(
        self,
        scraper_service,
        mock_property_state_service
    ):
        """Test smart scrape runs crash recovery"""
        mock_property_state_service.manager.recover_crashed_scrapes = AsyncMock(
            return_value=3
        )
        mock_property_state_service.manager.get_properties_to_recheck = AsyncMock(
            return_value=[]
        )

        await scraper_service.smart_scrape()

        mock_property_state_service.manager.recover_crashed_scrapes.assert_called_once()

    async def test_smart_scrape_property_no_change(
        self,
        scraper_service,
        mock_property_detail_page,
        mock_property_state_service,
        mock_property_scrapes_service,
        mock_database,
        sample_property_data
    ):
        """Property re-scraped but has_changes() finds nothing new -> no snapshot"""
        listing_state = {
            'listing_id': '123456789',
            'url': 'https://test.url',
            'scrape_hash': 'abc123'
        }

        mock_property_state_service.manager.get_properties_to_recheck = AsyncMock(
            return_value=[listing_state]
        )
        mock_property_state_service.manager.claim_property = AsyncMock(return_value=True)

        # Extract details
        mock_property_detail_page.extract_details = AsyncMock(
            return_value=sample_property_data
        )

        # insert_property runs has_changes() internally; 'skipped' = no new snapshot
        mock_database.insert_property = AsyncMock(return_value=(True, 'skipped'))

        result = await scraper_service.smart_scrape()

        assert result['total_checked'] == 1
        assert result['no_change'] == 1
        assert result['inserted'] == 0

    async def test_smart_scrape_property_changed(
        self,
        scraper_service,
        mock_property_detail_page,
        mock_property_state_service,
        mock_property_scrapes_service,
        mock_database,
        sample_property_data
    ):
        """Test scraping property with changes"""
        listing_state = {
            'listing_id': '123456789',
            'url': 'https://test.url',
            'scrape_hash': 'old_hash'
        }

        mock_property_state_service.manager.get_properties_to_recheck = AsyncMock(
            return_value=[listing_state]
        )
        mock_property_state_service.manager.claim_property = AsyncMock(return_value=True)

        mock_property_detail_page.extract_details = AsyncMock(
            return_value=sample_property_data
        )

        # Different hash (property changed)
        with patch('scraper.services.scraper_service.compute_scrape_hash', return_value='new_hash'):
            result = await scraper_service.smart_scrape()

        assert result['total_checked'] == 1
        assert result['inserted'] == 1
        assert result['no_change'] == 0

        # Database insert should be called
        mock_database.insert_property.assert_called_once()

    async def test_smart_scrape_property_removed(
        self,
        scraper_service,
        mock_property_detail_page,
        mock_property_state_service,
        mock_property_scrapes_service,
        mock_database
    ):
        """Test scraping removed property"""
        listing_state = {
            'listing_id': '123456789',
            'url': 'https://test.url',
            'scrape_hash': 'old_hash'
        }

        mock_property_state_service.manager.get_properties_to_recheck = AsyncMock(
            return_value=[listing_state]
        )
        mock_property_state_service.manager.claim_property = AsyncMock(return_value=True)

        # Property is removed
        mock_property_detail_page.is_removed = AsyncMock(return_value=True)

        result = await scraper_service.smart_scrape()

        assert result['total_checked'] == 1
        assert result['inserted'] == 1

        # Should record as removed
        mock_property_scrapes_service.manager.record_scrape.assert_called()

    async def test_smart_scrape_property_already_claimed(
        self,
        scraper_service,
        mock_property_state_service
    ):
        """Test scraping when property already claimed by another worker"""
        listing_state = {
            'listing_id': '123456789',
            'url': 'https://test.url',
            'scrape_hash': 'old_hash'
        }

        mock_property_state_service.manager.get_properties_to_recheck = AsyncMock(
            return_value=[listing_state]
        )

        # Claim fails (already claimed)
        mock_property_state_service.manager.claim_property = AsyncMock(return_value=False)

        result = await scraper_service.smart_scrape()

        assert result['total_checked'] == 1
        assert result['skipped'] == 1

    async def test_smart_scrape_property_error(
        self,
        scraper_service,
        mock_property_detail_page,
        mock_property_state_service,
        mock_property_scrapes_service
    ):
        """Test scraping handles errors gracefully"""
        listing_state = {
            'listing_id': '123456789',
            'url': 'https://test.url',
            'scrape_hash': 'old_hash'
        }

        mock_property_state_service.manager.get_properties_to_recheck = AsyncMock(
            return_value=[listing_state]
        )
        mock_property_state_service.manager.claim_property = AsyncMock(return_value=True)

        # Extraction fails
        mock_property_detail_page.load_property = AsyncMock(
            side_effect=Exception("Network error")
        )

        result = await scraper_service.smart_scrape()

        assert result['total_checked'] == 1
        assert result['errors'] == 1

        # Should record error
        mock_property_scrapes_service.manager.record_scrape.assert_called()

    async def test_smart_scrape_empty_extraction_marks_failed(
        self,
        scraper_service,
        mock_property_detail_page,
        mock_property_state_service,
        mock_database
    ):
        """
        Page rendered non-listing content (consent interstitial): all core
        extractors miss, but description can latch onto cookie-policy text.
        Must be treated as an error, never persisted as a snapshot.
        (Regression: property 172330115 emailed a 'Price not available -
        N/A bed Unknown type' card with a Google Analytics description.)
        """
        listing_state = {
            'listing_id': '172330115',
            'url': 'https://test.url/properties/172330115/',
            'scrape_hash': 'old_hash'
        }

        mock_property_state_service.manager.get_properties_to_recheck = AsyncMock(
            return_value=[listing_state]
        )
        mock_property_state_service.manager.claim_property = AsyncMock(return_value=True)
        mock_property_detail_page.is_removed = AsyncMock(return_value=False)
        mock_property_detail_page.extract_details = AsyncMock(return_value={
            'listing_id': '172330115',
            'price': None,
            'full_address': None,
            'bedrooms': None,
            'property_type': None,
            'description': 'Google Analytics helps measure the website traffic...',
            'status': None,
        })

        result = await scraper_service.smart_scrape()

        assert result['total_checked'] == 1
        assert result['errors'] == 1
        assert result['inserted'] == 0
        mock_database.insert_property.assert_not_called()

    async def test_smart_scrape_watchdog_cancels_hung_scrape(
        self,
        mock_search_results_page,
        mock_property_detail_page,
        mock_database,
        mock_property_state_service,
        mock_property_scrapes_service,
    ):
        """
        Watchdog: when a property scrape stalls past the timeout
        (e.g. Playwright frame detached, then waited forever on a selector),
        the coroutine is cancelled, the property is marked failed with a
        watchdog message, the browser is restarted, and the loop continues
        with the property counted as an error.
        """
        on_browser_crash = AsyncMock(
            return_value=(mock_search_results_page, mock_property_detail_page)
        )
        service = ScraperService(
            search_page=mock_search_results_page,
            detail_page=mock_property_detail_page,
            db=mock_database,
            state_service=mock_property_state_service,
            scrapes_service=mock_property_scrapes_service,
            on_browser_crash=on_browser_crash,
        )
        service.PER_PROPERTY_TIMEOUT_SECONDS = 0.05  # tight bound for tests

        # Hang inside _scrape_property by stalling load_property forever.
        async def hang_forever(*args, **kwargs):
            await asyncio.Event().wait()

        mock_property_detail_page.load_property = AsyncMock(side_effect=hang_forever)

        listing_state = {
            'listing_id': 'stuck_prop',
            'url': 'https://test.url',
            'scrape_hash': 'h',
        }
        mock_property_state_service.manager.get_properties_to_recheck = AsyncMock(
            return_value=[listing_state]
        )
        mock_property_state_service.manager.claim_property = AsyncMock(return_value=True)

        result = await service.smart_scrape()

        assert result['total_checked'] == 1
        assert result['errors'] == 1

        # mark_failed called for the stuck property with a watchdog-flavoured error
        mock_property_state_service.manager.mark_failed.assert_called()
        args, kwargs = mock_property_state_service.manager.mark_failed.call_args
        assert args[0] == 'stuck_prop'
        assert 'watchdog' in args[1].lower()

        # listing_scrapes row written so the timeout is visible in the audit
        # feed (this was the logging gap: previously only listing_state was
        # updated and "failed scrapes in the last hour" queries returned 0).
        mock_property_scrapes_service.manager.record_scrape.assert_called()
        scrape_call_kwargs = mock_property_scrapes_service.manager.record_scrape.call_args.kwargs
        assert scrape_call_kwargs.get('listing_id') == 'stuck_prop'
        assert scrape_call_kwargs.get('scrape_status') == 'failed'
        assert 'watchdog' in (scrape_call_kwargs.get('error_message') or '').lower()

        # Browser was restarted after the timeout because the page is poisoned
        on_browser_crash.assert_called_once()

    async def test_smart_scrape_target_crashed_records_to_listing_scrapes(
        self,
        mock_search_results_page,
        mock_property_detail_page,
        mock_database,
        mock_property_state_service,
        mock_property_scrapes_service,
    ):
        """
        Crash-path audit gap: when extract_details raises "Target crashed"
        (Playwright tab died mid-extraction), the service must write a
        listing_scrapes row AS WELL AS update listing_state. Without the
        listing_scrapes write the failure is invisible to "what failed
        today" queries (the symptom that produced 0 rows even when crashes
        had happened).
        """
        on_browser_crash = AsyncMock(
            return_value=(mock_search_results_page, mock_property_detail_page)
        )
        service = ScraperService(
            search_page=mock_search_results_page,
            detail_page=mock_property_detail_page,
            db=mock_database,
            state_service=mock_property_state_service,
            scrapes_service=mock_property_scrapes_service,
            on_browser_crash=on_browser_crash,
        )

        async def raise_target_crashed(*args, **kwargs):
            raise Exception("Target crashed")

        mock_property_detail_page.load_property = AsyncMock()
        mock_property_detail_page.is_removed = AsyncMock(return_value=False)
        mock_property_detail_page.extract_details = AsyncMock(side_effect=raise_target_crashed)

        mock_property_state_service.manager.get_properties_to_recheck = AsyncMock(
            return_value=[{
                'listing_id': 'crashed_prop',
                'url': 'https://test.url',
                'scrape_hash': 'h',
            }]
        )
        mock_property_state_service.manager.claim_property = AsyncMock(return_value=True)

        result = await service.smart_scrape()

        assert result['total_checked'] == 1
        assert result['errors'] == 1

        # listing_state updated
        mark_failed_args, _ = mock_property_state_service.manager.mark_failed.call_args
        assert mark_failed_args[0] == 'crashed_prop'
        assert 'target crashed' in mark_failed_args[1].lower()

        # AND listing_scrapes audit row written - this is what was missing
        mock_property_scrapes_service.manager.record_scrape.assert_called()
        scrape_kwargs = mock_property_scrapes_service.manager.record_scrape.call_args.kwargs
        assert scrape_kwargs.get('listing_id') == 'crashed_prop'
        assert scrape_kwargs.get('scrape_status') == 'failed'
        assert 'target crashed' in (scrape_kwargs.get('error_message') or '').lower()

        # Browser restarted - the tab is poisoned
        on_browser_crash.assert_called_once()


@pytest.mark.asyncio
class TestHandleRemovedPropertyInheritance:
    """Regression guard for the 'Location not available' bug shipped in
    the first removed-inheritance pass.

    Symptom: removed-property emails carried inherited price / bedrooms /
    description but the address column rendered 'Location not available'.

    Root cause: _handle_removed_property passed `full_address` (display
    string) but not the `address_id` itself. db.insert_property then
    routed through get_or_create_address(building=None, place_id=None,
    display_address=...) which has an early-out returning None when both
    building and place_id are absent - so the new removed snapshot's
    address_id stayed NULL, the email's LEFT JOIN addresses returned
    NULL, and the template fell through to 'Location not available'.

    Fix: inherit address_id directly. The repository now also short-
    circuits the resolver when address_id is pre-populated.
    """

    async def test_removed_property_inherits_address_id(
        self,
        mock_search_results_page,
        mock_property_detail_page,
        mock_database,
        mock_property_state_service,
        mock_property_scrapes_service,
    ):
        # Previous snapshot exists with a real address_id and the other
        # inherited fields. _handle_removed_property must include all of
        # them in the data dict passed to db.insert_property - and
        # crucially must include address_id.
        mock_database.get_latest_snapshot = AsyncMock(return_value={
            'listing_id': '171522491',
            'price': 305000,
            'bedrooms': '4',
            'property_type': 'Terraced house',
            'description': 'Offered to the market with no onward chain...',
            'address_id': 1521,                # the canonical address row
            'full_address': 'Catherine Street, Battle, Reading, Berkshire, RG30 1DE',
            'latitude': 51.456,
            'longitude': -0.978,
            'added_on': '28/01/2026',
            'reduced_on': None,
            'bathrooms': '1',
            'size': None,
            'council_tax_band': 'C',
            'offer_type': 'Guide Price',
            'tenure': 'Freehold',
            'status': 'Available',
            'status_id': None,
            'is_auction': False,
        })
        mock_database.insert_property = AsyncMock(return_value=(True, 'inserted'))

        service = ScraperService(
            search_page=mock_search_results_page,
            detail_page=mock_property_detail_page,
            db=mock_database,
            state_service=mock_property_state_service,
            scrapes_service=mock_property_scrapes_service,
        )

        await service._handle_removed_property('171522491')

        # The data dict passed to insert_property must carry address_id.
        # That's the fix - without it, the resolver returns None and the
        # snapshot ends up with NULL address_id.
        insert_call = mock_database.insert_property.await_args
        assert insert_call is not None, "_handle_removed_property must call insert_property"
        data = insert_call.args[0]
        assert data.get('address_id') == 1521, (
            "address_id must be inherited so the removed snapshot points at "
            "the same address row as the previous good snapshot"
        )
        # Sanity check the other display fields are still inherited too.
        assert data.get('price') == 305000
        assert data.get('bedrooms') == '4'
        assert data.get('description', '').startswith('Offered to the market')
        # FR-3.8: the auction flag is kept, False included, so the removal
        # is not taken for a turn.
        assert data.get('is_auction') is False
        # Status is explicitly forced to 'OFF THE MARKET' regardless of
        # what the previous snapshot had.
        assert data.get('status') == 'OFF THE MARKET'
        assert data.get('removed') is True

    async def test_removed_property_with_no_history_falls_back_to_placeholder(
        self,
        mock_search_results_page,
        mock_property_detail_page,
        mock_database,
        mock_property_state_service,
        mock_property_scrapes_service,
    ):
        """First-ever observation of an already-withdrawn listing has no
        previous snapshot to inherit from. The placeholder description
        and a NULL address are acceptable - the email card will look
        sparse, but it's the rare case (a property we never saw alive)."""
        mock_database.get_latest_snapshot = AsyncMock(return_value=None)
        mock_database.insert_property = AsyncMock(return_value=(True, 'inserted'))

        service = ScraperService(
            search_page=mock_search_results_page,
            detail_page=mock_property_detail_page,
            db=mock_database,
            state_service=mock_property_state_service,
            scrapes_service=mock_property_scrapes_service,
        )

        await service._handle_removed_property('never_seen')

        data = mock_database.insert_property.await_args.args[0]
        assert data.get('status') == 'OFF THE MARKET'
        # No address_id to inherit
        assert 'address_id' not in data
        # Falls back to the placeholder so the card has *something*
        assert data.get('description') == 'Property off the market'


class TestRecordListingRunsTheMatcher:
    """FR-4.2: the matcher runs for a listing that just got its row, and a
    matcher failure never fails the scrape."""

    @pytest.fixture
    def service(self):
        from unittest.mock import MagicMock
        db = MagicMock()
        db.record_live_listing = AsyncMock(return_value="created")
        db.match_new_listing = AsyncMock(return_value=[])
        return ScraperService(search_page=MagicMock(), detail_page=MagicMock(), db=db,
                              state_service=MagicMock(), scrapes_service=MagicMock())

    async def test_new_listing_is_matched(self, service):
        await service._record_listing("100", {"branch_id": "1"})
        service.db.match_new_listing.assert_awaited_once_with("100")

    @pytest.mark.parametrize("outcome", ["agent_set", "unchanged", "no_agent"])
    async def test_existing_listing_is_not_matched_again(self, service, outcome):
        service.db.record_live_listing.return_value = outcome
        await service._record_listing("100", {"branch_id": "1"})
        service.db.match_new_listing.assert_not_awaited()

    async def test_matcher_failure_is_logged_not_raised(self, service, caplog):
        import logging
        service.db.match_new_listing.side_effect = RuntimeError("db down")
        with caplog.at_level(logging.WARNING):
            await service._record_listing("100", {"branch_id": "1"})
        assert any("Could not run the matcher" in r.getMessage() for r in caplog.records)

    async def test_row_failure_skips_the_matcher(self, service):
        service.db.record_live_listing.side_effect = RuntimeError("db down")
        await service._record_listing("100", None)
        service.db.match_new_listing.assert_not_awaited()


class TestImagesFetchedAgainWhenTheGalleryGrew:
    """FR-7.1: an unchanged listing whose gallery holds more photos than
    the last image task saw has its photos fetched again."""

    @pytest.fixture
    def service(self):
        from unittest.mock import MagicMock
        db = MagicMock()
        db.stored_gallery_size = AsyncMock(return_value=10)
        service = ScraperService(search_page=MagicMock(), detail_page=MagicMock(), db=db,
                                 state_service=MagicMock(), scrapes_service=MagicMock())
        service._queue_images = AsyncMock()
        return service

    @staticmethod
    def _data(count):
        return {"images": {"full": [f"https://media/{i}.jpeg" for i in range(count)]}}

    async def test_a_larger_gallery_is_fetched(self, service):
        data = self._data(18)
        await service._queue_images_if_gallery_grew("100", data)
        service._queue_images.assert_awaited_once_with("100", data)

    @pytest.mark.parametrize("count", [0, 3, 10])
    async def test_the_same_or_a_smaller_gallery_is_not(self, service, count):
        await service._queue_images_if_gallery_grew("100", self._data(count))
        service._queue_images.assert_not_awaited()

    async def test_a_listing_never_fetched_waits_for_its_first_snapshot(self, service):
        service.db.stored_gallery_size.return_value = None
        await service._queue_images_if_gallery_grew("100", self._data(5))
        service._queue_images.assert_not_awaited()

    async def test_a_failed_lookup_is_logged_not_raised(self, service, caplog):
        import logging
        service.db.stored_gallery_size.side_effect = RuntimeError("db down")
        with caplog.at_level(logging.WARNING):
            await service._queue_images_if_gallery_grew("100", self._data(18))
        service._queue_images.assert_not_awaited()
        assert any("stored gallery size" in r.getMessage() for r in caplog.records)


class TestNewFloorplansQueued:
    """FR-7.15: at every full scrape, the page's floorplans not stored yet
    get a floorplan task; a failure never fails the scrape."""

    PLANS = ["https://media/plan-a.png", "https://media/plan-b.jpeg"]

    @pytest.fixture
    def service(self, monkeypatch):
        from unittest.mock import MagicMock
        import workers.task_queue as task_queue
        db = MagicMock()
        db.new_floorplan_urls = AsyncMock(side_effect=lambda listing_id, urls: urls[1:])
        trigger = AsyncMock(return_value=7)
        monkeypatch.setattr(task_queue, "trigger_floorplan_download", trigger)
        service = ScraperService(search_page=MagicMock(), detail_page=MagicMock(), db=db,
                                 state_service=MagicMock(), scrapes_service=MagicMock())
        service.trigger = trigger
        return service

    async def test_only_new_floorplans_are_queued(self, service):
        await service._queue_new_floorplans("100", {"floorplans": self.PLANS})
        service.db.new_floorplan_urls.assert_awaited_once_with("100", self.PLANS)
        service.trigger.assert_awaited_once_with("100", self.PLANS[1:])

    @pytest.mark.parametrize("plans", [None, []])
    async def test_a_page_without_floorplans_queues_nothing(self, service, plans):
        await service._queue_new_floorplans("100", {"floorplans": plans})
        service.db.new_floorplan_urls.assert_not_awaited()
        service.trigger.assert_not_awaited()

    async def test_all_stored_queues_nothing(self, service):
        service.db.new_floorplan_urls.side_effect = None
        service.db.new_floorplan_urls.return_value = []
        await service._queue_new_floorplans("100", {"floorplans": self.PLANS})
        service.trigger.assert_not_awaited()

    async def test_a_failure_is_logged_not_raised(self, service, caplog):
        import logging
        service.db.new_floorplan_urls.side_effect = RuntimeError("db down")
        with caplog.at_level(logging.WARNING):
            await service._queue_new_floorplans("100", {"floorplans": self.PLANS})
        assert any("Could not queue the floorplans" in r.getMessage() for r in caplog.records)
