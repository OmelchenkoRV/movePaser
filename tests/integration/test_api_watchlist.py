"""
The watchlist routes against the test database (FR-10.2, AC-37): the API
writes what manage_watchlist.py writes, and a request without the token
writes nothing.

The commands commit their own transactions, so every row here uses a
test-only listing ID and the fixture deletes what it created.
"""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import asyncpg
import httpx
import pytest

import manage_watchlist as cli
from api import watchlist as routes
from api.app import create_app
from api.settings import ApiSettings
from db.config import DB_CONFIG
from db.repositories.watchlist import WatchlistRepository

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.asyncio]

IDS = [f"990100{n:02d}" for n in range(1, 10)]
BRANCH = "ITEST-API-BRANCH"
TOKEN = "k" * 64
AUTH = {"Authorization": f"Bearer {TOKEN}"}


class Fetch:
    """The light fetch of a never-scraped listing, recorded."""

    def __init__(self, **signal):
        self.signal = SimpleNamespace(**{**dict(error=None, removed=False, branch_id=None, branch_name=None), **signal})
        self.calls = []

    async def __call__(self, listing_id):
        self.calls.append(listing_id)
        return self.signal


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


@pytest.fixture
def fetch():
    return Fetch(branch_id=BRANCH, branch_name="Parkers, Woodley")


@pytest.fixture
async def api(pool, fetch):
    app = create_app(ApiSettings(token=TOKEN))
    app.dependency_overrides[routes.get_fetch] = lambda: fetch
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app, client=("203.0.113.5", 50000))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield client


async def _house(pool, listing_id, street="Api Test Road"):
    """A dwelling with one pre-capture listing and a snapshot."""
    async with pool.acquire() as conn:
        dwelling_id = await conn.fetchval("INSERT INTO dwellings (street) VALUES ($1) RETURNING id", street)
        await conn.execute(
            "INSERT INTO listings (listing_id, dwelling_id, pre_agent_capture) VALUES ($1, $2, true)",
            listing_id, dwelling_id)
        await conn.execute(
            """INSERT INTO listing_snapshots (id, listing_id, price, created_at)
               VALUES (gen_random_uuid(), $1, 300000, now() - interval '1 day')""", listing_id)
    return dwelling_id


def _same_rule_fields(watch):
    """A watch without what names the house or the moment it was added."""
    return {k: v for k, v in watch.items() if k not in ("dwelling_id", "added_via_listing_id", "added_at")}


async def _rows(pool, listing_id):
    async with pool.acquire() as conn:
        return (await conn.fetchval("SELECT count(*) FROM listings WHERE listing_id = $1", listing_id),
                await conn.fetchval("SELECT count(*) FROM listing_state WHERE listing_id = $1", listing_id))


async def test_ac37_with_the_token_the_house_is_watched_as_the_cli_would(api, pool):
    via_api, via_cli = await _house(pool, IDS[0]), await _house(pool, IDS[1])
    request = {"listing_id": IDS[0], "reason": "Auction 2 Dec"}
    repo = WatchlistRepository(pool)

    r = await api.post("/api/watchlist", json=request, headers=AUTH)
    assert await cli.add_watch(pool, IDS[1], reason="Auction 2 Dec") == 0

    assert (r.status_code, r.json()["outcome"]) == (201, "added")
    by_api, by_cli = await repo.get(via_api), await repo.get(via_cli)
    assert (by_api["added_via_listing_id"], by_cli["added_via_listing_id"]) == (IDS[0], IDS[1])
    assert _same_rule_fields(by_api) == _same_rule_fields(by_cli) == {
        "reason": "Auction 2 Dec", "check_every": timedelta(hours=8), "hot_until": None,
        "active": True, "deactivated_at": None,
    }
    house = r.json()["house"]
    assert (house["dwelling_id"], house["address"], house["check_every"]) == (via_api, "Api Test Road", "8h")
    assert [x["listing_id"] for x in house["listings"]] == [IDS[0]]

    # AC-37: then the same request without the token is refused and changes nothing.
    before = await repo.get(via_api)
    refused = await api.post("/api/watchlist", json=request)
    changed = await api.post("/api/watchlist", json={**request, "reason": "Changed", "every": "2h"})
    assert (refused.status_code, changed.status_code) == (401, 401)
    assert await repo.get(via_api) == before


async def test_without_the_token_a_new_listing_is_neither_fetched_nor_written(api, pool, fetch):
    r = await api.post("/api/watchlist", json={"listing_id": IDS[2], "reason": "New"})
    assert r.status_code == 401
    assert fetch.calls == []
    assert await _rows(pool, IDS[2]) == (0, 0)


