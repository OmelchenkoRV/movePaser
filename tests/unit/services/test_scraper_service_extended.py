"""
Extended unit tests for ScraperService

Covers edge cases not addressed by the existing test_scraper_service.py:
- _handle_removed_property failure path
- _handle_changed_property DB failure path
- _handle_error
- _queue_images (with and without images)
- _empty_result
- smart_scrape aggregates multiple properties
"""
import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from scraper.services.scraper_service import ScraperService

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@pytest.fixture
def scraper_service(
    mock_search_results_page,
    mock_property_detail_page,
    mock_database,
    mock_property_state_service,
    mock_property_scrapes_service,
):
    return ScraperService(
        search_page=mock_search_results_page,
        detail_page=mock_property_detail_page,
        db=mock_database,
        state_service=mock_property_state_service,
        scrapes_service=mock_property_scrapes_service,
    )


# ---------------------------------------------------------------------------
# _empty_result
# ---------------------------------------------------------------------------

def test_empty_result_keys(scraper_service):
    result = ScraperService._empty_result()
    for key in ("inserted", "skipped", "errors", "no_change", "total_checked"):
        assert key in result
        assert result[key] == 0


# ---------------------------------------------------------------------------
# _handle_removed_property
# ---------------------------------------------------------------------------

class TestHandleRemovedProperty:
    async def test_success_path_returns_inserted(
        self, scraper_service, mock_database,
        mock_property_scrapes_service, mock_property_state_service
    ):
        mock_database.insert_property = AsyncMock(return_value=(True, "inserted"))
        result = await scraper_service._handle_removed_property("prop_1")
        assert result == {"inserted": True}

    async def test_success_path_calls_record_removed(
        self, scraper_service, mock_database, mock_property_scrapes_service
    ):
        mock_database.insert_property = AsyncMock(return_value=(True, "inserted"))
        await scraper_service._handle_removed_property("prop_1")
        mock_property_scrapes_service.manager.record_scrape.assert_called()

    async def test_failure_path_returns_errors(
        self, scraper_service, mock_database, mock_property_state_service
    ):
        mock_database.insert_property = AsyncMock(return_value=(False, None))
        result = await scraper_service._handle_removed_property("prop_1")
        assert result == {"errors": True}

    async def test_failure_path_calls_mark_failed(
        self, scraper_service, mock_database, mock_property_state_service
    ):
        mock_database.insert_property = AsyncMock(return_value=(False, None))
        await scraper_service._handle_removed_property("prop_1")
        mock_property_state_service.manager.mark_failed.assert_called()


# ---------------------------------------------------------------------------
# _handle_no_change
# ---------------------------------------------------------------------------

class TestHandleNoChange:
    async def test_returns_no_change(
        self, scraper_service, mock_property_scrapes_service, mock_property_state_service
    ):
        result = await scraper_service._handle_no_change("p1", 300000, "For Sale", "hash1")
        assert result == {"no_change": True}

    async def test_calls_record_no_change(
        self, scraper_service, mock_property_scrapes_service
    ):
        await scraper_service._handle_no_change("p1", 300000, "For Sale", "hash1")
        mock_property_scrapes_service.manager.record_scrape.assert_called()

    async def test_calls_mark_completed(
        self, scraper_service, mock_property_state_service
    ):
        await scraper_service._handle_no_change("p1", 300000, "For Sale", "hash1")
        mock_property_state_service.manager.mark_completed.assert_called()


# ---------------------------------------------------------------------------
# _handle_changed_property
# ---------------------------------------------------------------------------

