"""
Integration tests for v_listing_history (Alembic revision 026): each
snapshot with the period it was current.

Each test runs inside a transaction that is rolled back, so the shared
test database is left as it was.
"""
from datetime import datetime, timedelta

import asyncpg
import pytest

from db.config import DB_CONFIG

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.asyncio]

T0 = datetime(2026, 10, 1, 9, 0)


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


async def _snapshot(conn, listing_id, price, at):
    await conn.execute(
        """INSERT INTO listing_snapshots (id, listing_id, price, created_at)
           VALUES (gen_random_uuid(), $1, $2, $3)""",
        listing_id, price, at,
    )


async def _as_of(conn, at):
    rows = await conn.fetch(
        """SELECT listing_id, price FROM v_listing_history
           WHERE listing_id LIKE 'HIST-%' AND valid_during @> $1::timestamp
           ORDER BY listing_id""",
        at,
    )
    return [(r["listing_id"], r["price"]) for r in rows]


async def test_each_snapshot_is_current_until_the_next(tx):
    await _snapshot(tx, "HIST-1", 400000, T0)
    await _snapshot(tx, "HIST-1", 375000, T0 + timedelta(days=10))
    await _snapshot(tx, "HIST-1", 350000, T0 + timedelta(days=20))

    rows = await tx.fetch(
        """SELECT price, lower(valid_during) AS from_, upper(valid_during) AS to_
           FROM v_listing_history WHERE listing_id = 'HIST-1' ORDER BY created_at""")

    assert [(r["price"], r["from_"], r["to_"]) for r in rows] == [
        (400000, T0, T0 + timedelta(days=10)),
        (375000, T0 + timedelta(days=10), T0 + timedelta(days=20)),
        (350000, T0 + timedelta(days=20), None),            # the latest is open at the end
    ]


async def test_listings_as_they_stood_at_a_moment(tx):
    await _snapshot(tx, "HIST-1", 400000, T0)
    await _snapshot(tx, "HIST-1", 375000, T0 + timedelta(days=10))
    await _snapshot(tx, "HIST-2", 500000, T0 + timedelta(days=5))

    assert await _as_of(tx, T0 - timedelta(days=1)) == []                       # before the first scrape
    assert await _as_of(tx, T0 + timedelta(days=7)) == [("HIST-1", 400000), ("HIST-2", 500000)]
    assert await _as_of(tx, T0 + timedelta(days=10)) == [("HIST-1", 375000), ("HIST-2", 500000)]
    assert await _as_of(tx, T0 + timedelta(days=400)) == [("HIST-1", 375000), ("HIST-2", 500000)]


async def test_one_listing_never_has_two_current_snapshots(tx):
    for n, days in enumerate((0, 3, 3, 9)):                  # two snapshots at the same moment
        await _snapshot(tx, "HIST-3", 300000 + n, T0 + timedelta(days=days))

    overlaps = await tx.fetchval(
        """SELECT count(*) FROM v_listing_history a
           JOIN v_listing_history b ON a.listing_id = b.listing_id AND a.id < b.id
           WHERE a.listing_id = 'HIST-3' AND a.valid_during && b.valid_during""")
    assert overlaps == 0
    for days in (0, 3, 5, 9, 30):
        assert len(await _as_of(tx, T0 + timedelta(days=days))) == 1
