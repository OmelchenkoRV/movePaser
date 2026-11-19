"""
The watchlist repository and manage_watchlist.py commands against the test
database (FR-1.1 to FR-1.5, FR-1.8, FR-1.9).

The repositories commit their own transactions, so every row here uses a
test-only listing ID and the fixture deletes what it created.
"""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import asyncpg
import pytest

import manage_watchlist as cli
from db.config import DB_CONFIG
from db.repositories.watchlist import (
    ADDED, DEACTIVATE_STALE_WATCHES_SQL, REACTIVATED, UPDATED, WatchlistRepository,
)

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.asyncio]

IDS = [f"990000{n:02d}" for n in range(1, 13)]
BRANCH = "ITEST-WL-BRANCH"


@pytest.fixture
async def pool():
    pool = await asyncpg.create_pool(**DB_CONFIG, min_size=1, max_size=2)
    try:
        yield pool
    finally:
        async with pool.acquire() as conn:
            dwellings = [r["dwelling_id"] for r in await conn.fetch(
                "SELECT dwelling_id FROM listings WHERE listing_id = ANY($1::text[])", IDS)]
            await conn.execute("DELETE FROM watchlist WHERE dwelling_id = ANY($1::bigint[])", dwellings)
            await conn.execute("DELETE FROM listings WHERE listing_id = ANY($1::text[])", IDS)
            await conn.execute("DELETE FROM dwellings WHERE id = ANY($1::bigint[])", dwellings)
            await conn.execute("DELETE FROM listing_snapshots WHERE listing_id = ANY($1::text[])", IDS)
            await conn.execute("DELETE FROM listing_state WHERE listing_id = ANY($1::text[])", IDS)
            await conn.execute("DELETE FROM agents WHERE rightmove_branch_id = $1", BRANCH)
        await pool.close()


async def _house(pool, *listings, street="Test Road"):
    """A dwelling with pre-capture listings; each listing given as
    (listing_id, status_name or None, days_ago or None for no snapshot)."""
    async with pool.acquire() as conn:
        dwelling_id = await conn.fetchval("INSERT INTO dwellings (street) VALUES ($1) RETURNING id", street)
        for listing_id, status, days_ago in listings:
            await conn.execute(
                "INSERT INTO listings (listing_id, dwelling_id, pre_agent_capture) VALUES ($1, $2, true)",
                listing_id, dwelling_id)
            if days_ago is not None:
                status_id = None
                if status:
                    status_id = await conn.fetchval(
                        """INSERT INTO statuses (name) VALUES ($1)
                           ON CONFLICT (name) DO UPDATE SET name = EXCLUDED.name RETURNING id""", status)
                await conn.execute(
                    """INSERT INTO listing_snapshots (id, listing_id, price, status_id, created_at)
                       VALUES (gen_random_uuid(), $1, $2, $3, now() - make_interval(days => $4))""",
                    listing_id, None if status == "OFF THE MARKET" else 300000, status_id, days_ago)
    return dwelling_id


def _signal(**kw):
    base = dict(error=None, removed=False, branch_id=None, branch_name=None)
    base.update(kw)
    return SimpleNamespace(**base)


def _fetch(signal):
    calls = []

    async def fetch(listing_id):
        calls.append(listing_id)
        return signal
    fetch.calls = calls
    return fetch


async def test_add_update_remove_and_re_add(pool, capsys):
    dwelling_id = await _house(pool, (IDS[0], None, 1), (IDS[1], None, 2))
    repo = WatchlistRepository(pool)

    assert await cli.add_watch(pool, IDS[0], reason="Auction 2 Dec") == 0
    watch = await repo.get(dwelling_id)
    assert (watch["added_via_listing_id"], watch["reason"], watch["check_every"]) == (
        IDS[0], "Auction 2 Dec", timedelta(hours=8))

    # The house's other listing reaches the same watch; the original listing is kept.
    assert await repo.add(dwelling_id, IDS[1], None, timedelta(hours=4)) == UPDATED
    watch = await repo.get(dwelling_id)
    assert (watch["added_via_listing_id"], watch["reason"], watch["check_every"]) == (
        IDS[0], "Auction 2 Dec", timedelta(hours=4))

    assert await cli.remove_watch(pool, IDS[1]) == 0
    watch = await repo.get(dwelling_id)
    assert watch["active"] is False and watch["deactivated_at"] is not None

    assert await repo.add(dwelling_id, IDS[1]) == REACTIVATED
    watch = await repo.get(dwelling_id)
    assert (watch["active"], watch["deactivated_at"], watch["added_via_listing_id"]) == (True, None, IDS[1])
    assert "Watching house" in capsys.readouterr().out


