"""
Integration tests for v_listing_history (Alembic revision 026): each
snapshot with the period it was current.

listing_snapshots.created_at is timestamp with time zone in production
and timestamp without time zone in a database built by Alembic, so the
view's statement is also run on a temporary table of each type. The
first version of the revision passed here and failed on production.

Each test runs inside a transaction that is rolled back, so the shared
test database is left as it was.
"""
import importlib.util
from datetime import datetime, timedelta
from pathlib import Path

import asyncpg
import pytest

from db.config import DB_CONFIG

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.asyncio]

T0 = datetime(2026, 10, 1, 9, 0)
_REVISION = Path(__file__).resolve().parents[2] / "alembic" / "versions" / "026_add_v_listing_history.py"


def _view_sql():
    spec = importlib.util.spec_from_file_location("revision_026", _REVISION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.VIEW_SQL


@pytest.fixture
async def tx():
    conn = await asyncpg.connect(**DB_CONFIG)
    transaction = conn.transaction()
    await transaction.start()
    try:
        yield conn
    finally:
        await transaction.rollback()
        await conn.close()


@pytest.fixture(params=["timestamp", "timestamptz"])
async def history(tx, request):
    """A temporary snapshots table with created_at of each type, and the
    revision's view over it. Returns (connection, insert, view name)."""
    await tx.execute(f"""CREATE TEMP TABLE snap (id uuid, listing_id text, price bigint,
                                                 created_at {request.param}) ON COMMIT DROP""")
    await tx.execute(_view_sql().format(view="pg_temp.snap_history", snapshots="pg_temp.snap"))

    async def insert(listing_id, price, at):
        await tx.execute("INSERT INTO snap VALUES (gen_random_uuid(), $1, $2, $3::timestamp)",
                         listing_id, price, at)
    return tx, insert, "pg_temp.snap_history"


async def _as_of(conn, view, at):
    rows = await conn.fetch(
        f"""SELECT listing_id, price FROM {view}
            WHERE valid_during @> $1::timestamp::timestamptz ORDER BY listing_id""", at)
    return [(r["listing_id"], r["price"]) for r in rows]


async def test_each_snapshot_is_current_until_the_next(history):
    conn, insert, view = history
    for days, price in ((0, 400000), (10, 375000), (20, 350000)):
        await insert("H1", price, T0 + timedelta(days=days))

    rows = await conn.fetch(
        f"""SELECT price,
                   lower(valid_during) = created_at::timestamptz AS starts_at_own,
                   upper(valid_during) = lead(created_at::timestamptz) OVER (ORDER BY created_at) AS ends_at_next,
                   upper_inf(valid_during) AS open
            FROM {view} WHERE listing_id = 'H1' ORDER BY created_at""")

    assert [tuple(r) for r in rows] == [
        (400000, True, True, False),
        (375000, True, True, False),
        (350000, True, None, True),                 # the latest is open at the end
    ]


async def test_listings_as_they_stood_at_a_moment(history):
    conn, insert, view = history
    await insert("H1", 400000, T0)
    await insert("H1", 375000, T0 + timedelta(days=10))
    await insert("H2", 500000, T0 + timedelta(days=5))

    assert await _as_of(conn, view, T0 - timedelta(days=1)) == []                  # before the first scrape
    assert await _as_of(conn, view, T0 + timedelta(days=7)) == [("H1", 400000), ("H2", 500000)]
    assert await _as_of(conn, view, T0 + timedelta(days=10)) == [("H1", 375000), ("H2", 500000)]
    assert await _as_of(conn, view, T0 + timedelta(days=400)) == [("H1", 375000), ("H2", 500000)]


async def test_one_listing_never_has_two_current_snapshots(history):
    conn, insert, view = history
    for n, days in enumerate((0, 3, 3, 9)):                  # two snapshots at the same moment
        await insert("H3", 300000 + n, T0 + timedelta(days=days))

    overlaps = await conn.fetchval(
        f"""SELECT count(*) FROM {view} a JOIN {view} b ON a.listing_id = b.listing_id AND a.id < b.id
            WHERE a.valid_during && b.valid_during""")
    assert overlaps == 0
    for days in (0, 3, 5, 9, 30):
        assert len(await _as_of(conn, view, T0 + timedelta(days=days))) == 1


async def test_the_view_reads_listing_snapshots(tx):
    await tx.execute(
        """INSERT INTO listing_snapshots (id, listing_id, price, created_at)
           VALUES (gen_random_uuid(), 'HIST-1', 400000, $1)""", T0)
    row = await tx.fetchrow(
        "SELECT pg_typeof(valid_during)::text AS type, upper_inf(valid_during) AS open "
        "FROM v_listing_history WHERE listing_id = 'HIST-1'")
    assert (row["type"], row["open"]) == ("tstzrange", True)
