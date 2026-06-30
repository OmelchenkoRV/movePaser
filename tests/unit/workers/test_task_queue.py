"""
Unit tests for workers/task_queue.py

All asyncpg.connect() calls are patched – no real DB required.
"""
import json
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from workers.task_queue import (
    enqueue_task,
    get_task_status,
    cancel_task,
    get_pending_tasks,
    get_queue_stats,
    get_stats_by_type,
    cleanup_old_tasks,
    cleanup_expired_tasks,
    trigger_scraper,
    trigger_geocoding,
    trigger_email,
    trigger_image_download,
)

pytestmark = pytest.mark.unit


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_conn(fetchval=None, fetchrow=None, fetch=None, execute=None):
    """Return a mock asyncpg connection with common methods stubbed."""
    conn = AsyncMock()
    conn.fetchval = AsyncMock(return_value=fetchval)
    conn.fetchrow = AsyncMock(return_value=fetchrow)
    conn.fetch = AsyncMock(return_value=fetch or [])
    conn.execute = AsyncMock(return_value=execute or "UPDATE 0")
    conn.close = AsyncMock()
    return conn


def _patch_connect(conn):
    return patch("asyncpg.connect", new_callable=AsyncMock, return_value=conn)


# ---------------------------------------------------------------------------
# enqueue_task
# ---------------------------------------------------------------------------

class TestEnqueueTask:
    async def test_returns_task_id_on_success(self):
        # check_duplicate=False to skip the duplicate-check fetchval call
        conn = _make_conn(fetchval=42)
        with _patch_connect(conn):
            task_id = await enqueue_task("scraper", {}, check_duplicate=False)
        assert task_id == 42

    async def test_returns_none_when_duplicate_detected(self):
        # First fetchval (duplicate check) returns True
        conn = _make_conn()
        conn.fetchval = AsyncMock(return_value=True)
        with _patch_connect(conn):
            task_id = await enqueue_task("scraper", {}, check_duplicate=True)
        assert task_id is None

    async def test_skips_duplicate_check_when_disabled(self):
        conn = _make_conn(fetchval=99)
        with _patch_connect(conn):
            task_id = await enqueue_task("scraper", {}, check_duplicate=False)
        # fetchval should only be called once (for the INSERT), not twice
        assert task_id == 99

    async def test_payload_serialised_as_json(self):
        conn = _make_conn(fetchval=1)
        # Override fetchval: first call (no duplicate check disabled, but
        # check_duplicate=True by default) returns False (no dup), second returns task_id
        call_results = [False, 1]
        call_idx = 0

        async def side_fetchval(*args, **kwargs):
            nonlocal call_idx
            val = call_results[call_idx]
            call_idx += 1
            return val

        conn.fetchval = AsyncMock(side_effect=side_fetchval)
        with _patch_connect(conn):
            await enqueue_task("email", {"minutes": 60}, check_duplicate=True)

        # The INSERT call includes json.dumps(payload) – check it was serialisable
        insert_call = conn.fetchval.call_args_list[-1]
        payload_arg = insert_call[0][2]  # positional arg index 2 is payload
        assert payload_arg == json.dumps({"minutes": 60})

    async def test_connection_closed_on_success(self):
        conn = _make_conn(fetchval=5)
        call_results = [False, 5]
        idx = [0]

        async def side(*a, **kw):
            v = call_results[idx[0]]
            idx[0] += 1
            return v

        conn.fetchval = AsyncMock(side_effect=side)
        with _patch_connect(conn):
            await enqueue_task("geocoding", {})
        conn.close.assert_awaited_once()

    async def test_connection_closed_on_duplicate(self):
        conn = _make_conn()
        conn.fetchval = AsyncMock(return_value=True)
        with _patch_connect(conn):
            await enqueue_task("scraper", {}, check_duplicate=True)
        conn.close.assert_awaited_once()

    async def test_priority_passed_to_insert(self):
        conn = _make_conn(fetchval=7)
        call_results = [False, 7]
        idx = [0]

        async def side(*a, **kw):
            v = call_results[idx[0]]
            idx[0] += 1
            return v

        conn.fetchval = AsyncMock(side_effect=side)
        with _patch_connect(conn):
            await enqueue_task("scraper", {}, priority=10, check_duplicate=True)

        insert_call = conn.fetchval.call_args_list[-1]
        priority_arg = insert_call[0][3]
        assert priority_arg == 10


