"""
Unit tests for db.property_state_v2.PropertyStateManager, focused on
the Pattern G correctness work:

  - mark_completed / mark_failed must be guarded transitions: they only
    fire from 'pending'. A delayed worker arriving after
    recover_crashed_scrapes() must NOT clobber a row that has already
    been moved.

  - recover_crashed_scrapes / get_stuck_pending must parameterize the
    minutes value (no %-format SQL injection footgun, even though
    today's callers pass ints).

  - insert_discovered_urls_batch_with_hash must be a single SQL round
    trip and return correct {inserted, reset, skipped} buckets.
"""
import logging
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock

import pytest

from db.property_state_v2 import PropertyStateManager

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


def _make_manager(execute_returns="UPDATE 1", fetch_returns=None, fetchrow_returns=None):
    """Build a PropertyStateManager whose pool yields a mock conn that
    records the SQL and args passed to execute/fetch/fetchrow."""
    execute_calls: list[tuple[str, tuple]] = []
    fetch_calls: list[tuple[str, tuple]] = []
    fetchrow_calls: list[tuple[str, tuple]] = []

    async def execute(sql, *args):
        execute_calls.append((sql, args))
        return execute_returns

    async def fetch(sql, *args):
        fetch_calls.append((sql, args))
        return fetch_returns or []

    async def fetchrow(sql, *args):
        fetchrow_calls.append((sql, args))
        return fetchrow_returns

    conn = MagicMock()
    conn.execute = AsyncMock(side_effect=execute)
    conn.fetch = AsyncMock(side_effect=fetch)
    conn.fetchrow = AsyncMock(side_effect=fetchrow)

    @asynccontextmanager
    async def acquire():
        yield conn

    pool = MagicMock()
    pool.acquire = acquire

    manager = PropertyStateManager(pool)
    return manager, execute_calls, fetch_calls, fetchrow_calls


# ---------------------------------------------------------------------------
# #1: mark_completed / mark_failed are guarded transitions
# ---------------------------------------------------------------------------


class TestMarkCompletedGuard:
    async def test_sql_contains_pending_guard(self):
        """Regression guard: the WHERE clause must restrict to pending,
        otherwise stale workers can overwrite recovered rows."""
        manager, calls, _, _ = _make_manager(execute_returns="UPDATE 1")

        await manager.mark_completed("prop1", scrape_hash="abc")

        sql = " ".join(calls[0][0].split()).lower()
        assert "scrape_status = 'pending'" in sql, (
            "mark_completed must only fire from pending; missing guard"
        )

    async def test_returns_true_when_row_updated(self):
        manager, _, _, _ = _make_manager(execute_returns="UPDATE 1")
        assert await manager.mark_completed("prop1", "abc") is True

    async def test_returns_false_when_guard_rejects(self, caplog):
        """If the row was moved by recover_crashed_scrapes (or anyone
        else) the UPDATE matches zero rows. Callers get False back AND
        a warning is logged so the skip is visible in Grafana."""
        manager, _, _, _ = _make_manager(execute_returns="UPDATE 0")

        with caplog.at_level(logging.WARNING, logger="db.property_state_v2"):
            result = await manager.mark_completed("prop1", "abc")

        assert result is False
        skipped = [r for r in caplog.records
                   if "mark_completed skipped" in r.message]
        assert len(skipped) == 1
        assert skipped[0].property_id == "prop1"


class TestMarkFailedGuard:
    async def test_sql_contains_pending_guard(self):
        manager, calls, _, _ = _make_manager(execute_returns="UPDATE 1")

        await manager.mark_failed("prop1", "boom")

        sql = " ".join(calls[0][0].split()).lower()
        assert "scrape_status = 'pending'" in sql, (
            "mark_failed must only fire from pending; missing guard"
        )

    async def test_returns_true_when_row_updated(self):
        manager, _, _, _ = _make_manager(execute_returns="UPDATE 1")
        assert await manager.mark_failed("prop1", "boom") is True

    async def test_returns_false_when_guard_rejects(self, caplog):
        manager, _, _, _ = _make_manager(execute_returns="UPDATE 0")

        with caplog.at_level(logging.WARNING, logger="db.property_state_v2"):
            result = await manager.mark_failed("prop1", "boom")

        assert result is False
        skipped = [r for r in caplog.records
                   if "mark_failed skipped" in r.message]
        assert len(skipped) == 1
        assert skipped[0].property_id == "prop1"


# ---------------------------------------------------------------------------
# #2: parameterized make_interval, no %-format injection
# ---------------------------------------------------------------------------


