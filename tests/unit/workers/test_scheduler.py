"""
Unit tests for workers/scheduler.py

All asyncpg calls are patched – no real DB required.
"""
import asyncio
import json
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from workers.scheduler import TaskScheduler, handle_task_completion, run_scheduler_until

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_conn(fetchval=None, fetchrow=None, fetch=None, execute=None):
    conn = AsyncMock()
    conn.fetchval = AsyncMock(return_value=fetchval)
    conn.fetchrow = AsyncMock(return_value=fetchrow)
    conn.fetch = AsyncMock(return_value=fetch or [])
    conn.execute = AsyncMock(return_value=execute or "UPDATE 0")
    return conn


class _FakeAcquire:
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


def _patch_create_pool(pool):
    return patch("asyncpg.create_pool", new_callable=AsyncMock, return_value=pool)


# ---------------------------------------------------------------------------
# TaskScheduler.__init__
# ---------------------------------------------------------------------------

class TestTaskSchedulerInit:
    def test_default_check_interval(self):
        s = TaskScheduler()
        assert s.check_interval == 60

    def test_custom_check_interval(self):
        s = TaskScheduler(check_interval=30)
        assert s.check_interval == 30

    def test_running_false_initially(self):
        s = TaskScheduler()
        assert s.running is False

    def test_pool_none_initially(self):
        s = TaskScheduler()
        assert s.pool is None


# ---------------------------------------------------------------------------
# TaskScheduler.stop
# ---------------------------------------------------------------------------

class TestTaskSchedulerStop:
    async def test_sets_running_false(self):
        s = TaskScheduler()
        s.running = True
        conn = _make_conn()
        s.pool = _make_pool(conn)

        await s.stop()

        assert s.running is False

    async def test_closes_pool(self):
        s = TaskScheduler()
        s.running = True
        conn = _make_conn()
        pool = _make_pool(conn)
        s.pool = pool

        await s.stop()

        pool.close.assert_awaited_once()

    async def test_stop_without_pool_does_not_raise(self):
        s = TaskScheduler()
        s.running = True
        s.pool = None
        await s.stop()  # must not raise


# ---------------------------------------------------------------------------
# TaskScheduler._check_and_enqueue_tasks
# ---------------------------------------------------------------------------

class TestCheckAndEnqueueTasks:
    async def test_does_nothing_when_no_tasks_due(self):
        s = TaskScheduler()
        conn = _make_conn(fetch=[])
        s.pool = _make_pool(conn)

        with patch.object(s, "_enqueue_scheduled_task", new_callable=AsyncMock) as mock_enqueue:
            await s._check_and_enqueue_tasks()

        mock_enqueue.assert_not_awaited()

    async def test_enqueues_each_due_task(self):
        s = TaskScheduler()
        tasks = [
            {"id": 1, "name": "scraper", "task_type": "scraper",
             "task_payload": "{}", "next_task_type": None, "next_task_payload": None,
             "priority": 0, "max_retries": 3, "next_run_at": "2026-01-01 00:00"},
            {"id": 2, "name": "geocoding", "task_type": "geocoding",
             "task_payload": "{}", "next_task_type": None, "next_task_payload": None,
             "priority": 0, "max_retries": 3, "next_run_at": "2026-01-01 00:00"},
        ]
        conn = _make_conn(fetch=tasks)
        s.pool = _make_pool(conn)

        with patch.object(s, "_enqueue_scheduled_task", new_callable=AsyncMock) as mock_enqueue:
            await s._check_and_enqueue_tasks()

        assert mock_enqueue.call_count == 2

    async def test_continues_on_enqueue_error(self):
        """If one task fails to enqueue, the rest should still be processed."""
        s = TaskScheduler()
        tasks = [
            {"id": 1, "name": "a", "task_type": "scraper",
             "task_payload": "{}", "next_task_type": None, "next_task_payload": None,
             "priority": 0, "max_retries": 3, "next_run_at": "now"},
            {"id": 2, "name": "b", "task_type": "email",
             "task_payload": "{}", "next_task_type": None, "next_task_payload": None,
             "priority": 0, "max_retries": 3, "next_run_at": "now"},
        ]
        conn = _make_conn(fetch=tasks)
        s.pool = _make_pool(conn)

        call_count = [0]

        async def side(conn, task):
            call_count[0] += 1
            if call_count[0] == 1:
                raise Exception("DB error on first task")

        with patch.object(s, "_enqueue_scheduled_task", side_effect=side):
            await s._check_and_enqueue_tasks()  # must not raise

        assert call_count[0] == 2