# ---------------------------------------------------------------------------
# Pattern F: enqueue_task delegates to utils.task_deduplication
# ---------------------------------------------------------------------------


class TestEnqueueTaskDedupDelegation:
    """The dedup check inside enqueue_task must go through
    utils.task_deduplication.is_task_pending - the single source of
    truth for what "in flight" means. Without this guard, someone could
    quietly reinline the EXISTS SQL and drift the contract again."""

    async def test_delegates_to_is_task_pending_when_check_enabled(self):
        conn = _make_conn(fetchval=1)  # INSERT returns task_id=1

        with patch(
            "workers.task_queue.is_task_pending",
            new_callable=AsyncMock,
            return_value=False,
        ) as mock_is_pending:
            with _patch_connect(conn):
                task_id = await enqueue_task(
                    "scraper", {"k": "v"}, check_duplicate=True,
                )

        mock_is_pending.assert_awaited_once()
        # Positional args: (conn, task_type, task_payload)
        call_args = mock_is_pending.await_args.args
        assert call_args[1] == "scraper"
        assert call_args[2] == {"k": "v"}
        assert task_id == 1

    async def test_skips_delegation_when_check_duplicate_false(self):
        conn = _make_conn(fetchval=1)

        with patch(
            "workers.task_queue.is_task_pending",
            new_callable=AsyncMock,
            return_value=False,
        ) as mock_is_pending:
            with _patch_connect(conn):
                await enqueue_task("scraper", {}, check_duplicate=False)

        mock_is_pending.assert_not_awaited()

    async def test_returns_none_when_is_task_pending_true(self):
        conn = _make_conn(fetchval=1)

        with patch(
            "workers.task_queue.is_task_pending",
            new_callable=AsyncMock,
            return_value=True,
        ):
            with _patch_connect(conn):
                task_id = await enqueue_task("scraper", {}, check_duplicate=True)

        assert task_id is None
        # INSERT must NOT have been attempted (only the dedup call ran)
        conn.fetchval.assert_not_awaited()


# ---------------------------------------------------------------------------
# get_task_status
# ---------------------------------------------------------------------------

class TestGetTaskStatus:
    async def test_returns_dict_when_found(self):
        record = {"id": 1, "task_type": "scraper", "status": "completed",
                  "priority": 0, "retry_count": 0, "max_retries": 3,
                  "claimed_by": None, "claimed_at": None,
                  "created_at": None, "scheduled_for": None, "error_message": None}
        conn = _make_conn(fetchrow=record)
        with _patch_connect(conn):
            result = await get_task_status(1)
        assert result["task_type"] == "scraper"
        assert result["status"] == "completed"

    async def test_returns_none_when_not_found(self):
        conn = _make_conn(fetchrow=None)
        with _patch_connect(conn):
            result = await get_task_status(999)
        assert result is None

    async def test_connection_closed(self):
        conn = _make_conn(fetchrow=None)
        with _patch_connect(conn):
            await get_task_status(1)
        conn.close.assert_awaited_once()


# ---------------------------------------------------------------------------
# cancel_task
# ---------------------------------------------------------------------------

class TestCancelTask:
    async def test_returns_true_when_cancelled(self):
        conn = _make_conn(execute="UPDATE 1")
        with _patch_connect(conn):
            result = await cancel_task(1)
        assert result is True

    async def test_returns_false_when_not_found(self):
        conn = _make_conn(execute="UPDATE 0")
        with _patch_connect(conn):
            result = await cancel_task(999)
        assert result is False

    async def test_connection_closed(self):
        conn = _make_conn(execute="UPDATE 1")
        with _patch_connect(conn):
            await cancel_task(1)
        conn.close.assert_awaited_once()


