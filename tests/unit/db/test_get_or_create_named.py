"""
Unit tests for db.database.DatabaseConnector._get_or_create_named and
its four public shims (get_or_create_offer_type / _property_type /
_status / _tenure_type).

Covers:
  - None / empty input short-circuits to None (preserves old behaviour
    callers rely on to skip the FK).
  - Whitelist enforcement: an unknown table raises ValueError BEFORE
    any SQL runs.
  - Insert-then-return: a fresh name returns the new id and emits one
    "created new named lookup row" log record.
  - Get-existing-and-return: a known name returns the existing id and
    does NOT log a creation.
  - Each public shim routes to the correct table.
  - SQL shape is the race-safe ON CONFLICT idiom, not the old SELECT
    -then-INSERT TOCTOU pattern.
"""
import logging
from contextlib import asynccontextmanager

import pytest
from unittest.mock import AsyncMock, MagicMock

from db.database import DatabaseConnector

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_connector(fetchrow_returns):
    """Build a DatabaseConnector whose pool yields a mock conn that
    returns `fetchrow_returns` for any fetchrow call. Records the SQL
    and args passed to fetchrow so tests can assert on them."""
    fetchrow_calls: list[tuple[str, tuple]] = []

    async def fetchrow(sql, *args):
        fetchrow_calls.append((sql, args))
        return fetchrow_returns

    conn = MagicMock()
    conn.fetchrow = AsyncMock(side_effect=fetchrow)

    @asynccontextmanager
    async def acquire():
        yield conn

    pool = MagicMock()
    pool.acquire = acquire

    connector = DatabaseConnector()
    connector.pool = pool
    return connector, fetchrow_calls


# ---------------------------------------------------------------------------
# _get_or_create_named (the generic backend)
# ---------------------------------------------------------------------------


class TestGetOrCreateNamedNoneInput:
    async def test_none_name_returns_none_without_db_call(self):
        connector, calls = _make_connector(fetchrow_returns=(99, True))

        result = await connector._get_or_create_named("statuses", None)

        assert result is None
        assert calls == [], "No SQL should run when name is None"

    async def test_empty_string_returns_none_without_db_call(self):
        connector, calls = _make_connector(fetchrow_returns=(99, True))

        result = await connector._get_or_create_named("statuses", "")

        assert result is None
        assert calls == []


class TestGetOrCreateNamedWhitelist:
    async def test_unknown_table_raises_value_error(self):
        """Defence-in-depth: the table goes into SQL via f-string, so
        only whitelisted values are accepted. An attacker-controlled
        table name should never reach Postgres."""
        connector, calls = _make_connector(fetchrow_returns=(1, False))

        with pytest.raises(ValueError, match="Unknown lookup table"):
            await connector._get_or_create_named("user_passwords", "anything")

        assert calls == [], "No SQL should run for a rejected table"

    async def test_each_whitelisted_table_accepted(self):
        for table in ("offer_types", "property_types", "statuses", "tenure_types"):
            connector, _ = _make_connector(fetchrow_returns=(1, False))
            # Should NOT raise
            result = await connector._get_or_create_named(table, "anything")
            assert result == 1


class TestGetOrCreateNamedInsertPath:
    async def test_new_row_returns_id_and_logs_creation(self, caplog):
        """xmax=0 in the returned row indicates a fresh insert (not a
        conflict-update). The implementation logs the creation event;
        callers don't need to repeat this for audit."""
        connector, calls = _make_connector(fetchrow_returns=(42, True))

        with caplog.at_level(logging.INFO, logger="db.repositories.lookups"):
            result = await connector._get_or_create_named("statuses", "SOLD STC")

        assert result == 42
        # The SQL was called with the name
        assert calls == [(calls[0][0], ("SOLD STC",))]
        # Creation log emitted with structured fields
        creation_records = [
            r for r in caplog.records
            if r.message == "Created new named lookup row"
        ]
        assert len(creation_records) == 1
        rec = creation_records[0]
        assert rec.table == "statuses"
        # `name` is reserved on LogRecord (= logger name); the SQL column
        # is logged as `lookup_name` in extra. See implementation comment.
        assert rec.lookup_name == "SOLD STC"
        assert rec.id == 42


class TestGetOrCreateNamedExistingPath:
    async def test_existing_row_returns_id_without_logging(self, caplog):
        """xmax!=0 means the row already existed (the ON CONFLICT path
        fired). No creation log - the row isn't new from our POV."""
        connector, _ = _make_connector(fetchrow_returns=(7, False))

        with caplog.at_level(logging.INFO, logger="db.repositories.lookups"):
            result = await connector._get_or_create_named("statuses", "SOLD STC")

        assert result == 7
        creation_records = [
            r for r in caplog.records
            if r.message == "Created new named lookup row"
        ]
        assert creation_records == [], (
            "Existing row must not emit a creation log"
        )


class TestGetOrCreateNamedSqlShape:
    async def test_sql_uses_race_safe_on_conflict_pattern(self):
        """Regression guard: the SQL must use INSERT ... ON CONFLICT ...
        RETURNING (single round-trip, race-safe), NOT the old SELECT-
        then-INSERT pattern (which had a TOCTOU window that crashed
        concurrent callers with UniqueViolationError)."""
        connector, calls = _make_connector(fetchrow_returns=(1, True))

        await connector._get_or_create_named("statuses", "test")

        sql = " ".join(calls[0][0].split()).upper()
        assert "INSERT INTO STATUSES" in sql
        assert "ON CONFLICT (NAME) DO UPDATE" in sql
        assert "RETURNING ID" in sql
        # The pre-refactor SELECT-then-INSERT pattern is gone:
        assert "SELECT ID FROM STATUSES WHERE NAME" not in sql


# ---------------------------------------------------------------------------
# The four public shims must route to the correct table
# ---------------------------------------------------------------------------


class TestPublicShimsRouteToCorrectTable:
    async def test_get_or_create_offer_type_routes_to_offer_types(self):
        connector, calls = _make_connector(fetchrow_returns=(1, True))
        await connector.get_or_create_offer_type("Guide Price")
        assert "INSERT INTO offer_types" in calls[0][0]

    async def test_get_or_create_property_type_routes_to_property_types(self):
        connector, calls = _make_connector(fetchrow_returns=(1, True))
        await connector.get_or_create_property_type("Terraced house")
        assert "INSERT INTO property_types" in calls[0][0]

    async def test_get_or_create_status_routes_to_statuses(self):
        connector, calls = _make_connector(fetchrow_returns=(1, True))
        await connector.get_or_create_status("SOLD STC")
        assert "INSERT INTO statuses" in calls[0][0]

    async def test_get_or_create_tenure_type_routes_to_tenure_types(self):
        connector, calls = _make_connector(fetchrow_returns=(1, True))
        await connector.get_or_create_tenure_type("Freehold")
        assert "INSERT INTO tenure_types" in calls[0][0]

    async def test_all_shims_return_none_on_empty_input(self):
        connector, calls = _make_connector(fetchrow_returns=(1, True))

        assert await connector.get_or_create_offer_type(None) is None
        assert await connector.get_or_create_offer_type("") is None
        assert await connector.get_or_create_property_type(None) is None
        assert await connector.get_or_create_status(None) is None
        assert await connector.get_or_create_tenure_type(None) is None

        assert calls == [], "Shims must short-circuit on None/empty"