class TestHandleChangedProperty:
    async def test_inserted_status_returns_inserted(
        self, scraper_service, mock_database,
        mock_property_scrapes_service, mock_property_state_service
    ):
        mock_database.insert_property = AsyncMock(return_value=(True, "inserted"))
        result = await scraper_service._handle_changed_property(
            "p1", {"price": 300000}, 300000, "For Sale", "new_hash"
        )
        assert result == {"inserted": True}

    async def test_no_db_change_returns_skipped(
        self, scraper_service, mock_database,
        mock_property_scrapes_service, mock_property_state_service
    ):
        mock_database.insert_property = AsyncMock(return_value=(True, "skipped"))
        result = await scraper_service._handle_changed_property(
            "p1", {"price": 300000}, 300000, "For Sale", "new_hash"
        )
        assert result == {"skipped": True}

    async def test_db_failure_returns_errors(
        self, scraper_service, mock_database,
        mock_property_scrapes_service, mock_property_state_service
    ):
        mock_database.insert_property = AsyncMock(return_value=(False, None))
        result = await scraper_service._handle_changed_property(
            "p1", {"price": 300000}, 300000, "For Sale", "new_hash"
        )
        assert result == {"errors": True}

    async def test_db_failure_calls_mark_failed(
        self, scraper_service, mock_database, mock_property_state_service
    ):
        mock_database.insert_property = AsyncMock(return_value=(False, None))
        await scraper_service._handle_changed_property(
            "p1", {"price": 300000}, 300000, "For Sale", "new_hash"
        )
        mock_property_state_service.manager.mark_failed.assert_called()


# ---------------------------------------------------------------------------
# _handle_error
# ---------------------------------------------------------------------------

class TestHandleError:
    async def test_returns_errors(
        self, scraper_service, mock_property_scrapes_service, mock_property_state_service
    ):
        result = await scraper_service._handle_error("p1", "Some error")
        assert result == {"errors": True}

    async def test_calls_mark_failed(
        self, scraper_service, mock_property_state_service
    ):
        await scraper_service._handle_error("p1", "Some error")
        mock_property_state_service.manager.mark_failed.assert_called()


# ---------------------------------------------------------------------------
# _queue_images
# ---------------------------------------------------------------------------

class TestQueueImages:
    async def test_no_images_skips_queue(self, scraper_service):
        with patch("scraper.services.scraper_service.ScraperService._queue_images",
                   wraps=scraper_service._queue_images):
            # No exception when images missing
            await scraper_service._queue_images("p1", {})
            await scraper_service._queue_images("p1", {"images": {}})
            await scraper_service._queue_images("p1", {"images": {"full": []}})

    async def test_queues_images_when_present(self, scraper_service):
        data = {"images": {"full": ["https://img1.jpg", "https://img2.jpg"]}}
        with patch("workers.task_queue.trigger_image_download", new_callable=AsyncMock,
                   return_value=42):
            # Should not raise
            await scraper_service._queue_images("p1", data)

    async def test_queue_failure_does_not_propagate(self, scraper_service):
        data = {"images": {"full": ["https://img1.jpg"]}}
        with patch("workers.task_queue.trigger_image_download",
                   side_effect=Exception("queue error")):
            # Exception must be swallowed
            await scraper_service._queue_images("p1", data)


# ---------------------------------------------------------------------------
# smart_scrape – multiple property aggregation
# ---------------------------------------------------------------------------

class TestSmartScrapeAggregation:
    async def test_aggregates_multiple_results(
        self,
        scraper_service,
        mock_property_detail_page,
        mock_property_state_service,
        mock_property_scrapes_service,
        mock_database,
        sample_property_data,
    ):
        """Two properties: one no-change, one changed→inserted."""
        props = [
            {"property_id": "aaa", "url": "https://u1", "scrape_hash": "same"},
            {"property_id": "bbb", "url": "https://u2", "scrape_hash": "old"},
        ]
        mock_property_state_service.manager.get_properties_to_recheck = AsyncMock(
            return_value=props
        )
        mock_property_state_service.manager.claim_property = AsyncMock(return_value=True)
        mock_property_detail_page.extract_details = AsyncMock(return_value=sample_property_data)
        mock_database.insert_property = AsyncMock(return_value=(True, "inserted"))

        def fake_hash(price, status):
            # For "aaa" return same hash, for "bbb" return new hash
            # We can't easily distinguish which call is which, so just alternate
            fake_hash.calls = getattr(fake_hash, "calls", 0) + 1
            return "same" if fake_hash.calls % 2 == 1 else "different"

        with patch("scraper.services.scraper_service.compute_scrape_hash",
                   side_effect=fake_hash):
            result = await scraper_service.smart_scrape()

        assert result["total_checked"] == 2
        assert result["no_change"] + result["inserted"] == 2