# ---------------------------------------------------------------------------
# TaskScheduler._enqueue_scheduled_task
# ---------------------------------------------------------------------------

class TestEnqueueScheduledTask:
    async def test_inserts_task_into_queue(self):
        s = TaskScheduler()
        conn = _make_conn(fetchval=10)
        # Second fetchval call is for next_run_at lookup
        call_results = [10, "2026-06-01 00:00"]
        idx = [0]

        async def side(*a, **kw):
            v = call_results[idx[0]]
            idx[0] = min(idx[0] + 1, len(call_results) - 1)
            return v

        conn.fetchval = AsyncMock(side_effect=side)
        conn.execute = AsyncMock(return_value="INSERT 0 1")

        schedule = {
            "id": 1,
            "name": "daily_scraper",
            "task_type": "scraper",
            "task_payload": "{}",
            "next_task_type": None,
            "next_task_payload": None,
            "priority": 0,
            "max_retries": 3,
        }
        await s._enqueue_scheduled_task(conn, schedule)

        # fetchval called at least once for INSERT RETURNING id
        conn.fetchval.assert_awaited()

    async def test_sends_notify(self):
        s = TaskScheduler()
        call_results = [5, "2026-06-01 00:00"]
        idx = [0]

        conn = _make_conn()

        async def side_fetchval(*a, **kw):
            v = call_results[idx[0]]
            idx[0] = min(idx[0] + 1, len(call_results) - 1)
            return v

        conn.fetchval = AsyncMock(side_effect=side_fetchval)
        conn.execute = AsyncMock()

        schedule = {
            "id": 1, "name": "test", "task_type": "scraper",
            "task_payload": "{}", "next_task_type": None,
            "next_task_payload": None, "priority": 0, "max_retries": 3,
        }
        await s._enqueue_scheduled_task(conn, schedule)

        # NOTIFY should be in one of the execute calls
        execute_calls_str = " ".join(str(c) for c in conn.execute.call_args_list)
        assert "NOTIFY" in execute_calls_str

    async def test_inserts_task_chain_when_next_task_type_set(self):
        s = TaskScheduler()
        call_results = [7, "2026-06-01 00:00"]
        idx = [0]

        conn = _make_conn()

        async def side_fetchval(*a, **kw):
            v = call_results[idx[0]]
            idx[0] = min(idx[0] + 1, len(call_results) - 1)
            return v

        conn.fetchval = AsyncMock(side_effect=side_fetchval)
        conn.execute = AsyncMock()

        schedule = {
            "id": 2, "name": "chain_test", "task_type": "scraper",
            "task_payload": "{}", "next_task_type": "geocoding",
            "next_task_payload": "{}", "priority": 0, "max_retries": 3,
        }
        await s._enqueue_scheduled_task(conn, schedule)

        execute_calls_str = " ".join(str(c) for c in conn.execute.call_args_list)
        assert "task_chains" in execute_calls_str

    async def test_updates_next_run_time(self):
        s = TaskScheduler()
        call_results = [3, "2026-07-01 00:00"]
        idx = [0]

        conn = _make_conn()

        async def side_fetchval(*a, **kw):
            v = call_results[idx[0]]
            idx[0] = min(idx[0] + 1, len(call_results) - 1)
            return v

        conn.fetchval = AsyncMock(side_effect=side_fetchval)
        conn.execute = AsyncMock()

        schedule = {
            "id": 3, "name": "t", "task_type": "email",
            "task_payload": "{}", "next_task_type": None,
            "next_task_payload": None, "priority": 5, "max_retries": 3,
        }
        await s._enqueue_scheduled_task(conn, schedule)

        # update_next_run_time should be called via execute
        execute_calls_str = " ".join(str(c) for c in conn.execute.call_args_list)
        assert "update_next_run_time" in execute_calls_str


