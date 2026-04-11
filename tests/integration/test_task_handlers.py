"""
Integration tests for workers/task_handlers.py

These tests use a real PostgreSQL database connection but mock all external
I/O that crosses a network boundary (PostcodesIO API, SMTP, Playwright browser,
MinIO). This verifies that each handler correctly wires up to the real DB
schema — something unit tests with fully mocked connections cannot do.

Requirements:
    - Running PostgreSQL instance (same as used by the app)
    - DB_CONFIG pointing at a test/dev database

Markers: integration, requires_db
"""
import asyncio
import json
import pytest
import asyncpg
from unittest.mock import AsyncMock, MagicMock, patch

from db.config import DB_CONFIG
from workers.task_handlers import (
    scraper_handler,
    geocoding_handler,
    email_handler,
    image_handler,
)

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.requires_db]


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
async def db_conn():
    """Real asyncpg connection for setup/teardown and assertions."""
    conn = await asyncpg.connect(**DB_CONFIG)
    try:
        yield conn
    finally:
        await conn.close()


@pytest.fixture
async def task_queue_row(db_conn):
    """
    Insert a minimal task_queue row so handlers that call
    handle_task_completion() have a real row to update.
    Cleans up after the test.
    """
    task_id = await db_conn.fetchval("""
        INSERT INTO task_queue (task_type, task_payload, status, priority, scheduled_for)
        VALUES ('geocoding', '{}', 'claimed', 0, now())
        RETURNING id
    """)
    yield task_id
    await db_conn.execute("DELETE FROM task_queue WHERE id = $1", task_id)


# ---------------------------------------------------------------------------
# geocoding_handler — real DB, mocked PostcodesIO HTTP
# ---------------------------------------------------------------------------

class TestGeocodingHandlerIntegration:
    """
    geocoding_handler calls workers.geocoding.geocoding.reverse_geocode_missing_postcodes
    which opens a real DB connection. We mock the HTTP layer (PostcodesIO) so no
    external network calls are made, but DB connectivity is real.
    """

    async def test_returns_stats_dict_with_required_keys(self):
        mock_stats = MagicMock()
        mock_stats.to_dict.return_value = {
            "total_processed": 0,
            "successfully_geocoded": 0,
            "api_failures": 0,
            "database_errors": 0,
            "duplicates_merged": 0,
            "success_rate": 100.0,
        }

        with patch("workers.geocoding.services.GeocodingService.process_batch",
                   new_callable=AsyncMock, return_value=mock_stats):
            result = await geocoding_handler({"auto_trigger_email": False})

        assert result["status"] == "success"
        for key in ("total_processed", "successfully_geocoded", "api_failures",
                    "database_errors", "duplicates_merged", "success_rate"):
            assert key in result, f"Missing key: {key}"

    async def test_connects_to_real_database_without_error(self):
        """
        Verify the handler can open a real DB connection. If DB_CONFIG is
        wrong or the DB is down this test fails — which is intentional.
        """
        mock_stats = MagicMock()
        mock_stats.to_dict.return_value = {
            "total_processed": 0, "successfully_geocoded": 0,
            "api_failures": 0, "database_errors": 0,
            "duplicates_merged": 0, "success_rate": 100.0,
        }

        # Only mock the HTTP API calls — let the DB connection happen for real
        with patch("workers.geocoding.services.GeocodingService.process_batch",
                   new_callable=AsyncMock, return_value=mock_stats):
            # Should not raise a DB connection error
            result = await geocoding_handler({"auto_trigger_email": False})

        assert isinstance(result, dict)

    async def test_no_email_enqueued_when_flag_false(self, db_conn):
        """Verify no task_queue row is inserted for email when flag is False."""
        before = await db_conn.fetchval(
            "SELECT COUNT(*) FROM task_queue WHERE task_type = 'email'"
        )

        mock_stats = MagicMock()
        mock_stats.to_dict.return_value = {
            "total_processed": 0, "successfully_geocoded": 0,
            "api_failures": 0, "database_errors": 0,
            "duplicates_merged": 0, "success_rate": 100.0,
        }

        with patch("workers.geocoding.services.GeocodingService.process_batch",
                   new_callable=AsyncMock, return_value=mock_stats):
            await geocoding_handler({"auto_trigger_email": False})

        after = await db_conn.fetchval(
            "SELECT COUNT(*) FROM task_queue WHERE task_type = 'email'"
        )
        assert after == before

    async def test_email_task_enqueued_in_real_db_when_flag_true(self, db_conn):
        """Verify a real task_queue row is inserted for email when flag is True."""
        mock_stats = MagicMock()
        mock_stats.to_dict.return_value = {
            "total_processed": 0, "successfully_geocoded": 0,
            "api_failures": 0, "database_errors": 0,
            "duplicates_merged": 0, "success_rate": 100.0,
        }

        with patch("workers.geocoding.services.GeocodingService.process_batch",
                   new_callable=AsyncMock, return_value=mock_stats):
            result = await geocoding_handler({"auto_trigger_email": True})

        task_id = result.get("email_task_id")
        assert task_id is not None

        row = await db_conn.fetchrow(
            "SELECT task_type, status FROM task_queue WHERE id = $1", task_id
        )
        assert row is not None
        assert row["task_type"] == "email"
        assert row["status"] == "pending"

        # Cleanup
        await db_conn.execute("DELETE FROM task_queue WHERE id = $1", task_id)