async def test_a_never_scraped_listing_is_fetched_queued_and_watched(api, pool, fetch):
    r = await api.post("/api/watchlist", json={"listing_id": IDS[3], "every": "4h"}, headers=AUTH)

    assert r.status_code == 201
    assert r.json()["first_sight"] == {"agent": "Parkers, Woodley", "queued": True}
    assert fetch.calls == [IDS[3]]
    async with pool.acquire() as conn:
        state = await conn.fetchval("SELECT scrape_status FROM listing_state WHERE listing_id = $1", IDS[3])
    assert state == "idle"
    assert r.json()["house"]["check_every"] == "4h"


@pytest.mark.parametrize("signal, status, outcome", [
    (dict(error="HTTP 503"), 502, "fetch_failed"),
    (dict(removed=True, http_status=404), 422, "listing_not_found"),     # an ID Rightmove does not know
    (dict(removed=True, http_status=410), 422, "listing_not_found"),
    (dict(removed=True, http_status=200), 422, "listing_removed"),       # the page with the removal banner
    (dict(), 422, "no_agent"),
])
async def test_a_failed_fetch_refuses_the_add_and_writes_nothing(api, pool, fetch, signal, status, outcome):
    fetch.signal = SimpleNamespace(**{**dict(error=None, removed=False, branch_id=None, branch_name=None), **signal})
    r = await api.post("/api/watchlist", json={"listing_id": IDS[4]}, headers=AUTH)
    assert (r.status_code, r.json()["outcome"]) == (status, outcome)
    assert await _rows(pool, IDS[4]) == (0, 0)


async def test_interval_hot_window_list_and_remove(api, pool):
    dwelling_id = await _house(pool, IDS[5])
    repo = WatchlistRepository(pool)
    assert (await api.post("/api/watchlist", json={"listing_id": IDS[5]}, headers=AUTH)).status_code == 201

    r = await api.patch(f"/api/watchlist/{IDS[5]}", json={"every": "2d"}, headers=AUTH)
    assert (r.status_code, r.json()["house"]["check_every"]) == (200, "2d")
    assert (await repo.get(dwelling_id))["check_every"] == timedelta(days=2)

    r = await api.put(f"/api/watchlist/{IDS[5]}/hot", json={"until": "48h"}, headers=AUTH)
    hot_until = (await repo.get(dwelling_id))["hot_until"]
    assert (r.status_code, r.json()["house"]["hot"]) == (200, True)
    assert abs(hot_until - (datetime.now(timezone.utc) + timedelta(hours=48))) < timedelta(seconds=30)

    listed = await api.get("/api/watchlist", headers=AUTH)
    assert any(h["dwelling_id"] == dwelling_id and h["hot"] for h in listed.json()["houses"])

    r = await api.delete(f"/api/watchlist/{IDS[5]}/hot", headers=AUTH)
    assert (r.status_code, r.json()["outcome"]) == (200, "hot_cleared")
    assert (await repo.get(dwelling_id))["hot_until"] is None

    r = await api.delete(f"/api/watchlist/{IDS[5]}", headers=AUTH)
    assert (r.status_code, r.json()["house"]["active"]) == (200, False)
    assert (await repo.get(dwelling_id))["active"] is False
    assert all(h["dwelling_id"] != dwelling_id for h in (await api.get("/api/watchlist", headers=AUTH)).json()["houses"])
    assert any(h["dwelling_id"] == dwelling_id
               for h in (await api.get("/api/watchlist?all=true", headers=AUTH)).json()["houses"])

    # A house no longer watched: nothing to change, and no watch is started.
    for method, path, body in (("DELETE", f"/api/watchlist/{IDS[5]}", None),
                               ("PATCH", f"/api/watchlist/{IDS[5]}", {"every": "4h"}),
                               ("PUT", f"/api/watchlist/{IDS[5]}/hot", {"until": "48h"})):
        assert (await api.request(method, path, json=body, headers=AUTH)).status_code == 404
    assert (await repo.get(dwelling_id))["active"] is False


async def test_patch_never_starts_a_watch(api, pool):
    dwelling_id = await _house(pool, IDS[6])
    r = await api.patch(f"/api/watchlist/{IDS[6]}", json={"every": "4h"}, headers=AUTH)
    assert r.status_code == 404
    assert await WatchlistRepository(pool).get(dwelling_id) is None


async def test_a_listing_with_no_house_is_not_watched(api, pool):
    r = await api.delete(f"/api/watchlist/{IDS[7]}", headers=AUTH)
    assert (r.status_code, r.json()["outcome"]) == (404, "not_watched")