async def test_hot_window_set_and_cleared(pool):
    dwelling_id = await _house(pool, (IDS[2], None, 1))
    repo = WatchlistRepository(pool)
    assert await repo.add(dwelling_id, IDS[2]) == ADDED
    until = datetime.now(timezone.utc) + timedelta(days=2)

    assert await cli.set_hot(pool, IDS[2], until) == 0
    assert abs((await repo.get(dwelling_id))["hot_until"] - until) < timedelta(seconds=1)
    assert await cli.set_hot(pool, IDS[2], None) == 0
    assert (await repo.get(dwelling_id))["hot_until"] is None


async def test_commands_on_unwatched_listing_fail(pool):
    await _house(pool, (IDS[3], None, 1))
    assert await cli.remove_watch(pool, IDS[3]) == 1
    assert await cli.set_hot(pool, IDS[3], None) == 1


async def test_list_shows_listings_agents_prices_and_statuses(pool):
    dwelling_id = await _house(pool, (IDS[4], "SOLD STC", 1), (IDS[5], "OFF THE MARKET", 30))
    async with pool.acquire() as conn:
        agent_id = await conn.fetchval(
            "INSERT INTO agents (rightmove_branch_id, name) VALUES ($1, 'Test Agents') RETURNING id", BRANCH)
        await conn.execute("UPDATE listings SET agent_id = $1 WHERE listing_id = $2", agent_id, IDS[4])
    await WatchlistRepository(pool).add(dwelling_id, IDS[4], "Test reason")

    watch = next(w for w in await WatchlistRepository(pool).list() if w["dwelling_id"] == dwelling_id)

    assert watch["live_listings"] == 1
    assert [(x["listing_id"], x["agent"], x["price"], x["status"]) for x in watch["listings"]] == [
        (IDS[4], "Test Agents", 300000, "SOLD STC"),
        (IDS[5], None, None, "OFF THE MARKET"),
    ]


async def test_fr15_never_scraped_listing_is_fetched_queued_and_watched(pool):
    # A test-only branch ID, so the fixture can delete the agent row.
    fetch = _fetch(_signal(branch_id=BRANCH, branch_name="Parkers, Woodley"))

    assert await cli.add_watch(pool, IDS[6], reason="New", fetch=fetch) == 0

    assert fetch.calls == [IDS[6]]
    async with pool.acquire() as conn:
        state = await conn.fetchrow("SELECT scrape_status, url FROM listing_state WHERE listing_id = $1", IDS[6])
        listing = await conn.fetchrow(
            """SELECT l.dwelling_id, a.rightmove_branch_id, a.name FROM listings l
               JOIN agents a ON a.id = l.agent_id WHERE l.listing_id = $1""", IDS[6])
    assert (state["scrape_status"], state["url"]) == ("idle", f"https://www.rightmove.co.uk/properties/{IDS[6]}")
    assert (listing["rightmove_branch_id"], listing["name"]) == (BRANCH, "Parkers, Woodley")
    assert (await WatchlistRepository(pool).get(listing["dwelling_id"]))["active"] is True


@pytest.mark.parametrize("signal, says", [
    (_signal(error="HTTP 503"), "could not fetch listing"),
    (_signal(removed=True, http_status=404), "was not found on Rightmove"),   # an ID Rightmove does not know
    (_signal(removed=True, http_status=200), "has been removed from Rightmove"),
    (_signal(), "no agent found"),                                            # page read, but no agent on it
])
async def test_fr15_add_is_refused_when_the_fetch_fails(pool, signal, says, capsys):
    fetch = _fetch(signal)

    assert await cli.add_watch(pool, IDS[7], fetch=fetch) == 1
    assert says in capsys.readouterr().out

    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM listings WHERE listing_id = $1", IDS[7]) == 0
        assert await conn.fetchval("SELECT count(*) FROM listing_state WHERE listing_id = $1", IDS[7]) == 0


async def test_fr19_stale_watches_are_deactivated_and_others_kept(pool):
    stale = await _house(pool, (IDS[8], "OFF THE MARKET", 120), (IDS[9], "OFF THE MARKET", 95))
    recent = await _house(pool, (IDS[10], "OFF THE MARKET", 30))
    not_scraped_yet = await _house(pool, (IDS[11], None, None))
    repo = WatchlistRepository(pool)
    for dwelling_id, listing_id in ((stale, IDS[8]), (recent, IDS[10]), (not_scraped_yet, IDS[11])):
        await repo.add(dwelling_id, listing_id)

    async with pool.acquire() as conn:
        await conn.execute(DEACTIVATE_STALE_WATCHES_SQL, 90)

    assert (await repo.get(stale))["active"] is False
    assert (await repo.get(stale))["deactivated_at"] is not None
    assert (await repo.get(recent))["active"] is True
    assert (await repo.get(not_scraped_yet))["active"] is True
