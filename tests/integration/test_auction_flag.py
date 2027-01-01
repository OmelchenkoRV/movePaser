"""
The auction flag against the test database (FR-3.8, FR-3.9, AC-40):
DatabaseConnector.insert_property() fills the flag into a snapshot that
has none instead of writing a new one, writes a snapshot when a known
flag turns, and v_dwelling_latest lists it with the house's listings.

insert_property() commits its own transactions, so the rows use a
test-only listing ID and the fixture deletes them.
"""
import importlib.util
import json
from pathlib import Path

import pytest

from db.database import DatabaseConnector
from utils.auction_text import PATTERN, says_auction

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.asyncio]

LISTING = "99030001"


@pytest.fixture
async def db():
    connector = DatabaseConnector()
    await connector.connect()
    try:
        yield connector
    finally:
        async with connector.pool.acquire() as conn:
            dwellings = [r["dwelling_id"] for r in await conn.fetch(
                "SELECT dwelling_id FROM listings WHERE listing_id = $1", LISTING)]
            await conn.execute("DELETE FROM watchlist WHERE dwelling_id = ANY($1::bigint[])", dwellings)
            await conn.execute("DELETE FROM listings WHERE listing_id = $1", LISTING)
            await conn.execute("DELETE FROM dwellings WHERE id = ANY($1::bigint[])", dwellings)
            await conn.execute("DELETE FROM listing_snapshots WHERE listing_id = $1", LISTING)
        await connector.disconnect()


def _scraped(is_auction, price=275000):
    return {
        "listing_id": LISTING, "price": price, "price_qualifier": "Guide Price",
        "status": None, "status_extraction_failed": False, "property_type": "Terraced",
        "description": "A two bedroom terraced house.", "reduced_on": None,
        "coordinates": {}, "address_parts": {}, "full_address": None,
        "is_auction": is_auction,
    }


async def _snapshots(db):
    async with db.pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT is_auction FROM listing_snapshots WHERE listing_id = $1 ORDER BY created_at", LISTING)
    return [r["is_auction"] for r in rows]


async def test_ac40_the_first_flag_fills_the_snapshot_and_a_turn_writes_one(db):
    # A listing scraped before the flag existed.
    assert await db.insert_property(_scraped(None)) == (True, "inserted")
    assert await _snapshots(db) == [None]

    # The first scrape that reads the flag: no new snapshot, the flag filled in.
    assert await db.insert_property(_scraped(True)) == (True, "skipped")
    assert await _snapshots(db) == [True]

    # The same flag, or a page that does not say: nothing.
    assert await db.insert_property(_scraped(True)) == (True, "skipped")
    assert await db.insert_property(_scraped(None)) == (True, "skipped")
    assert await _snapshots(db) == [True]

    # The flag turns: a new snapshot.
    assert await db.insert_property(_scraped(False)) == (True, "inserted")
    assert await _snapshots(db) == [True, False]


async def test_a_new_snapshot_for_another_change_carries_the_flag(db):
    assert await db.insert_property(_scraped(None)) == (True, "inserted")
    assert await db.insert_property(_scraped(True, price=265000)) == (True, "inserted")
    assert await _snapshots(db) == [None, True]


async def test_the_latest_snapshot_and_the_house_carry_the_flag(db):
    await db.insert_property(_scraped(True))
    latest = await db.get_latest_snapshot(LISTING)
    assert latest["is_auction"] is True            # inherited by a removal snapshot

    async with db.pool.acquire() as conn:
        dwelling_id = await conn.fetchval("INSERT INTO dwellings (street) VALUES ('Auction Test Road') RETURNING id")
        await conn.execute(
            "INSERT INTO listings (listing_id, dwelling_id, pre_agent_capture) VALUES ($1, $2, true)",
            LISTING, dwelling_id)
        listings = await conn.fetchval(
            "SELECT listings FROM v_dwelling_latest WHERE dwelling_id = $1", dwelling_id)
        history = await conn.fetchval(
            "SELECT is_auction FROM v_listing_history WHERE listing_id = $1 AND upper_inf(valid_during)", LISTING)

    assert [(x["listing_id"], x["is_auction"]) for x in json.loads(listings)] == [(LISTING, True)]
    assert history is True


async def test_the_clis_name_an_auction_listing(db, capsys):
    import manage_dwellings
    import manage_watchlist
    from db.repositories.watchlist import WatchlistRepository

    await db.insert_property(_scraped(True))
    async with db.pool.acquire() as conn:
        dwelling_id = await conn.fetchval("INSERT INTO dwellings (street) VALUES ('Auction Test Road') RETURNING id")
        await conn.execute(
            "INSERT INTO listings (listing_id, dwelling_id, pre_agent_capture) VALUES ($1, $2, true)",
            LISTING, dwelling_id)
    await WatchlistRepository(db.pool).add(dwelling_id, LISTING, "Auction test")

    await manage_watchlist.list_watches(db.pool, False)
    await manage_dwellings.show(db.pool, LISTING)
    lines = [line for line in capsys.readouterr().out.splitlines() if line.strip().startswith(LISTING)]

    assert len(lines) == 2                             # the watchlist line, then the house's
    assert all(line.rstrip().endswith("auction") for line in lines)


async def test_ac40_a_push_event_carries_the_flag_and_its_turn(db):
    from db.repositories.watchlist import WatchlistRepository
    from workers.push.content import build_push

    await db.insert_property(_scraped(False))
    async with db.pool.acquire() as conn:
        dwelling_id = await conn.fetchval("INSERT INTO dwellings (street) VALUES ('Auction Test Road') RETURNING id")
        await conn.execute(
            "INSERT INTO listings (listing_id, dwelling_id, pre_agent_capture) VALUES ($1, $2, true)",
            LISTING, dwelling_id)
    watchlist = WatchlistRepository(db.pool)
    await watchlist.add(dwelling_id, LISTING, "Auction test")

    assert await db.insert_property(_scraped(True)) == (True, "inserted")       # the listing goes to auction
    events = [e for e in await watchlist.new_snapshot_events(7) if e["listing_id"] == LISTING]

    assert [(e["is_auction"], e["previous_is_auction"]) for e in events] == [(True, False)]
    assert [x["is_auction"] for x in events[0]["house_listings"]] == [True]
    assert build_push(events[0]).title == "Watchlist: Auction Test Road, now for sale by auction"


@pytest.mark.parametrize("description, auction", [
    ("The PropertyBeing Sold by Purplebricks Modern AuctionThis home", True),
    ("Key FeaturesLot 147 for saleTo view", True),
    ("For Sale via\nauction on 21st December", True),
    ("Auctioneer\u2019s Comments", True),
    ("The house was sold at auction in 2019", False),
    ("A lot of house for sale", False),
])
async def test_fr310_alembic_068_marks_the_lots_says_auction_finds(db, description, auction):
    path = Path(__file__).parents[2] / "alembic" / "versions" / "068_mark_auctions_by_description.py"
    spec = importlib.util.spec_from_file_location("rev068", path)
    revision = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(revision)
    assert revision.PATTERN == PATTERN.replace(r"\b", r"\y")

    await db.insert_property({**_scraped(False), "description": description})
    async with db.pool.acquire() as conn:
        await conn.execute(revision.MARK.replace(":pattern", "$1"), revision.PATTERN)
    assert await _snapshots(db) == [auction]
    assert says_auction(description) is auction
    # The next scrape reads the same, so nothing has changed.
    assert await db.insert_property({**_scraped(auction), "description": description}) == (True, "skipped")
