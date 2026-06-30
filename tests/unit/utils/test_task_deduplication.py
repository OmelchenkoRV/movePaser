"""
Unit tests for utils.task_deduplication.

Pattern F covers two things in this file:

  1. Correctness fix: is_task_pending must match in-flight 'claimed'
     tasks, not the stale 'processing' literal that no longer exists in
     the schema CHECK constraint. A regression here = duplicates slip
     past dedup while a worker is mid-process.

  2. Module surface: the orphan helpers (generate_task_hash,
     enqueue_task_deduplicated) are gone; only the genuinely-useful
     callables remain. Importing the dead names should raise.
"""
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock

import pytest

from utils import task_deduplication
from utils.task_deduplication import is_task_pending

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


def _make_conn(fetchval_returns=False):
    """Mock asyncpg connection that records the SQL passed to fetchval."""
    calls: list[tuple[str, tuple]] = []

    async def fetchval(sql, *args):
        calls.append((sql, args))
        return fetchval_returns

    conn = MagicMock()
    conn.fetchval = AsyncMock(side_effect=fetchval)
    return conn, calls


# ---------------------------------------------------------------------------
# is_task_pending SQL shape + status filter
# ---------------------------------------------------------------------------


class TestIsTaskPendingSqlShape:
    async def test_filters_on_pending_and_claimed(self):
        """The status filter must be ('pending', 'claimed').

        Regression guard: prior to Pattern F this read ('pending',
        'processing'), which the schema doesn't allow - silently
        making the dedup check a no-op for any in-flight 'claimed'
        task. If someone reintroduces 'processing' (or drops
        'claimed'), this test fails."""
        conn, calls = _make_conn(fetchval_returns=False)

        await is_task_pending(conn, "scraper", {"foo": "bar"})

        sql = " ".join(calls[0][0].split()).lower()
        assert "status in ('pending', 'claimed')" in sql, (
            "in-flight dedup must match both 'pending' and 'claimed'"
        )
        # Specifically forbid the old wrong literal.
        assert "'processing'" not in sql, (
            "'processing' is not a valid task_queue.status value; "
            "this filter never matched anything"
        )

    async def test_returns_true_when_duplicate_found(self):
        conn, _ = _make_conn(fetchval_returns=True)
        result = await is_task_pending(conn, "scraper", {"a": 1})
        assert result is True

    async def test_returns_false_when_no_duplicate(self):
        conn, _ = _make_conn(fetchval_returns=False)
        result = await is_task_pending(conn, "scraper", {"a": 1})
        assert result is False

    async def test_task_type_and_payload_passed_as_binds(self):
        conn, calls = _make_conn(fetchval_returns=False)
        await is_task_pending(conn, "geocoding", {"city": "Reading"})
        _, args = calls[0]
        # task_type is bind $1
        assert args[0] == "geocoding"
        # task_payload is bind $2; passed as JSON string so the
        # ON-WIRE form is unambiguous and the JSONB column on
        # Postgres parses it canonically.
        assert args[1] == '{"city": "Reading"}'


# ---------------------------------------------------------------------------
# Module surface: orphan helpers must be gone
# ---------------------------------------------------------------------------


class TestOrphanCallablesRemoved:
    def test_generate_task_hash_removed(self):
        assert not hasattr(task_deduplication, "generate_task_hash"), (
            "generate_task_hash was an unused helper; if it returns, "
            "make sure something actually calls it"
        )

    def test_enqueue_task_deduplicated_removed(self):
        assert not hasattr(task_deduplication, "enqueue_task_deduplicated"), (
            "enqueue_task_deduplicated duplicated workers.task_queue."
            "enqueue_task and was orphaned; do not reintroduce"
        )

    def test_admin_helpers_kept(self):
        # These are intentionally retained as ops helpers even though
        # nothing on the hot path calls them.
        assert callable(getattr(task_deduplication, "remove_duplicate_tasks", None))
        assert callable(getattr(task_deduplication, "get_duplicate_tasks", None))
