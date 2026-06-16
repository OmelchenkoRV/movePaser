"""
Unit tests for db.database.DatabaseConnector.get_or_create_address.

Focuses on the multi-step lookup ladder:
  1. exact display_address match
  2. exact (building, place_id) match
  3. single-canonical-row fallback when place_id IS NULL (cross-town guard)
  3b. NEW: coordinate-based dedup against an existing geocoded canonical row,
      so a fresh scrape with coords reuses the canonical address instead of
      inserting a stub the geocoder will later merge.
  4. INSERT a new row.

All tests use a mocked asyncpg pool/connection. The SQL dispatch maps each
expected query to a return value via substring fingerprints in the SQL text;
this is fragile to SQL rewrites but cheap and explicit, and the test fails
loudly with KeyError if the ladder calls a query we didn't anticipate.
"""
from contextlib import asynccontextmanager
import pytest
from unittest.mock import AsyncMock, MagicMock

from db.database import DatabaseConnector

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_connector(query_responses):
    """Build a DatabaseConnector whose pool returns a mock conn that
    dispatches fetchval/fetchrow by the substring fingerprint of each SQL."""

    fetchval_calls = []
    fetchrow_calls = []

    def _match(sql: str):
        for fingerprint, value in query_responses.items():
            if fingerprint in sql:
                return value
        raise KeyError(
            f"No fingerprint matched query:\n{sql}\n"
            f"Known fingerprints: {list(query_responses)}"
        )

    async def fetchval(sql, *args):
        fetchval_calls.append((sql, args))
        v = _match(sql)
        return v() if callable(v) else v

    async def fetchrow(sql, *args):
        fetchrow_calls.append((sql, args))
        v = _match(sql)
        return v() if callable(v) else v

    conn = MagicMock()
    conn.fetchval = AsyncMock(side_effect=fetchval)
    conn.fetchrow = AsyncMock(side_effect=fetchrow)

    @asynccontextmanager
    async def acquire():
        yield conn

    pool = MagicMock()
    pool.acquire = acquire

    connector = DatabaseConnector()
    connector.pool = pool
    return connector, fetchval_calls, fetchrow_calls


# Substring fingerprints distinguishing each SQL in the ladder. The values
# are unique enough to dispatch on without committing to exact whitespace.
F_DISPLAY = "WHERE display_address = $1"                  # step 1
F_BUILDING_PLACE = "IS NOT DISTINCT FROM"                 # step 2
F_SINGLE_CANONICAL = "p.name AS place_name"               # step 3
F_COORDS = "p.latitude  = $1"                             # step 3b
F_INSERT = "INSERT INTO addresses"                        # step 4


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestGetOrCreateAddressLadder:
    async def test_returns_none_when_no_data(self):
        """No building, no place_id -> nothing to do."""
        connector, *_ = _make_connector({})
        result = await connector.get_or_create_address()
        assert result is None

    async def test_step1_display_address_hit_short_circuits(self):
        """Step 1: exact display_address match wins; later steps don't run."""
        connector, fetchval_calls, fetchrow_calls = _make_connector({
            F_DISPLAY: 42,
        })
        result = await connector.get_or_create_address(
            building="High St",
            place_id=10,
            display_address="High St, Town, AB1 2CD",
        )
        assert result == 42
        # Only the display-address query should have fired.
        assert len(fetchval_calls) == 1
        assert F_DISPLAY in fetchval_calls[0][0]
        assert fetchrow_calls == []

    async def test_step2_building_place_match(self):
        """Step 2: (building, place_id) match wins when display_address misses."""
        connector, fetchval_calls, _ = _make_connector({
            F_DISPLAY: None,
            F_BUILDING_PLACE: 77,
        })
        result = await connector.get_or_create_address(
            building="High St",
            place_id=10,
            display_address="High St, Town, AB1 2CD",
        )
        assert result == 77
        assert len(fetchval_calls) == 2  # display, then building/place
        assert F_BUILDING_PLACE in fetchval_calls[1][0]

    async def test_step3_canonical_match_when_place_name_in_display(self):
        """Step 3: single canonical row + place name appears in display."""
        connector, _, _ = _make_connector({
            F_DISPLAY: None,
            F_BUILDING_PLACE: None,
            F_SINGLE_CANONICAL: {"id": 99, "place_name": "Stevenage"},
        })
        result = await connector.get_or_create_address(
            building="Lincoln Road",
            place_id=None,
            display_address="Lincoln Road, Stevenage, Hertfordshire, SG1 4PJ",
        )
        assert result == 99

    async def test_step3_skips_when_place_name_absent_from_display(self):
        """Step 3 must NOT merge across towns - Reading address must not pick
        up the Stevenage canonical row. This is the Lincoln Road regression
        guard."""
        connector, _, _ = _make_connector({
            F_DISPLAY: None,
            F_BUILDING_PLACE: None,
            F_SINGLE_CANONICAL: {"id": 99, "place_name": "Stevenage"},
            F_COORDS: None,                # step 3b skipped (no coords)
            F_INSERT: 123,                 # step 4 inserts new row
        })
        result = await connector.get_or_create_address(
            building="Lincoln Road",
            place_id=None,
            display_address="Lincoln Road, Reading, Berkshire, RG2",
        )
        assert result == 123  # NEW row, not the Stevenage one


