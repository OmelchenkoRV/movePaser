"""
Pattern D regression guards for workers/postgres_worker.py.

These tests pin the SQL contract that the worker speaks to Postgres:

  1. The atomic claim must go through the claim_next_task PG function
     (Alembic 015), not the old inline UPDATE...FROM SELECT FOR UPDATE
     SKIP LOCKED CTE. If a future change inlines it again, the test
     fails - and the contract drifts back into Python.

  2. Both interval-using queries (retry backoff in the failure path,
     timeout in _recover_stuck_claimed_tasks) must parameterize the
     minutes value via make_interval(mins => $N). The integer must NOT
     appear baked into the SQL text via f-string interpolation - the
     old %-format / f-string footgun.

The existing test_postgres_worker.py uses loose substring matches and
doesn't pin these contracts; this file is the strict guard.
"""
import json
import pytest
from unittest.mock import AsyncMock, MagicMock

from workers.postgres_worker import PostgresWorker

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


# ---------------------------------------------------------------------------
# Helpers (kept local so this file doesn't depend on test_postgres_worker.py)
# ---------------------------------------------------------------------------


class _FakeAcquire:
    def __init__(self, conn):
        self._conn = conn

    async def __aenter__(self):
        return self._conn

    async def __aexit__(self, *args):
        pass


def _make_worker_with_recording_conn(task_row=None, execute_returns="UPDATE 1"):
    """Build a worker whose pool yields a conn that records every
    fetchrow/execute call. Returns (worker, conn) so the test can
    inspect calls afterwards."""
    conn = MagicMock()
    conn.fetchrow = AsyncMock(return_value=task_row)
    conn.execute = AsyncMock(return_value=execute_returns)

    pool = MagicMock()
    pool.acquire = MagicMock(return_value=_FakeAcquire(conn))

    worker = PostgresWorker(
        worker_id="test-worker",
        task_handlers={"scraper": AsyncMock(return_value={"ok": True})},
    )
    worker.pool = pool
    return worker, conn


def _normalise_sql(sql: str) -> str:
    return " ".join(sql.split()).lower()


# ---------------------------------------------------------------------------
# Pattern D #1: claim goes through claim_next_task
# ---------------------------------------------------------------------------


class TestClaimGoesThroughPgFunction:
    async def test_claim_calls_claim_next_task_function(self):
        """The atomic claim must be `SELECT * FROM claim_next_task($1, $2)`.

        If someone inlines the UPDATE...FROM SELECT FOR UPDATE SKIP
        LOCKED CTE back into Python, this test fails - and the
        single-contract guarantee from Alembic 015 is broken.
        """
        worker, conn = _make_worker_with_recording_conn(task_row=None)

        await worker._claim_and_process_task("scraper")

        # Exactly one fetchrow call (the claim); zero or more execute
        # calls (none, because task_row was None).
        conn.fetchrow.assert_awaited_once()
        sql = _normalise_sql(conn.fetchrow.await_args.args[0])
        assert "claim_next_task($1, $2)" in sql, (
            "claim must go through the claim_next_task PG function"
        )

    async def test_claim_passes_worker_id_and_task_type_as_binds(self):
        worker, conn = _make_worker_with_recording_conn(task_row=None)

        await worker._claim_and_process_task("geocoding")

        args = conn.fetchrow.await_args.args
        assert args[1:] == ("test-worker", "geocoding"), (
            "worker_id and task_type must be bind parameters, in that order"
        )

    async def test_claim_does_not_inline_for_update_skip_locked(self):
        """Regression guard: the old inline CTE pattern must not
        sneak back in. The PG function owns FOR UPDATE SKIP LOCKED."""
        worker, conn = _make_worker_with_recording_conn(task_row=None)

        await worker._claim_and_process_task("scraper")

        sql = _normalise_sql(conn.fetchrow.await_args.args[0])
        assert "for update skip locked" not in sql, (
            "FOR UPDATE SKIP LOCKED must live in the PG function, "
            "not be re-inlined in Python"
        )
        assert "update task_queue" not in sql, (
            "the inline UPDATE...RETURNING CTE must not come back"
        )


# ---------------------------------------------------------------------------
# Pattern D #3: retry backoff uses make_interval, not f-string
# ---------------------------------------------------------------------------


class TestRetryBackoffParameterized:
    async def test_retry_path_uses_make_interval_with_bind(self):
        """When a task fails below max_retries the worker schedules a
        retry with exponential backoff. The minutes value must travel
        as bind parameter $3, not be baked into the SQL via f-string."""
        worker, conn = _make_worker_with_recording_conn(
            task_row={
                "id": 42,
                "task_type": "scraper",
                "task_payload": json.dumps({}),
                "retry_count": 0,  # first retry -> 5 minutes
                "max_retries": 3,
            },
        )
        worker.task_handlers["scraper"] = AsyncMock(side_effect=RuntimeError("transient"))

        await worker._claim_and_process_task("scraper")

        # Find the UPDATE-to-pending call (retry path)
        retry_calls = [
            c for c in conn.execute.await_args_list
            if "pending" in str(c) and "scheduled_for" in str(c)
        ]
        assert len(retry_calls) == 1, "exactly one retry-update expected"
        sql, *_ = retry_calls[0].args
        sql_lower = _normalise_sql(sql)

        assert "make_interval(mins => $3)" in sql_lower, (
            "retry backoff must use make_interval with a bind parameter"
        )
        # The literal '5' (first-retry backoff) must NOT appear baked
        # into the SQL text - the f-string footgun.
        assert " 5 minutes" not in sql_lower
        assert "'5 minutes'" not in sql_lower

        args = retry_calls[0].args[1:]
        # (new_retry_count=1, task_id=42, backoff_minutes=5)
        assert args == (1, 42, 5)


# ---------------------------------------------------------------------------
# Pattern D #3: stuck-claim recovery uses make_interval, not f-string
# ---------------------------------------------------------------------------


class TestRecoverStuckClaimedParameterized:
    async def test_recover_uses_make_interval_with_bind(self):
        worker, conn = _make_worker_with_recording_conn(
            execute_returns="UPDATE 3",
        )

        await worker._recover_stuck_claimed_tasks(timeout_minutes=42)

        conn.execute.assert_awaited_once()
        sql, *args = conn.execute.await_args.args
        sql_lower = _normalise_sql(sql)

        assert "make_interval(mins => $1)" in sql_lower, (
            "stuck-claim recovery must use make_interval with a bind parameter"
        )
        # The literal '42' must NOT appear baked into the SQL text.
        assert "42" not in sql_lower
        assert tuple(args) == (42,)

    async def test_recover_uses_default_timeout_as_bind(self):
        """Default value (120) must also travel as a bind, not be
        templated in. Confirms the default-arg path didn't regress to
        f-string."""
        worker, conn = _make_worker_with_recording_conn(
            execute_returns="UPDATE 0",
        )

        await worker._recover_stuck_claimed_tasks()  # default 120

        sql, *args = conn.execute.await_args.args
        sql_lower = _normalise_sql(sql)
        assert "make_interval(mins => $1)" in sql_lower
        assert "120" not in sql_lower
        assert tuple(args) == (120,)
