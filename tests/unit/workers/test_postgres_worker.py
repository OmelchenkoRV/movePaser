"""
Unit tests for workers/postgres_worker.py

All asyncpg calls (create_pool, connect) are patched – no real DB required.
"""
import asyncio
import json
import pytest
from unittest.mock import AsyncMock, MagicMock, patch, call

from workers.postgres_worker import PostgresWorker, run_worker_with_shutdown

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_pool_conn(task_row=None):
    """Create a mock asyncpg connection used inside pool.acquire()."""
    conn = AsyncMock()
    conn.fetchrow = AsyncMock(return_value=task_row)
    conn.execute = AsyncMock(return_value="UPDATE 1")
    return conn


class _FakeAcquire:
    """Async context manager that returns a mock connection."""
    def __init__(self, conn):
        self._conn = conn

    async def __aenter__(self):
        return self._conn

    async def __aexit__(self, *args):
        pass


def _make_pool(conn):
    pool = MagicMock()
    pool.acquire = MagicMock(return_value=_FakeAcquire(conn))
    pool.close = AsyncMock()
    return pool


def _make_listener_conn():
    conn = AsyncMock()
    conn.add_listener = AsyncMock()
    conn.close = AsyncMock()
    return conn


def _worker(handlers=None):
    handlers = handlers or {"scraper": AsyncMock(return_value={"ok": True})}
    return PostgresWorker(worker_id="test-worker", task_handlers=handlers)


# ---------------------------------------------------------------------------
# __init__
# ---------------------------------------------------------------------------

class TestPostgresWorkerInit:
    def test_worker_id_stored(self):
        w = _worker()
        assert w.worker_id == "test-worker"

    def test_task_handlers_stored(self):
        handler = AsyncMock()
        w = PostgresWorker("w1", {"scraper": handler})
        assert w.task_handlers["scraper"] is handler

    def test_running_is_false_initially(self):
        w = _worker()
        assert w.running is False

    def test_pool_is_none_initially(self):
        w = _worker()
        assert w.pool is None

    def test_listener_conn_is_none_initially(self):
        w = _worker()
        assert w.listener_conn is None


# ---------------------------------------------------------------------------
# _on_notification
# ---------------------------------------------------------------------------

class TestOnNotification:
    async def test_extracts_task_type_from_channel(self):
        w = _worker()
        conn_mock = MagicMock()
        created_tasks = []

        with patch("asyncio.create_task", side_effect=lambda coro: created_tasks.append(coro)):
            with patch.object(w, "_claim_and_process_task", new_callable=AsyncMock) as mock_claim:
                # Simulate notification
                await w._on_notification(conn_mock, 1234, "task_scraper", "99")
                # create_task was called with the coroutine
                assert len(created_tasks) == 1


# ---------------------------------------------------------------------------
# _claim_and_process_task – success path
# ---------------------------------------------------------------------------

class TestClaimAndProcessTaskSuccess:
    async def test_marks_task_completed_on_success(self):
        handler = AsyncMock(return_value={"done": True})
        w = PostgresWorker("w1", {"scraper": handler})

        task_row = {
            "id": 1,
            "task_type": "scraper",
            "task_payload": json.dumps({"key": "val"}),
            "retry_count": 0,
            "max_retries": 3,
        }
        conn = _make_pool_conn(task_row=task_row)
        w.pool = _make_pool(conn)

        await w._claim_and_process_task("scraper")

        # execute should have been called with UPDATE ... SET status = 'completed'
        execute_calls = conn.execute.call_args_list
        completed_call = any("completed" in str(c) for c in execute_calls)
        assert completed_call

    async def test_handler_called_with_payload(self):
        handler = AsyncMock(return_value={})
        w = PostgresWorker("w1", {"scraper": handler})

        payload = {"url": "https://example.com"}
        task_row = {
            "id": 2,
            "task_type": "scraper",
            "task_payload": json.dumps(payload),
            "retry_count": 0,
            "max_retries": 3,
        }
        conn = _make_pool_conn(task_row=task_row)
        w.pool = _make_pool(conn)

        await w._claim_and_process_task("scraper")

        handler.assert_awaited_once()
        args = handler.call_args
        assert args[0][0] == payload

    async def test_handler_receives_task_id_kwarg(self):
        handler = AsyncMock(return_value={})
        w = PostgresWorker("w1", {"scraper": handler})

        task_row = {
            "id": 55,
            "task_type": "scraper",
            "task_payload": json.dumps({}),
            "retry_count": 0,
            "max_retries": 3,
        }
        conn = _make_pool_conn(task_row=task_row)
        w.pool = _make_pool(conn)

        await w._claim_and_process_task("scraper")

        args = handler.call_args
        assert args[1].get("task_id") == 55

    async def test_no_task_skips_gracefully(self):
        """When no pending task is found, the method returns without error."""
        handler = AsyncMock()
        w = PostgresWorker("w1", {"scraper": handler})
        conn = _make_pool_conn(task_row=None)
        w.pool = _make_pool(conn)

        await w._claim_and_process_task("scraper")

        handler.assert_not_awaited()


