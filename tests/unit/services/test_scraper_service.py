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
        property_state = {
            'property_id': '123456789',
            'url': 'https://test.url',
            'scrape_hash': 'abc123'
        }

        mock_property_state_service.manager.get_properties_to_recheck = AsyncMock(
            return_value=[property_state]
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
        property_state = {
            'property_id': '123456789',
            'url': 'https://test.url',
            'scrape_hash': 'old_hash'
        }

        mock_property_state_service.manager.get_properties_to_recheck = AsyncMock(
            return_value=[property_state]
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
        property_state = {
            'property_id': '123456789',
            'url': 'https://test.url',
            'scrape_hash': 'old_hash'
        }

        mock_property_state_service.manager.get_properties_to_recheck = AsyncMock(
            return_value=[property_state]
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
        property_state = {
            'property_id': '123456789',
            'url': 'https://test.url',
            'scrape_hash': 'old_hash'
        }

        mock_property_state_service.manager.get_properties_to_recheck = AsyncMock(
            return_value=[property_state]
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
        property_state = {
            'property_id': '123456789',
            'url': 'https://test.url',
            'scrape_hash': 'old_hash'
        }

        mock_property_state_service.manager.get_properties_to_recheck = AsyncMock(
            return_value=[property_state]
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

        property_state = {
            'property_id': 'stuck_prop',
            'url': 'https://test.url',
            'scrape_hash': 'h',
        }
        mock_property_state_service.manager.get_properties_to_recheck = AsyncMock(
            return_value=[property_state]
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

        # property_scrapes row written so the timeout is visible in the audit
        # feed (this was the logging gap: previously only property_state was
        # updated and "failed scrapes in the last hour" queries returned 0).
        mock_property_scrapes_service.manager.record_scrape.assert_called()
        scrape_call_kwargs = mock_property_scrapes_service.manager.record_scrape.call_args.kwargs
        assert scrape_call_kwargs.get('property_id') == 'stuck_prop'
        assert scrape_call_kwargs.get('scrape_status') == 'failed'
        assert 'watchdog' in (scrape_call_kwargs.get('error_message') or '').lower()

        # Browser was restarted after the timeout because the page is poisoned
        on_browser_crash.assert_called_once()

    async def test_smart_scrape_target_crashed_records_to_property_scrapes(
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
        property_scrapes row AS WELL AS update property_state. Without the
        property_scrapes write the failure is invisible to "what failed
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
                'property_id': 'crashed_prop',
                'url': 'https://test.url',
                'scrape_hash': 'h',
            }]
        )
        mock_property_state_service.manager.claim_property = AsyncMock(return_value=True)

        result = await service.smart_scrape()

        assert result['total_checked'] == 1
        assert result['errors'] == 1

        # property_state updated
        mark_failed_args, _ = mock_property_state_service.manager.mark_failed.call_args
        assert mark_failed_args[0] == 'crashed_prop'
        assert 'target crashed' in mark_failed_args[1].lower()

        # AND property_scrapes audit row written - this is what was missing
        mock_property_scrapes_service.manager.record_scrape.assert_called()
        scrape_kwargs = mock_property_scrapes_service.manager.record_scrape.call_args.kwargs
        assert scrape_kwargs.get('property_id') == 'crashed_prop'
        assert scrape_kwargs.get('scrape_status') == 'failed'
        assert 'target crashed' in (scrape_kwargs.get('error_message') or '').lower()

        # Browser restarted - the tab is poisoned
        on_browser_crash.assert_called_once()