# ---------------------------------------------------------------------------
# email_handler — real DB for recipient query, mocked SMTP
# ---------------------------------------------------------------------------

class TestEmailHandlerIntegration:
    """
    email_handler calls send_new_snapshots_notification which queries the DB
    for users and property snapshots. We mock SMTP so no real email is sent.
    """

    async def test_returns_success_when_no_recipients(self):
        """
        If there are no users with notifications enabled the handler should
        still return success (no error for empty recipient list).
        """
        with patch("workers.email.tasks.SMTPProvider") as mock_smtp_cls:
            mock_smtp_cls.return_value = MagicMock()
            result = await email_handler({"minutes": 1})

        assert result["status"] == "success"

    async def test_recipients_key_is_integer(self):
        with patch("workers.email.tasks.SMTPProvider"):
            result = await email_handler({"minutes": 1})

        assert isinstance(result["recipients"], int)

    async def test_minutes_param_respected(self):
        """Verify the minutes window is forwarded to the notification function."""
        with patch("workers.email.tasks.send_new_snapshots_notification",
                   return_value={"recipients": 0}) as mock_send:
            await email_handler({"minutes": 720})

        _, kwargs = mock_send.call_args
        assert kwargs.get("minutes") == 720


# ---------------------------------------------------------------------------
# scraper_handler — mocked browser, real DB for geocoding enqueue
# ---------------------------------------------------------------------------

class TestScraperHandlerIntegration:
    async def test_enqueues_geocoding_task_in_real_db(self, db_conn):
        """After scraping, a geocoding task should appear in task_queue."""
        with patch("scraper.run_v2_pom.main", new_callable=AsyncMock):
            result = await scraper_handler({"auto_trigger_geocoding": True})

        geocoding_task_id = result.get("geocoding_task_id")
        assert geocoding_task_id is not None

        row = await db_conn.fetchrow(
            "SELECT task_type, status FROM task_queue WHERE id = $1",
            geocoding_task_id
        )
        assert row is not None
        assert row["task_type"] == "geocoding"
        assert row["status"] == "pending"

        # Cleanup
        await db_conn.execute("DELETE FROM task_queue WHERE id = $1", geocoding_task_id)

    async def test_no_geocoding_task_inserted_when_flag_false(self, db_conn):
        before = await db_conn.fetchval(
            "SELECT COUNT(*) FROM task_queue WHERE task_type = 'geocoding'"
        )

        with patch("scraper.run_v2_pom.main", new_callable=AsyncMock):
            await scraper_handler({"auto_trigger_geocoding": False})

        after = await db_conn.fetchval(
            "SELECT COUNT(*) FROM task_queue WHERE task_type = 'geocoding'"
        )
        assert after == before

    async def test_scraper_exception_does_not_insert_geocoding_task(self, db_conn):
        before = await db_conn.fetchval(
            "SELECT COUNT(*) FROM task_queue WHERE task_type = 'geocoding'"
        )

        with patch("scraper.run_v2_pom.main", new_callable=AsyncMock,
                   side_effect=RuntimeError("browser crash")):
            with pytest.raises(RuntimeError):
                await scraper_handler({"auto_trigger_geocoding": True})

        after = await db_conn.fetchval(
            "SELECT COUNT(*) FROM task_queue WHERE task_type = 'geocoding'"
        )
        assert after == before


# ---------------------------------------------------------------------------
# image_handler — mocked MinIO, real DB not required but handler must not crash
# ---------------------------------------------------------------------------

class TestImageHandlerIntegration:
    async def test_runs_without_error_with_mocked_minio(self):
        with patch("workers.image_tasks.download_property_images",
                   return_value={"images_saved": 2}):
            result = await image_handler({
                "property_id": "integration_test_prop",
                "image_urls": ["http://example.com/img1.jpg"],
            })

        assert result["status"] == "success"
        assert result["images_saved"] == 2

    async def test_empty_url_list_does_not_raise(self):
        with patch("workers.image_tasks.download_property_images",
                   return_value={"images_saved": 0}):
            result = await image_handler({
                "property_id": "integration_test_prop",
                "image_urls": [],
            })

        assert result["status"] == "success"
