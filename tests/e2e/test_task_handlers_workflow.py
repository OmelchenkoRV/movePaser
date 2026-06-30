"""
E2E tests for workers/task_handlers.py

These tests exercise the full task lifecycle end-to-end:
  task_queue row inserted → handler executes → result written back to DB

External I/O that is always mocked (not the focus of E2E handler tests):
  - Playwright browser (scraper)
  - PostcodesIO HTTP API
  - SMTP server

External I/O that runs for real:
  - PostgreSQL (task_queue reads/writes, geocoding DB queries)

These tests simulate exactly what PostgresWorker does when it claims and
runs a task, so a regression here means something would break in production.

Markers: e2e, requires_db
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
# Stub workers.minio_config before TASK_HANDLERS (and image_tasks) is imported.
# workers/minio_config.py raises ValueError at module level if env vars are
# absent; workers/image_tasks.py imports it at the top, so the raise fires
# during collection before any patch() can run.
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

from workers.task_handlers import TASK_HANDLERS

pytestmark = [pytest.mark.e2e, pytest.mark.asyncio, pytest.mark.requires_db]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _real_stats(**overrides):
    """
    Return a SimpleNamespace that mimics GeocodingStats.
    Using SimpleNamespace instead of MagicMock so that format specifiers
    like :.1f work on numeric attributes (geocoding.py formats success_rate
    before calling to_dict()).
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


async def _enqueue(conn, task_type: str, payload: dict) -> int:
    """Insert a task directly and return its ID (bypass dedup for tests)."""
    return await conn.fetchval("""
        INSERT INTO task_queue (task_type, task_payload, status, priority, scheduled_for)
        VALUES ($1, $2, 'pending', 0, now())
        RETURNING id
    """, task_type, json.dumps(payload))


async def _claim(conn, task_id: int, worker_id: str = "e2e_test_worker") -> bool:
    """Claim a task the same way PostgresWorker does."""
    result = await conn.execute("""
        UPDATE task_queue
        SET status = 'claimed',
            claimed_by = $2,
            claimed_at = now()
        WHERE id = $1
          AND status = 'pending'
    """, task_id, worker_id)
    return result == "UPDATE 1"


async def _mark_complete(conn, task_id: int, result: dict):
    # task_queue has no 'result' column — only status is updated here.
    # The handler result dict is returned to the caller (worker) and used
    # for logging/chaining, but not persisted in the queue row itself.
    await conn.execute("""
        UPDATE task_queue
        SET status = 'completed'
        WHERE id = $1
    """, task_id)


async def _get_task(conn, task_id: int) -> dict | None:
    row = await conn.fetchrow(
        "SELECT * FROM task_queue WHERE id = $1", task_id
    )
    return dict(row) if row else None


# ---------------------------------------------------------------------------
# Schema availability skip
# ---------------------------------------------------------------------------

@pytest.fixture(scope="session")
async def _task_queue_available():
    """Return True if the task_queue table exists in the connected DB."""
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
    """Skip any test that uses db_conn when task_queue is absent."""
    if "db_conn" in request.fixturenames and not _task_queue_available:
        pytest.skip("task_queue table not present — run DB migrations first")


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
async def db_conn():
    conn = await asyncpg.connect(**DB_CONFIG)
    try:
        yield conn
    finally:
        await conn.close()


@pytest.fixture
async def cleanup_tasks(db_conn):
    """Track task IDs created during a test and delete them after."""
    created = []
    yield created
    if created:
        await db_conn.execute(
            "DELETE FROM task_queue WHERE id = ANY($1::int[])", created
        )


# ---------------------------------------------------------------------------
# Full lifecycle: geocoding task
# ---------------------------------------------------------------------------

class TestGeocodingTaskLifecycle:
    """
    Simulates the complete lifecycle of a geocoding task as the worker sees it:
      1. Task inserted into task_queue
      2. Worker claims it
      3. geocoding_handler executes
      4. Result written back
    """

    async def test_geocoding_task_completes_successfully(self, db_conn, cleanup_tasks):
        # 1. Enqueue
        task_id = await _enqueue(db_conn, "geocoding", {"auto_trigger_email": False})
        cleanup_tasks.append(task_id)

        # 2. Claim
        claimed = await _claim(db_conn, task_id)
        assert claimed, "Task should be claimable from pending state"

        # 3. Run handler (mock HTTP, let DB run real)
        # Use _real_stats() (SimpleNamespace with real floats) instead of
        # MagicMock so that geocoding.py's f"{stats.success_rate:.1f}" works.
        with patch("workers.geocoding.services.GeocodingService.process_batch",
                   new_callable=AsyncMock, return_value=_real_stats()):
            handler = TASK_HANDLERS["geocoding"]
            result = await handler({"auto_trigger_email": False}, task_id=task_id)

        # 4. Write result back (what the worker does after handler returns)
        await _mark_complete(db_conn, task_id, result)

        # Assert
        task = await _get_task(db_conn, task_id)
        assert task["status"] == "completed"
        assert result["status"] == "success"

    async def test_claimed_task_cannot_be_claimed_again(self, db_conn, cleanup_tasks):
        task_id = await _enqueue(db_conn, "geocoding", {})
        cleanup_tasks.append(task_id)

        first = await _claim(db_conn, task_id)
        second = await _claim(db_conn, task_id)

        assert first is True
        assert second is False

    async def test_geocoding_failure_leaves_task_for_retry(self, db_conn, cleanup_tasks):
        task_id = await _enqueue(db_conn, "geocoding", {"auto_trigger_email": False})
        cleanup_tasks.append(task_id)

        await _claim(db_conn, task_id)

        with patch("workers.geocoding.services.GeocodingService.process_batch",
                   new_callable=AsyncMock, side_effect=RuntimeError("api down")):
            handler = TASK_HANDLERS["geocoding"]
            with pytest.raises(RuntimeError, match="api down"):
                await handler({"auto_trigger_email": False}, task_id=task_id)

        # Task is still 'claimed' — the worker's retry logic handles re-queuing
        task = await _get_task(db_conn, task_id)
        assert task["status"] == "claimed"


