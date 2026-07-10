"""
Integration tests for workers/task_handlers.py

These tests use a real PostgreSQL database connection but mock all external
I/O that crosses a network boundary (PostcodesIO API, SMTP, Playwright browser,
MinIO). This verifies that each handler correctly wires up to the real DB
schema — something unit tests with fully mocked connections cannot do.

Requirements:
    - Running PostgreSQL instance (same as used by the app)
    - DB_CONFIG pointing at a test/dev database with the full schema

Markers: integration, requires_db

Bugs fixed from first iteration
--------------------------------
1. MagicMock.__format__ error in geocoding tests
   geocoding.py formats stats.success_rate with :.1f directly in the function
   body BEFORE calling stats.to_dict().  Patching process_batch to return a
   MagicMock() caused f"{stats.success_rate:.1f}" to blow up.
   Fix: use a SimpleNamespace / dataclass-like object with real numeric values
   instead of MagicMock so format specifiers work.

2. UndefinedTableError: task_queue in scraper/geocoding count tests
   The integration conftest connects to DB_CONFIG which on some environments
   points at a test DB without the full schema.  Tests that query task_queue
   directly must use the db_conn fixture (which uses DB_CONFIG) and the table
   must exist.  Added a schema-check skip so tests are skipped cleanly when
   the table is absent rather than failing with an obscure error.

3. TypeError: cannot unpack NoneType for email minutes test
   The patch target was workers.email.tasks.send_new_snapshots_notification
   but task_handler imports via  `from workers.email import ...`  which binds
   the name in workers.email, not workers.email.tasks.
   Fix: patch workers.email.send_new_snapshots_notification instead.

4. ValueError: MINIO credentials in image handler tests
   workers/minio_config.py raises at module level if env vars are absent.
   workers/image_tasks.py imports it at the top of the file, so the raise
   fires during collection before any patch runs.
   Fix: inject a sys.modules stub for workers.minio_config before import,
   same pattern as the unit worker conftest.
"""
import sys
import types
import json
import pytest
import asyncpg
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from db.config import DB_CONFIG

# ---------------------------------------------------------------------------
# Stub workers.minio_config before image_tasks is imported (Bug 4)
# Same pattern as tests/unit/workers/conftest.py — must happen at module
# load time, before any import of workers.image_tasks.
# ---------------------------------------------------------------------------
if "workers.minio_config" not in sys.modules:
    _minio_stub = types.ModuleType("workers.minio_config")
    _minio_stub.MINIO_BUCKET = "test-bucket"
    _minio_stub.MINIO_ENDPOINT = "localhost:9000"
    _minio_stub.MINIO_ACCESS_KEY = "test-key"
    _minio_stub.MINIO_SECRET_KEY = "test-secret"
    _minio_stub.MINIO_SECURE = False
    _minio_stub.get_minio_client = MagicMock(return_value=MagicMock())
    _minio_stub.ensure_bucket_exists = MagicMock()
    _minio_stub.get_object_url = MagicMock(return_value="http://localhost:9000/test-bucket/obj")
    sys.modules["workers.minio_config"] = _minio_stub

from workers.task_handlers import (
    scraper_handler,
    geocoding_handler,
    email_handler,
    image_handler,
)

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.requires_db]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _real_stats(**overrides):
    """
    Return a SimpleNamespace that mimics the GeocodingStats object.

    Using SimpleNamespace instead of MagicMock so that format specifiers
    like :.1f work on the numeric attributes (Bug 1).
    """
    attrs = dict(
        total_processed=0,
        successfully_geocoded=0,
        api_failures=0,
        database_errors=0,
        duplicates_merged=0,
        success_rate=100.0,
    )
    attrs.update(overrides)
    ns = SimpleNamespace(**attrs)
    ns.to_dict = lambda: {k: v for k, v in attrs.items()}
    return ns


# ---------------------------------------------------------------------------
# Schema availability skip (Bug 2)
# ---------------------------------------------------------------------------

@pytest.fixture(scope="session")
async def _task_queue_available():
    """Skip all tests in this session if task_queue table doesn't exist."""
    try:
        conn = await asyncpg.connect(**DB_CONFIG)
        exists = await conn.fetchval(
            "SELECT EXISTS (SELECT 1 FROM pg_tables WHERE schemaname='public' AND tablename='task_queue')"
        )
        await conn.close()
        return exists
    except Exception:
        return False