# ---------------------------------------------------------------------------
# handle_task_completion
# ---------------------------------------------------------------------------

class TestHandleTaskCompletion:
    async def test_does_nothing_when_no_chains(self):
        conn = _make_conn(fetch=[])
        with patch("asyncpg.connect", new_callable=AsyncMock, return_value=conn):
            await handle_task_completion(99)

        # No INSERT or NOTIFY should be issued
        execute_calls_str = " ".join(str(c) for c in conn.execute.call_args_list)
        assert "INSERT" not in execute_calls_str

    async def test_enqueues_chained_task(self):
        chains = [
            {
                "next_task_type": "geocoding",
                "next_task_payload": json.dumps({"auto_trigger_email": True}),
                "priority": 0,
                "max_retries": 3,
            }
        ]
        conn = _make_conn(fetch=chains, fetchval=20)
        with patch("asyncpg.connect", new_callable=AsyncMock, return_value=conn):
            await handle_task_completion(10)

        execute_calls_str = " ".join(str(c) for c in conn.execute.call_args_list)
        assert "NOTIFY" in execute_calls_str

    async def test_deletes_chain_records_after_processing(self):
        chains = [
            {
                "next_task_type": "email",
                "next_task_payload": json.dumps({"minutes": 1440}),
                "priority": 5,
                "max_retries": 3,
            }
        ]
        conn = _make_conn(fetch=chains, fetchval=30)
        with patch("asyncpg.connect", new_callable=AsyncMock, return_value=conn):
            await handle_task_completion(10)

        execute_calls_str = " ".join(str(c) for c in conn.execute.call_args_list)
        assert "DELETE" in execute_calls_str

    async def test_extends_chain_for_geocoding_to_email(self):
        """When chained task is geocoding, a geocoding→email chain is also created."""
        chains = [
            {
                "next_task_type": "geocoding",
                "next_task_payload": "{}",
                "priority": 0,
                "max_retries": 3,
            }
        ]
        conn = _make_conn(fetch=chains, fetchval=40)
        with patch("asyncpg.connect", new_callable=AsyncMock, return_value=conn):
            await handle_task_completion(5)

        # The extension INSERT for geocoding→email chain
        execute_calls_str = " ".join(str(c) for c in conn.execute.call_args_list)
        assert "task_chains" in execute_calls_str

    async def test_connection_closed_after_completion(self):
        conn = _make_conn(fetch=[])
        with patch("asyncpg.connect", new_callable=AsyncMock, return_value=conn):
            await handle_task_completion(1)

        conn.close.assert_awaited_once()

    async def test_connection_closed_even_when_chains_present(self):
        chains = [
            {
                "next_task_type": "email",
                "next_task_payload": "{}",
                "priority": 0,
                "max_retries": 3,
            }
        ]
        conn = _make_conn(fetch=chains, fetchval=50)
        with patch("asyncpg.connect", new_callable=AsyncMock, return_value=conn):
            await handle_task_completion(2)

        conn.close.assert_awaited_once()

    async def test_string_payload_parsed_as_json(self):
        """next_task_payload as a JSON string should not cause errors."""
        chains = [
            {
                "next_task_type": "email",
                "next_task_payload": '{"minutes": 1440}',  # string, not dict
                "priority": 5,
                "max_retries": 3,
            }
        ]
        conn = _make_conn(fetch=chains, fetchval=60)
        with patch("asyncpg.connect", new_callable=AsyncMock, return_value=conn):
            await handle_task_completion(3)  # must not raise


