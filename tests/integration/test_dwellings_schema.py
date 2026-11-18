"""
Integration tests for Alembic revision 021: dwellings, agents, listings
and v_dwelling_latest.

Each test runs inside a transaction that is rolled back, so the shared
test database is left as it was.
"""
import json
from datetime import datetime, timedelta

import asyncpg
import pytest

from db.config import DB_CONFIG

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.asyncio]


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


async def _status_id(conn, name):
    return await conn.fetchval(
        """INSERT INTO statuses (name) VALUES ($1)
           ON CONFLICT (name) DO UPDATE SET name = EXCLUDED.name
           RETURNING id""",
        name,
    )


async def _dwelling(conn, street="Test Street"):
    return await conn.fetchval(
        "INSERT INTO dwellings (street) VALUES ($1) RETURNING id", street
    )


async def _agent(conn, branch_id, name):
    return await conn.fetchval(
        "INSERT INTO agents (rightmove_branch_id, name) VALUES ($1, $2) RETURNING id",
        branch_id, name,
    )


async def _snapshot(conn, listing_id, price, status_id, at):
    await conn.execute(
        """INSERT INTO listing_snapshots (id, listing_id, price, status_id, created_at)
           VALUES (gen_random_uuid(), $1, $2, $3, $4)""",
        listing_id, price, status_id, at,
    )


async def test_legacy_snapshot_columns_are_gone(tx):
    columns = {
        r["column_name"] for r in await tx.fetch(
            """SELECT column_name FROM information_schema.columns
               WHERE table_schema = current_schema() AND table_name = 'listing_snapshots'"""
        )
    }
    assert not columns & {"address_line1", "locality", "full_address", "url"}
    # v_listing_latest was recreated and still reads the table.
    assert await tx.fetchval("SELECT count(*) FROM v_listing_latest") is not None


async def test_ac27_listing_without_agent_or_pre_capture_mark_is_rejected(tx):
    dwelling_id = await _dwelling(tx)
    with pytest.raises(asyncpg.CheckViolationError):
        async with tx.transaction():
            await tx.execute(
                "INSERT INTO listings (listing_id, dwelling_id) VALUES ('AC27-NEW', $1)",
                dwelling_id,
            )


async def test_ac27_pre_capture_rows_keep_an_empty_agent_and_can_be_updated(tx):
    dwelling_id = await _dwelling(tx)
    await tx.execute(
        """INSERT INTO listings (listing_id, dwelling_id, pre_agent_capture)
           VALUES ('AC27-OLD', $1, true)""",
        dwelling_id,
    )
    await tx.execute("UPDATE listings SET check_errors = 2 WHERE listing_id = 'AC27-OLD'")
    agent_id = await _agent(tx, "AC27-BRANCH", "Test Agents, Testtown")
    await tx.execute("UPDATE listings SET agent_id = $1 WHERE listing_id = 'AC27-OLD'", agent_id)

    row = await tx.fetchrow("SELECT agent_id, check_errors FROM listings WHERE listing_id = 'AC27-OLD'")
    assert (row["agent_id"], row["check_errors"]) == (agent_id, 2)


async def test_listing_with_agent_is_accepted(tx):
    dwelling_id = await _dwelling(tx)
    agent_id = await _agent(tx, "NEW-BRANCH", "New Agents")
    await tx.execute(
        "INSERT INTO listings (listing_id, dwelling_id, agent_id) VALUES ('WITH-AGENT', $1, $2)",
        dwelling_id, agent_id,
    )
    assert await tx.fetchval("SELECT pre_agent_capture FROM listings WHERE listing_id = 'WITH-AGENT'") is False


async def test_agents_are_unique_per_branch(tx):
    await _agent(tx, "DUP-BRANCH", "One")
    with pytest.raises(asyncpg.UniqueViolationError):
        async with tx.transaction():
            await _agent(tx, "DUP-BRANCH", "Two")