# ---------------------------------------------------------------------------
# get_pending_tasks
# ---------------------------------------------------------------------------

class TestGetPendingTasks:
    async def test_returns_list_of_dicts(self):
        rows = [
            {"id": 1, "task_type": "scraper", "task_payload": "{}", "priority": 0,
             "retry_count": 0, "created_at": None, "scheduled_for": None},
        ]
        conn = _make_conn(fetch=rows)
        with _patch_connect(conn):
            result = await get_pending_tasks()
        assert len(result) == 1
        assert result[0]["task_type"] == "scraper"

    async def test_filters_by_task_type(self):
        rows = [
            {"id": 2, "task_type": "email", "task_payload": "{}", "priority": 5,
             "retry_count": 0, "created_at": None, "scheduled_for": None},
        ]
        conn = _make_conn(fetch=rows)
        with _patch_connect(conn):
            result = await get_pending_tasks(task_type="email")
        # The filtered query should be used – verify fetch was called
        conn.fetch.assert_awaited_once()
        assert result[0]["task_type"] == "email"

    async def test_returns_empty_list_when_none(self):
        conn = _make_conn(fetch=[])
        with _patch_connect(conn):
            result = await get_pending_tasks()
        assert result == []

    async def test_connection_closed(self):
        conn = _make_conn(fetch=[])
        with _patch_connect(conn):
            await get_pending_tasks()
        conn.close.assert_awaited_once()


# ---------------------------------------------------------------------------
# get_queue_stats
# ---------------------------------------------------------------------------

class TestGetQueueStats:
    async def test_returns_stats_dict(self):
        row = {"total_tasks": 10, "pending": 3, "claimed": 1,
               "completed": 5, "failed": 1, "task_types": 2, "active_workers": 1}
        conn = _make_conn(fetchrow=row)
        with _patch_connect(conn):
            result = await get_queue_stats()
        assert result["total_tasks"] == 10
        assert result["pending"] == 3

    async def test_connection_closed(self):
        row = {"total_tasks": 0, "pending": 0, "claimed": 0,
               "completed": 0, "failed": 0, "task_types": 0, "active_workers": 0}
        conn = _make_conn(fetchrow=row)
        with _patch_connect(conn):
            await get_queue_stats()
        conn.close.assert_awaited_once()


# ---------------------------------------------------------------------------
# get_stats_by_type
# ---------------------------------------------------------------------------

class TestGetStatsByType:
    async def test_returns_list(self):
        rows = [
            {"task_type": "scraper", "total": 5, "pending": 1,
             "claimed": 0, "completed": 4, "failed": 0},
        ]
        conn = _make_conn(fetch=rows)
        with _patch_connect(conn):
            result = await get_stats_by_type()
        assert len(result) == 1
        assert result[0]["task_type"] == "scraper"

    async def test_connection_closed(self):
        conn = _make_conn(fetch=[])
        with _patch_connect(conn):
            await get_stats_by_type()
        conn.close.assert_awaited_once()


# ---------------------------------------------------------------------------
# cleanup_old_tasks
# ---------------------------------------------------------------------------

class TestCleanupOldTasks:
    async def test_returns_deleted_count(self):
        conn = _make_conn(execute="DELETE 7")
        with _patch_connect(conn):
            count = await cleanup_old_tasks(older_than_days=7)
        assert count == 7

    async def test_returns_zero_when_none_deleted(self):
        conn = _make_conn(execute="DELETE 0")
        with _patch_connect(conn):
            count = await cleanup_old_tasks()
        assert count == 0

    async def test_connection_closed(self):
        conn = _make_conn(execute="DELETE 0")
        with _patch_connect(conn):
            await cleanup_old_tasks()
        conn.close.assert_awaited_once()