class TestRecoverCrashedScrapesParameterized:
    async def test_uses_make_interval_with_bind(self):
        """The minutes value must travel as a bind parameter, not a
        %-format substitution. The SQL text contains $1 and
        make_interval; the value comes through args[0]."""
        manager, calls, _, _ = _make_manager(execute_returns="UPDATE 3")

        await manager.recover_crashed_scrapes(timeout_minutes=42)

        sql, args = calls[0]
        sql_lower = sql.lower()
        assert "make_interval(mins => $1)" in sql_lower
        # The literal '42' must NOT appear baked into the SQL text.
        assert "42" not in sql_lower
        assert args == (42,)

    async def test_returns_recovered_count(self):
        manager, _, _, _ = _make_manager(execute_returns="UPDATE 7")
        result = await manager.recover_crashed_scrapes(timeout_minutes=10)
        assert result == 7


class TestGetStuckPendingParameterized:
    async def test_uses_make_interval_with_bind(self):
        manager, _, fetch_calls, _ = _make_manager(fetch_returns=[])

        await manager.get_stuck_pending(minutes=15)

        sql, args = fetch_calls[0]
        sql_lower = sql.lower()
        assert "make_interval(mins => $1)" in sql_lower
        assert "15" not in sql_lower
        assert args == (15,)


# ---------------------------------------------------------------------------
# #3: insert_discovered_urls_batch_with_hash is one round-trip
# ---------------------------------------------------------------------------


class TestInsertDiscoveredUrlsBatchWithHash:
    async def test_empty_input_short_circuits(self):
        """No SQL should run for an empty batch."""
        manager, exec_calls, fetch_calls, fetchrow_calls = _make_manager()

        result = await manager.insert_discovered_urls_batch_with_hash([])

        assert result == {'inserted': 0, 'reset': 0, 'skipped': 0}
        assert exec_calls == []
        assert fetch_calls == []
        assert fetchrow_calls == []

    async def test_single_sql_roundtrip_for_batch(self):
        """Regression guard against the old per-row loop. A batch of
        many cards must produce exactly one conn.fetch call, not
        N or 2N."""
        cards = [(f"p{i}", f"u{i}", f"h{i}") for i in range(20)]
        manager, _, fetch_calls, fetchrow_calls = _make_manager(
            fetch_returns=[{'was_insert': True} for _ in cards]
        )

        await manager.insert_discovered_urls_batch_with_hash(cards)

        assert len(fetch_calls) == 1, (
            "batch must be a single SQL statement; "
            f"got {len(fetch_calls)} round-trips"
        )
        assert fetchrow_calls == [], (
            "old per-row SELECT scrape_status pattern must be gone"
        )

    async def test_sql_uses_unnest_and_on_conflict_with_hash_guard(self):
        """SQL shape: must unnest the three arrays, conflict-update
        only on completed-and-hash-differs, and return xmax=0 so the
        caller can bucket inserted vs reset."""
        manager, _, fetch_calls, _ = _make_manager(fetch_returns=[])

        await manager.insert_discovered_urls_batch_with_hash([("p1", "u1", "h1")])

        sql = " ".join(fetch_calls[0][0].split()).lower()
        assert "from unnest($1::text[], $2::text[], $3::text[])" in sql
        assert "on conflict (property_id) do update" in sql
        assert "where ps.scrape_status = 'completed'" in sql
        assert "ps.scrape_hash is distinct from excluded.scrape_hash" in sql
        assert "returning (xmax = 0) as was_insert" in sql

    async def test_buckets_inserted_reset_skipped(self):
        """3 cards in, mock returns 1 fresh insert + 1 conflict-update;
        the third didn't match the ON CONFLICT WHERE and is therefore
        skipped (not in RETURNING). Counts must add up."""
        cards = [("new", "u1", "h1"), ("changed", "u2", "h2"), ("same", "u3", "h3")]
        manager, _, _, _ = _make_manager(
            fetch_returns=[
                {'was_insert': True},   # "new" was an insert
                {'was_insert': False},  # "changed" was a conflict-update
                # "same" didn't satisfy ON CONFLICT WHERE -> not returned
            ]
        )

        result = await manager.insert_discovered_urls_batch_with_hash(cards)

        assert result == {'inserted': 1, 'reset': 1, 'skipped': 1}

    async def test_args_are_unzipped_to_three_arrays(self):
        """The three positional args to fetch must be lists of length
        len(cards), in column-major order (ids, urls, hashes)."""
        cards = [("p1", "u1", "h1"), ("p2", "u2", "h2")]
        manager, _, fetch_calls, _ = _make_manager(
            fetch_returns=[{'was_insert': True}, {'was_insert': True}]
        )

        await manager.insert_discovered_urls_batch_with_hash(cards)

        _, args = fetch_calls[0]
        assert args == (["p1", "p2"], ["u1", "u2"], ["h1", "h2"])