# ---------------------------------------------------------------------------
# _claim_and_process_task – failure / retry paths
# ---------------------------------------------------------------------------

class TestClaimAndProcessTaskFailure:
    async def test_retries_task_on_failure_below_max(self):
        handler = AsyncMock(side_effect=RuntimeError("transient error"))
        w = PostgresWorker("w1", {"scraper": handler})

        task_row = {
            "id": 3,
            "task_type": "scraper",
            "task_payload": json.dumps({}),
            "retry_count": 0,
            "max_retries": 3,
        }
        conn = _make_pool_conn(task_row=task_row)
        w.pool = _make_pool(conn)

        await w._claim_and_process_task("scraper")

        # Should set back to pending (retry)
        execute_calls_str = " ".join(str(c) for c in conn.execute.call_args_list)
        assert "pending" in execute_calls_str

    async def test_marks_failed_when_max_retries_exceeded(self):
        handler = AsyncMock(side_effect=RuntimeError("permanent failure"))
        w = PostgresWorker("w1", {"scraper": handler})

        task_row = {
            "id": 4,
            "task_type": "scraper",
            "task_payload": json.dumps({}),
            "retry_count": 2,  # next would be 3 == max_retries
            "max_retries": 3,
        }
        conn = _make_pool_conn(task_row=task_row)
        w.pool = _make_pool(conn)

        await w._claim_and_process_task("scraper")

        execute_calls_str = " ".join(str(c) for c in conn.execute.call_args_list)
        assert "failed" in execute_calls_str

    async def test_records_failure_in_processed_events(self):
        handler = AsyncMock(side_effect=Exception("oops"))
        w = PostgresWorker("w1", {"scraper": handler})

        task_row = {
            "id": 5,
            "task_type": "scraper",
            "task_payload": json.dumps({}),
            "retry_count": 2,
            "max_retries": 3,
        }
        conn = _make_pool_conn(task_row=task_row)
        w.pool = _make_pool(conn)

        await w._claim_and_process_task("scraper")

        # processed_events INSERT should be called
        execute_calls_str = " ".join(str(c) for c in conn.execute.call_args_list)
        assert "processed_events" in execute_calls_str


# ---------------------------------------------------------------------------
# _poll_all_pending_tasks
# ---------------------------------------------------------------------------

class TestPollAllPendingTasks:
    async def test_polls_each_task_type(self):
        handler_a = AsyncMock()
        handler_b = AsyncMock()
        w = PostgresWorker("w1", {"scraper": handler_a, "email": handler_b})

        with patch.object(w, "_claim_and_process_task", new_callable=AsyncMock) as mock_claim:
            await w._poll_all_pending_tasks()

        assert mock_claim.call_count == 2
        called_types = {c[0][0] for c in mock_claim.call_args_list}
        assert "scraper" in called_types
        assert "email" in called_types


# ---------------------------------------------------------------------------
# stop
# ---------------------------------------------------------------------------

class TestWorkerStop:
    async def test_sets_running_false(self):
        w = _worker()
        w.running = True
        w.pool = _make_pool(_make_pool_conn())
        w.listener_conn = _make_listener_conn()

        await w.stop()

        assert w.running is False

    async def test_closes_listener_conn(self):
        w = _worker()
        w.running = True
        listener = _make_listener_conn()
        w.listener_conn = listener
        w.pool = _make_pool(_make_pool_conn())

        await w.stop()

        listener.close.assert_awaited_once()

    async def test_closes_pool(self):
        w = _worker()
        w.running = True
        pool = _make_pool(_make_pool_conn())
        w.pool = pool
        w.listener_conn = _make_listener_conn()

        await w.stop()

        pool.close.assert_awaited_once()

    async def test_stop_with_no_pool_does_not_raise(self):
        w = _worker()
        w.running = True
        # pool and listener_conn are None
        await w.stop()  # must not raise


# ---------------------------------------------------------------------------
# run_worker_with_shutdown
# ---------------------------------------------------------------------------

class TestRunWorkerWithShutdown:
    async def test_calls_setup_signal_handlers(self):
        w = _worker()
        w.shutdown_event = asyncio.Event()
        w.shutdown_event.set()  # signal immediately

        with patch.object(w, "setup_signal_handlers") as mock_setup:
            with patch.object(w, "start", new_callable=AsyncMock):
                with patch.object(w, "stop", new_callable=AsyncMock):
                    await run_worker_with_shutdown(w)

        mock_setup.assert_called_once()

    async def test_calls_stop_after_shutdown_event(self):
        w = _worker()
        w.shutdown_event = asyncio.Event()
        w.shutdown_event.set()  # trigger immediately

        with patch.object(w, "setup_signal_handlers"):
            with patch.object(w, "start", new_callable=AsyncMock):
                with patch.object(w, "stop", new_callable=AsyncMock) as mock_stop:
                    await run_worker_with_shutdown(w)

        mock_stop.assert_awaited_once()