# ---------------------------------------------------------------------------
# Full lifecycle: scraper task → geocoding task auto-chained
# ---------------------------------------------------------------------------

class TestScraperTaskLifecycle:
    async def test_scraper_task_auto_enqueues_geocoding(self, db_conn, cleanup_tasks):
        task_id = await _enqueue(db_conn, "scraper", {"auto_trigger_geocoding": True})
        cleanup_tasks.append(task_id)

        await _claim(db_conn, task_id)

        # `return_value={}` is load-bearing: scraper_handler unpacks the
        # result with `**(scrape_stats or {})`, which calls `.keys()` on
        # the value. A bare AsyncMock() returns a coroutine from .keys()
        # and the unpack raises TypeError. Same fix applied to the
        # sibling test below.
        with patch("scraper.run_v2_pom.main", new_callable=AsyncMock, return_value={}):
            handler = TASK_HANDLERS["scraper"]
            result = await handler({"auto_trigger_geocoding": True}, task_id=task_id)

        # A geocoding task should have been inserted into task_queue
        geocoding_id = result.get("geocoding_task_id")
        assert geocoding_id is not None
        cleanup_tasks.append(geocoding_id)

        geocoding_task = await _get_task(db_conn, geocoding_id)
        assert geocoding_task is not None
        assert geocoding_task["task_type"] == "geocoding"
        assert geocoding_task["status"] == "pending"

    async def test_scraper_handler_is_awaitable_from_running_loop(self, db_conn, cleanup_tasks):
        """
        Regression guard: handlers must be awaitable inside a running event loop.
        asyncio.run() inside a handler would raise RuntimeError here.
        """
        task_id = await _enqueue(db_conn, "scraper", {})
        cleanup_tasks.append(task_id)

        with patch("scraper.run_v2_pom.main", new_callable=AsyncMock, return_value={}), \
             patch("workers.task_queue.enqueue_task",
                   new_callable=AsyncMock, return_value=999):
            # This test itself runs inside an event loop (asyncio_mode=auto).
            # If the handler calls asyncio.run() it will raise — that is the
            # production bug we are guarding against.
            handler = TASK_HANDLERS["scraper"]
            result = await handler({"auto_trigger_geocoding": True})

        assert result["status"] == "success"


# ---------------------------------------------------------------------------
# Full lifecycle: email task
# ---------------------------------------------------------------------------

class TestEmailTaskLifecycle:
    async def test_email_task_completes_successfully(self, db_conn, cleanup_tasks):
        task_id = await _enqueue(db_conn, "email", {"minutes": 1440})
        cleanup_tasks.append(task_id)

        await _claim(db_conn, task_id)

        with patch("workers.email.tasks.SMTPProvider"), \
             patch("workers.email.send_new_snapshots_notification",
                   return_value={"recipients": 0}):
            handler = TASK_HANDLERS["email"]
            result = await handler({"minutes": 1440}, task_id=task_id)

        await _mark_complete(db_conn, task_id, result)

        task = await _get_task(db_conn, task_id)
        assert task["status"] == "completed"
        assert result["status"] == "success"


# ---------------------------------------------------------------------------
# Regression: asyncio.run() inside a running event loop
# ---------------------------------------------------------------------------

class TestNoEventLoopConflict:
    """
    Every handler is called from within pytest's event loop (asyncio_mode=auto).
    This is identical to being called from within the PostgresWorker event loop.
    If any handler uses asyncio.run() internally it will raise here.
    """

    async def test_geocoding_handler_does_not_conflict_with_running_loop(self):
        with patch("workers.geocoding.services.GeocodingService.process_batch",
                   new_callable=AsyncMock, return_value=_real_stats()):
            # Must not raise "asyncio.run() cannot be called from a running event loop"
            result = await TASK_HANDLERS["geocoding"]({"auto_trigger_email": False})

        assert result["status"] == "success"

    async def test_scraper_handler_does_not_conflict_with_running_loop(self):
        with patch("scraper.run_v2_pom.main", new_callable=AsyncMock, return_value={}), \
             patch("workers.task_queue.enqueue_task",
                   new_callable=AsyncMock, return_value=1):
            result = await TASK_HANDLERS["scraper"]({"auto_trigger_geocoding": True})

        assert result["status"] == "success"

    async def test_email_handler_does_not_conflict_with_running_loop(self):
        with patch("workers.email.tasks.send_new_snapshots_notification",
                   return_value={"recipients": 0}):
            result = await TASK_HANDLERS["email"]({"minutes": 1})

        assert result["status"] == "success"

    async def test_image_handler_does_not_conflict_with_running_loop(self):
        with patch("workers.image_tasks.download_property_images",
                   return_value={"images_saved": 0}):
            result = await TASK_HANDLERS["image"]({
                "property_id": "e2e_test", "image_urls": []
            })

        assert result["status"] == "success"