@pytest.fixture(autouse=True)
async def _require_task_queue(request, _task_queue_available):
    """Auto-skip any test in this module that touches task_queue when the table is absent."""
    # Only skip for tests that use db_conn fixture (i.e. they query the DB directly)
    if "db_conn" in request.fixturenames and not _task_queue_available:
        pytest.skip("task_queue table not present in test database — run DB migrations first")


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
    which opens a real DB connection. We mock GeocodingService.process_batch so no
    external HTTP calls are made, but the DB connection and aiohttp session setup
    inside reverse_geocode_missing_postcodes run for real.
    """

    async def test_returns_stats_dict_with_required_keys(self):
        with patch("workers.geocoding.services.GeocodingService.process_batch",
                   new_callable=AsyncMock, return_value=_real_stats()):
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
        with patch("workers.geocoding.services.GeocodingService.process_batch",
                   new_callable=AsyncMock, return_value=_real_stats()):
            result = await geocoding_handler({"auto_trigger_email": False})

        assert isinstance(result, dict)

    async def test_no_email_enqueued_when_flag_false(self, db_conn):
        """Verify no task_queue row is inserted for email when flag is False."""
        before = await db_conn.fetchval(
            "SELECT COUNT(*) FROM task_queue WHERE task_type = 'email'"
        )

        with patch("workers.geocoding.services.GeocodingService.process_batch",
                   new_callable=AsyncMock, return_value=_real_stats()):
            await geocoding_handler({"auto_trigger_email": False})

        after = await db_conn.fetchval(
            "SELECT COUNT(*) FROM task_queue WHERE task_type = 'email'"
        )
        assert after == before

    async def test_email_task_enqueued_in_real_db_when_flag_true(self, db_conn):
        """Verify a real task_queue row is inserted for email when flag is True."""
        # Remove any pre-existing in-flight email tasks so the
        # enqueue_task duplicate check does not skip insertion and return None.
        # In-flight = ('pending', 'claimed') per the dedup filter in
        # utils.task_deduplication.is_task_pending (Pattern F).
        await db_conn.execute(
            "DELETE FROM task_queue WHERE task_type = 'email' AND status IN ('pending', 'claimed')"
        )

        with patch("workers.geocoding.services.GeocodingService.process_batch",
                   new_callable=AsyncMock, return_value=_real_stats()):
            result = await geocoding_handler({"auto_trigger_email": True})

        task_id = result.get("email_task_id")
        assert task_id is not None, (
            "email_task_id is None — enqueue_task returned None, meaning a "
            "duplicate email task was still pending/claimed in task_queue"
        )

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

    EMAIL_SERVICE is pinned to 'smtp' because it is computed from env vars
    at import time — in CI there are no SMTP_* vars, so without the pin
    the run reports 'SMTP service not configured' and email_handler
    (correctly) raises instead of exercising the no-recipients path.
    """

    async def test_returns_success_when_no_recipients(self):
        """
        If there are no users with notifications enabled the handler should
        still return success (no error for empty recipient list).
        """
        with patch("workers.email.tasks.SMTPProvider"), \
                patch("workers.email.tasks.EMAIL_SERVICE", "smtp"):
            result = await email_handler({"minutes": 1})

        assert result["status"] == "success"

    async def test_recipients_key_is_integer(self):
        with patch("workers.email.tasks.SMTPProvider"), \
                patch("workers.email.tasks.EMAIL_SERVICE", "smtp"):
            result = await email_handler({"minutes": 1})

        assert isinstance(result["recipients"], int)

    async def test_unconfigured_smtp_fails_the_task(self):
        """
        With no SMTP credentials the task must raise (so the queue records
        the failure) rather than complete silently.
        """
        with patch("workers.email.tasks.EMAIL_SERVICE", "none"):
            with pytest.raises(RuntimeError, match="not configured"):
                await email_handler({"minutes": 1})

    async def test_minutes_param_respected(self):
        """
        Verify the minutes window is forwarded to the notification function.

        Patch target is workers.email.send_new_snapshots_notification — this
        is the name bound in the workers.email package namespace, which is
        what task_handlers imports from.  Patching workers.email.tasks.send_new_snapshots_notification
        would not intercept the call because the name has already been
        re-exported through __init__.py (Bug 3).
        """
        with patch("workers.email.send_new_snapshots_notification",
                   return_value={"recipients": 0}) as mock_send:
            await email_handler({"minutes": 720})

        assert mock_send.called, "send_new_snapshots_notification was not called"
        _, kwargs = mock_send.call_args
        assert kwargs.get("minutes") == 720


# ---------------------------------------------------------------------------
# scraper_handler — mocked browser, real DB for geocoding enqueue
# ---------------------------------------------------------------------------

class TestScraperHandlerIntegration:
    async def test_enqueues_geocoding_task_in_real_db(self, db_conn):
        """After scraping, a geocoding task should appear in task_queue."""
        # Pre-clean: enqueue_task() does duplicate detection on pending
        # tasks of the same type. A leftover 'geocoding' row from a
        # prior aborted test run (or another CI job) would cause this
        # call to return None and the test to fail with 'assert None is
        # not None'. Clear those before we start.
        await db_conn.execute(
            "DELETE FROM task_queue WHERE task_type = 'geocoding' "
            "AND status IN ('pending', 'claimed')"
        )

        # `scraper_main` must return a DICT (scrape stats) per the handler's
        # contract - the handler spreads it via `**(scrape_stats or {})`. A
        # bare AsyncMock() return value defeats `**` because AsyncMock.keys()
        # returns a coroutine, not an iterable.
        with patch("scraper.run_v2_pom.main", new_callable=AsyncMock, return_value={}):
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

        with patch("scraper.run_v2_pom.main", new_callable=AsyncMock, return_value={}):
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