# ---------------------------------------------------------------------------
# cleanup_expired_tasks
# ---------------------------------------------------------------------------

class TestCleanupExpiredTasks:
    async def test_returns_expired_count(self):
        conn = _make_conn(execute="UPDATE 3")
        with _patch_connect(conn):
            count = await cleanup_expired_tasks()
        assert count == 3

    async def test_returns_zero_when_none_expired(self):
        conn = _make_conn(execute="UPDATE 0")
        with _patch_connect(conn):
            count = await cleanup_expired_tasks()
        assert count == 0

    async def test_connection_closed(self):
        conn = _make_conn(execute="UPDATE 0")
        with _patch_connect(conn):
            await cleanup_expired_tasks()
        conn.close.assert_awaited_once()


# ---------------------------------------------------------------------------
# Convenience trigger functions
# ---------------------------------------------------------------------------

class TestTriggerFunctions:
    async def test_trigger_scraper_returns_task_id(self):
        with patch("workers.task_queue.enqueue_task", new_callable=AsyncMock, return_value=10):
            result = await trigger_scraper()
        assert result == 10

    async def test_trigger_scraper_task_type_is_scraper(self):
        with patch("workers.task_queue.enqueue_task", new_callable=AsyncMock, return_value=1) as m:
            await trigger_scraper()
        call_args = m.call_args
        assert call_args[0][0] == "scraper"

    async def test_trigger_scraper_allow_duplicate(self):
        with patch("workers.task_queue.enqueue_task", new_callable=AsyncMock, return_value=1) as m:
            await trigger_scraper(allow_duplicate=True)
        # check_duplicate should be False
        assert m.call_args.kwargs.get("check_duplicate") is False

    async def test_trigger_geocoding_returns_task_id(self):
        with patch("workers.task_queue.enqueue_task", new_callable=AsyncMock, return_value=20):
            result = await trigger_geocoding()
        assert result == 20

    async def test_trigger_geocoding_task_type(self):
        with patch("workers.task_queue.enqueue_task", new_callable=AsyncMock, return_value=1) as m:
            await trigger_geocoding()
        assert m.call_args[0][0] == "geocoding"

    async def test_trigger_email_returns_task_id(self):
        with patch("workers.task_queue.enqueue_task", new_callable=AsyncMock, return_value=30):
            result = await trigger_email()
        assert result == 30

    async def test_trigger_email_default_minutes(self):
        with patch("workers.task_queue.enqueue_task", new_callable=AsyncMock, return_value=1) as m:
            await trigger_email()
        payload = m.call_args[0][1]
        assert payload["minutes"] == 1440

    async def test_trigger_email_custom_minutes(self):
        with patch("workers.task_queue.enqueue_task", new_callable=AsyncMock, return_value=1) as m:
            await trigger_email(minutes=720)
        payload = m.call_args[0][1]
        assert payload["minutes"] == 720

    async def test_trigger_email_priority_is_5(self):
        with patch("workers.task_queue.enqueue_task", new_callable=AsyncMock, return_value=1) as m:
            await trigger_email()
        assert m.call_args.kwargs.get("priority") == 5

    async def test_trigger_image_download_returns_task_id(self):
        with patch("workers.task_queue.enqueue_task", new_callable=AsyncMock, return_value=40):
            result = await trigger_image_download("prop_1", ["url1", "url2"])
        assert result == 40

    async def test_trigger_image_download_payload_contents(self):
        with patch("workers.task_queue.enqueue_task", new_callable=AsyncMock, return_value=1) as m:
            await trigger_image_download("prop_42", ["img1.jpg", "img2.jpg"])
        payload = m.call_args[0][1]
        assert payload["property_id"] == "prop_42"
        assert payload["image_urls"] == ["img1.jpg", "img2.jpg"]

    async def test_trigger_image_download_task_type(self):
        with patch("workers.task_queue.enqueue_task", new_callable=AsyncMock, return_value=1) as m:
            await trigger_image_download("p1", [])
        assert m.call_args[0][0] == "image"
