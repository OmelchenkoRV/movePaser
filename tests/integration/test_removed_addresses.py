"""
Revision 039 against the test database: an OFF THE MARKET snapshot
written without an address, before 20 June 2026, takes the address of the
listing's latest earlier snapshot that has one.

The repair runs over the whole table, so it runs inside a transaction that
is rolled back, with test-only listing IDs, addresses and statuses; the
other rows of the test database keep their addresses.
"""
import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path

import asyncpg
import pytest

from db.config import DB_CONFIG

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.asyncio]

PREFIX = "99039"
REVISION = Path(__file__).resolve().parents[2] / "alembic" / "versions" / "039_repair_removed_listing_addresses.py"


def _revision():
    spec = importlib.util.spec_from_file_location("revision_039", REVISION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
async def conn():
    conn = await asyncpg.connect(**DB_CONFIG)
    tr = conn.transaction()
    await tr.start()
    try:
        yield conn
    finally:
        await tr.rollback()
        await conn.close()


async def _status(conn, name):
    return await conn.fetchval(
        """INSERT INTO statuses (name) VALUES ($1)
           ON CONFLICT (name) DO UPDATE SET name = EXCLUDED.name RETURNING id""", name)


async def _address(conn, street):
    return await conn.fetchval(
        "INSERT INTO addresses (building, display_address) VALUES ($1, $1 || ', Itest Town ' || $2) RETURNING id",
        street, PREFIX)


async def _snapshot(conn, listing, days_ago, status_id, address_id):
    created = datetime.now(timezone.utc) - timedelta(days=days_ago)
    return await conn.fetchval(
        """INSERT INTO listing_snapshots (listing_id, status_id, address_id, price, created_at)
           VALUES ($1, $2, $3, 350000, $4) RETURNING id""",
        listing, status_id, address_id, created.replace(tzinfo=None))


async def test_a_removed_listing_takes_the_address_it_had_before(conn):
    removed, sold, available = [await _status(conn, s) for s in ("OFF THE MARKET", "SOLD STC", "FOR SALE")]
    first, second, third, again = [await _address(conn, f"Itest {n} Road") for n in ("Heron", "Kite", "Wren", "Swan")]

    rows = {}
    # One address before it was removed.
    rows["took_it"] = await _snapshot(conn, PREFIX + "01", 3, sold, first)
    rows["removed"] = await _snapshot(conn, PREFIX + "01", 1, removed, None)
    # The address changed once: the latest before the removal counts.
    await _snapshot(conn, PREFIX + "02", 5, available, first)
    await _snapshot(conn, PREFIX + "02", 3, available, second)
    rows["latest_before"] = await _snapshot(conn, PREFIX + "02", 1, removed, None)
    # Relisted after the removal with another address: the earlier one counts.
    await _snapshot(conn, PREFIX + "03", 4, available, third)
    rows["not_later"] = await _snapshot(conn, PREFIX + "03", 2, removed, None)
    await _snapshot(conn, PREFIX + "03", 0, available, again)
    # Removed twice in a row: both records take the address.
    await _snapshot(conn, PREFIX + "04", 6, available, first)
    rows["twice_1"] = await _snapshot(conn, PREFIX + "04", 4, removed, None)
    rows["twice_2"] = await _snapshot(conn, PREFIX + "04", 2, removed, None)
    # Left alone: first seen already removed, a live snapshot without an
    # address, and a removal that kept its address.
    rows["first_seen_removed"] = await _snapshot(conn, PREFIX + "05", 1, removed, None)
    await _snapshot(conn, PREFIX + "06", 3, available, first)
    rows["live_without"] = await _snapshot(conn, PREFIX + "06", 1, available, None)
    await _snapshot(conn, PREFIX + "07", 3, available, first)
    rows["kept"] = await _snapshot(conn, PREFIX + "07", 1, removed, second)

    await conn.execute(_revision().REPAIR_SQL)

    found = {r["id"]: r["address_id"] for r in await conn.fetch(
        "SELECT id, address_id FROM listing_snapshots WHERE id = ANY($1::uuid[])", list(rows.values()))}
    got = {name: found[snapshot_id] for name, snapshot_id in rows.items()}
    assert got == {
        "took_it": first, "removed": first, "latest_before": second, "not_later": third,
        "twice_1": first, "twice_2": first,
        "first_seen_removed": None, "live_without": None, "kept": second,
    }
    latest = await conn.fetchval("SELECT address_id FROM v_listing_latest WHERE listing_id = $1", PREFIX + "01")
    assert latest == first


async def test_the_repair_is_idempotent(conn):
    removed = await _status(conn, "OFF THE MARKET")
    available = await _status(conn, "FOR SALE")
    address = await _address(conn, "Itest Heron Road")
    await _snapshot(conn, PREFIX + "11", 3, available, address)
    await _snapshot(conn, PREFIX + "11", 1, removed, None)
    revision = _revision()
    assert await conn.execute(revision.REPAIR_SQL) != "UPDATE 0"
    assert await conn.execute(revision.REPAIR_SQL) == "UPDATE 0"           # a second run finds nothing to do