class TestGetOrCreateAddressStep3bCoordinateDedup:
    """New step-3b coord-based dedup. The geocoder already runs the same
    logic post-hoc and merges the stub into the canonical row; doing it
    here eliminates the INSERT/DELETE/UPDATE churn for the common case."""

    async def test_step3b_reuses_canonical_at_same_coordinates(self):
        """Existing geocoded address at the same lat/lon -> reuse, no INSERT."""
        connector, fetchval_calls, _ = _make_connector({
            F_DISPLAY: None,
            F_BUILDING_PLACE: None,
            F_COORDS: 555,                 # canonical found by coords
            # F_INSERT intentionally absent: it must NOT be called
        })
        result = await connector.get_or_create_address(
            building="New Lane",
            place_id=12,
            display_address="New Lane, Town, XY1 2ZZ",
            coordinates={"latitude": 51.5074, "longitude": -0.1278},
        )
        assert result == 555
        # The coord SELECT ran, the INSERT did not.
        assert any(F_COORDS in sql for sql, _ in fetchval_calls)
        assert not any(F_INSERT in sql for sql, _ in fetchval_calls)

    async def test_step3b_skipped_when_coordinates_none(self):
        """No coords -> step 3b doesn't run, falls through to INSERT."""
        responses = {
            F_DISPLAY: None,
            F_BUILDING_PLACE: None,
            F_INSERT: 200,
        }
        connector, fetchval_calls, _ = _make_connector(responses)
        result = await connector.get_or_create_address(
            building="New Lane",
            place_id=12,
            display_address="New Lane, Town, XY1 2ZZ",
            coordinates=None,
        )
        assert result == 200
        # The coord SELECT must NOT have fired.
        assert not any(F_COORDS in sql for sql, _ in fetchval_calls)

    async def test_step3b_skipped_when_latitude_is_none(self):
        """Coords dict with NULL latitude (older snapshots) -> skip 3b safely."""
        responses = {
            F_DISPLAY: None,
            F_BUILDING_PLACE: None,
            F_INSERT: 201,
        }
        connector, fetchval_calls, _ = _make_connector(responses)
        result = await connector.get_or_create_address(
            building="New Lane",
            place_id=12,
            display_address="New Lane, Town, XY1 2ZZ",
            coordinates={"latitude": None, "longitude": None},
        )
        assert result == 201
        assert not any(F_COORDS in sql for sql, _ in fetchval_calls)

    async def test_step3b_does_not_run_when_step2_already_matched(self):
        """Cheap step 2 matches must short-circuit before the coord query."""
        connector, fetchval_calls, _ = _make_connector({
            F_DISPLAY: None,
            F_BUILDING_PLACE: 77,           # step 2 wins
        })
        result = await connector.get_or_create_address(
            building="New Lane",
            place_id=12,
            display_address="New Lane, Town, XY1 2ZZ",
            coordinates={"latitude": 51.5074, "longitude": -0.1278},
        )
        assert result == 77
        # Coord SELECT must NOT have run.
        assert not any(F_COORDS in sql for sql, _ in fetchval_calls)

    async def test_step3b_miss_falls_through_to_insert(self):
        """Coords given but no canonical at those coords -> step 4 INSERT."""
        connector, fetchval_calls, _ = _make_connector({
            F_DISPLAY: None,
            F_BUILDING_PLACE: None,
            F_COORDS: None,                # no canonical at this lat/lon
            F_INSERT: 300,
        })
        result = await connector.get_or_create_address(
            building="New Lane",
            place_id=12,
            display_address="New Lane, Town, XY1 2ZZ",
            coordinates={"latitude": 1.0, "longitude": 2.0},
        )
        assert result == 300
        # Both the coord SELECT and the INSERT must have fired, in that order.
        coord_idx = next(i for i, (sql, _) in enumerate(fetchval_calls) if F_COORDS in sql)
        insert_idx = next(i for i, (sql, _) in enumerate(fetchval_calls) if F_INSERT in sql)
        assert coord_idx < insert_idx

    async def test_step3b_passes_coordinates_to_query(self):
        """The latitude/longitude args must reach the SQL, otherwise the
        whole point of the dedup is moot."""
        connector, fetchval_calls, _ = _make_connector({
            F_DISPLAY: None,
            F_BUILDING_PLACE: None,
            F_COORDS: 999,
        })
        await connector.get_or_create_address(
            building="New Lane",
            place_id=12,
            display_address="New Lane, Town, XY1 2ZZ",
            coordinates={"latitude": 51.5074, "longitude": -0.1278},
        )
        coord_call = next(args for sql, args in fetchval_calls if F_COORDS in sql)
        assert coord_call == (51.5074, -0.1278)