async def test_v_dwelling_latest_picks_the_representative_listing(tx):
    """Live before off the market, agreed sale before available, then the
    lowest price; one row per dwelling with the live count and every
    listing's agent."""
    now = datetime.now()
    available = await _status_id(tx, "AVAILABLE-TEST")
    sold_stc = await _status_id(tx, "SOLD STC")
    off_market = await _status_id(tx, "OFF THE MARKET")
    dwelling_id = await _dwelling(tx, "Representative Road")
    agent_a = await _agent(tx, "REP-A", "Agent A")
    agent_b = await _agent(tx, "REP-B", "Agent B")
    for listing_id, agent_id in (("REP-OFF", agent_a), ("REP-AVAIL", agent_a), ("REP-SOLD", agent_b)):
        await tx.execute(
            "INSERT INTO listings (listing_id, dwelling_id, agent_id) VALUES ($1, $2, $3)",
            listing_id, dwelling_id, agent_id,
        )
    await _snapshot(tx, "REP-OFF", 250000, off_market, now - timedelta(days=1))     # cheapest, but gone
    await _snapshot(tx, "REP-AVAIL", 300000, available, now - timedelta(days=2))
    await _snapshot(tx, "REP-SOLD", 350000, sold_stc, now - timedelta(days=3))      # agreed sale wins

    rows = await tx.fetch("SELECT * FROM v_dwelling_latest WHERE dwelling_id = $1", dwelling_id)

    assert len(rows) == 1
    row = rows[0]
    assert row["listing_id"] == "REP-SOLD"
    assert row["agent_name"] == "Agent B"
    assert row["live_listings"] == 2
    assert row["listing_count"] == 3
    assert list(row["listing_ids"]) == ["REP-SOLD", "REP-AVAIL", "REP-OFF"]
    listings = json.loads(row["listings"])
    assert [(x["listing_id"], x["agent"], x["live"]) for x in listings] == [
        ("REP-SOLD", "Agent B", True),
        ("REP-AVAIL", "Agent A", True),
        ("REP-OFF", "Agent A", False),
    ]


async def test_v_dwelling_latest_lowest_price_then_newest_snapshot(tx):
    now = datetime.now()
    available = await _status_id(tx, "AVAILABLE-TEST")
    dwelling_id = await _dwelling(tx, "Price Road")
    for listing_id in ("PRICE-HIGH", "PRICE-LOW-OLD", "PRICE-LOW-NEW"):
        await tx.execute(
            """INSERT INTO listings (listing_id, dwelling_id, pre_agent_capture)
               VALUES ($1, $2, true)""",
            listing_id, dwelling_id,
        )
    await _snapshot(tx, "PRICE-HIGH", 400000, available, now)
    await _snapshot(tx, "PRICE-LOW-OLD", 300000, available, now - timedelta(days=5))
    await _snapshot(tx, "PRICE-LOW-NEW", 300000, available, now - timedelta(days=1))

    row = await tx.fetchrow("SELECT listing_id, agent_name FROM v_dwelling_latest WHERE dwelling_id = $1", dwelling_id)

    assert row["listing_id"] == "PRICE-LOW-NEW"
    assert row["agent_name"] is None   # pre-capture listings have no agent yet


async def test_merged_dwelling_has_no_row(tx):
    older = await _dwelling(tx, "Merge Road")
    newer = await _dwelling(tx, "Merge Road")
    await tx.execute(
        "INSERT INTO listings (listing_id, dwelling_id, pre_agent_capture) VALUES ('MERGED-1', $1, true)",
        newer,
    )
    await tx.execute("UPDATE listings SET dwelling_id = $1 WHERE dwelling_id = $2", older, newer)
    await tx.execute("UPDATE dwellings SET merged_into = $1 WHERE id = $2", older, newer)

    ids = [r["dwelling_id"] for r in await tx.fetch(
        "SELECT dwelling_id FROM v_dwelling_latest WHERE dwelling_id IN ($1, $2)", older, newer
    )]
    assert ids == [older]