# ---------------------------------------------------------------------------
# Interval schedules are not enqueued again while their task is in flight
# (FR-2.12)
# ---------------------------------------------------------------------------


class TestIntervalScheduleDeduplication:
    SCHEDULE = {
        "id": 9, "name": "watchlist_check_15m", "task_type": "watchlist_check",
        "task_payload": "{}", "next_task_type": None, "next_task_payload": None,
        "priority": 0, "max_retries": 1, "schedule_type": "interval",
    }

    async def test_skipped_while_the_previous_task_is_pending_or_claimed(self):
        s = TaskScheduler()
        conn = _make_conn(fetchval=True)        # is_task_pending -> True

        await s._enqueue_scheduled_task(conn, dict(self.SCHEDULE))

        sqls = " ".join(str(c) for c in conn.execute.call_args_list)
        assert "INSERT INTO task_queue" not in " ".join(str(c) for c in conn.fetchval.call_args_list)
        assert "NOTIFY" not in sqls
        assert "update_next_run_time" not in sqls      # a skip is not a run
        assert "interval_seconds" in sqls               # next_run_at moves on one interval
        # The dedup query received the parsed payload, not the JSON string.
        dedup_call = conn.fetchval.call_args_list[0]
        assert dedup_call.args[1:] == ("watchlist_check", "{}")

    async def test_enqueued_when_nothing_is_in_flight(self):
        s = TaskScheduler()
        conn = _make_conn()
        conn.fetchval = AsyncMock(side_effect=[False, 77, "2026-11-18 10:15"])

        await s._enqueue_scheduled_task(conn, dict(self.SCHEDULE))

        assert "INSERT INTO task_queue" in str(conn.fetchval.call_args_list[1])
        sqls = " ".join(str(c) for c in conn.execute.call_args_list)
        assert "NOTIFY task_watchlist_check" in sqls
        assert "update_next_run_time" in sqls

    async def test_cron_schedules_are_not_deduplicated(self):
        s = TaskScheduler()
        conn = _make_conn()
        conn.fetchval = AsyncMock(side_effect=[12, "2026-11-19 14:00"])
        schedule = dict(self.SCHEDULE, name="daily_scraper_14:00", task_type="scraper", schedule_type="cron")

        await s._enqueue_scheduled_task(conn, schedule)

        assert "INSERT INTO task_queue" in str(conn.fetchval.call_args_list[0])
        assert conn.fetchval.await_count == 2


# ---------------------------------------------------------------------------
# Stopping with the worker
# ---------------------------------------------------------------------------

class TestStopWithTheWorker:
    async def test_stop_ends_the_wait_between_checks(self):
        s = TaskScheduler(check_interval=3600)
        conn = _make_conn(fetchval=True, fetch=[])
        with _patch_create_pool(_make_pool(conn)):
            run = asyncio.create_task(s.start())
            await asyncio.sleep(0.05)
            await s.stop()
            await asyncio.wait_for(run, timeout=1)

    async def test_the_worker_s_shutdown_stops_it(self):
        s = TaskScheduler(check_interval=3600)
        stop_event = asyncio.Event()
        conn = _make_conn(fetchval=True, fetch=[])
        pool = _make_pool(conn)
        with _patch_create_pool(pool):
            run = asyncio.create_task(run_scheduler_until(s, stop_event))
            await asyncio.sleep(0.05)
            stop_event.set()
            await asyncio.wait_for(run, timeout=1)
        assert s.running is False
        pool.close.assert_awaited_once()

    async def test_a_crash_is_raised(self):
        s = TaskScheduler()
        with patch("workers.scheduler.asyncpg.create_pool", AsyncMock(side_effect=OSError("refused"))):
            with pytest.raises(OSError):
                await asyncio.wait_for(run_scheduler_until(s, asyncio.Event()), timeout=1)
