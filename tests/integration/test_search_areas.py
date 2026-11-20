"""
search_areas against the test database (FR-10.8): the seed is today's six
searches, the daily scrape builds the same URLs from the rows as from the
hand-written list (AC-39), and the routes list, add, switch and re-cap
them under the table's rules.

The seeded rows are shared, so a test that changes one puts it back, and
an added area uses a test-only name that the fixture deletes.
"""
import httpx
import pytest

from api.app import create_app
from api.settings import ApiSettings
from db.repositories.search_areas import SearchAreaRepository
from scraper.search_urls import build_url, get_enabled_urls
from tests.unit.scraper.test_search_urls import TODAY, _query

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.asyncio]

TOKEN = "k" * 64
AUTH = {"Authorization": f"Bearer {TOKEN}"}
TEST_AREA = "Testshire"


@pytest.fixture
async def api():
    app = create_app(ApiSettings(token=TOKEN))
    async with app.router.lifespan_context(app):
        pool = app.state.pool
        before = {r["area"]: (r["enabled"], r["max_price"]) for r in await SearchAreaRepository(pool).all()}
        transport = httpx.ASGITransport(app=app, client=("203.0.113.5", 50000))
        try:
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                yield client, pool
        finally:
            async with pool.acquire() as conn:
                await conn.execute("DELETE FROM search_areas WHERE lower(area) = lower($1)", TEST_AREA)
                for area, (enabled, cap) in before.items():
                    await conn.execute("UPDATE search_areas SET enabled = $2, max_price = $3 WHERE area = $1",
                                       area, enabled, cap)


async def test_ac39_the_scrape_builds_today_s_urls_from_the_table(api):
    _, pool = api
    configs = get_enabled_urls(await SearchAreaRepository(pool).enabled())
    assert [c["area"] for c in configs] == list(TODAY)
    for config in configs:
        assert _query(config["url"]) == _query(TODAY[config["area"]])


async def test_list(api):
    client, _ = api
    r = await client.get("/api/search-areas", headers=AUTH)
    assert r.status_code == 200
    body = r.json()
    assert [a["area"] for a in body["areas"]] == list(TODAY) and body["enabled"] == 6
    reading = next(a for a in body["areas"] if a["area"] == "Reading")
    assert (reading["region_id"], reading["max_price"], reading["min_bedrooms"]) == (1114, 400000, 3)
    assert _query(reading["url"]) == _query(TODAY["Reading"])


async def test_add_a_search_and_the_scrape_runs_it(api):
    client, pool = api
    r = await client.post("/api/search-areas", headers=AUTH, json={
        "area": TEST_AREA, "region_id": 99999, "max_price": 350000, "min_bedrooms": 2,
        "property_types": ["terraced", "semi-detached"]})
    assert r.status_code == 201
    added = r.json()["area"]
    assert (r.json()["outcome"], added["area"], added["property_types"]) == (
        "added", TEST_AREA, ["terraced", "semi-detached"])
    assert "locationIdentifier=REGION%5E99999" in added["url"]

    enabled = await SearchAreaRepository(pool).enabled()
    assert [s.area for s in enabled][-1] == TEST_AREA
    assert build_url(enabled[-1]) == added["url"]

    again = await client.post("/api/search-areas", headers=AUTH, json={
        "area": TEST_AREA.lower(), "region_id": 1, "max_price": 1})
    assert (again.status_code, again.json()["outcome"]) == (409, "area_exists")


@pytest.mark.parametrize("body", [
    {"area": "Two Words", "region_id": 1, "max_price": 1},
    {"area": TEST_AREA, "region_id": 0, "max_price": 1},
    {"area": TEST_AREA, "region_id": 1, "max_price": 1, "min_bedrooms": 11},
    {"area": TEST_AREA, "region_id": 1, "max_price": 1, "property_types": ["castle"]},
    {"area": TEST_AREA, "region_id": 1, "max_price": 1, "property_types": []},
])
async def test_a_search_the_rules_refuse_is_not_stored(api, body):
    client, pool = api
    r = await client.post("/api/search-areas", headers=AUTH, json=body)
    assert (r.status_code, r.json()["outcome"]) == (422, "invalid")
    assert await SearchAreaRepository(pool).get(TEST_AREA) is None


async def test_pause_and_re_cap_a_search(api):
    client, pool = api
    r = await client.patch("/api/search-areas/epsom", headers=AUTH, json={"enabled": False, "max_price": 475000})
    assert r.status_code == 200
    assert (r.json()["area"]["enabled"], r.json()["area"]["max_price"]) == (False, 475000)
    assert "Epsom" not in [s.area for s in await SearchAreaRepository(pool).enabled()]

    r = await client.patch("/api/search-areas/Epsom", headers=AUTH, json={"enabled": True})
    assert (r.json()["area"]["enabled"], r.json()["area"]["max_price"]) == (True, 475000)
    assert "maxPrice=475000" in r.json()["area"]["url"]


@pytest.mark.parametrize("path, body, status, outcome", [
    ("/api/search-areas/Nowhere", {"enabled": False}, 404, "area_not_found"),
    ("/api/search-areas/Epsom", {"max_price": 0}, 422, "invalid"),
    ("/api/search-areas/Epsom", {}, 422, "invalid"),
])
async def test_a_change_that_cannot_be_made_changes_nothing(api, path, body, status, outcome):
    client, pool = api
    before = await SearchAreaRepository(pool).get("Epsom")
    r = await client.patch(path, headers=AUTH, json=body)
    assert (r.status_code, r.json()["outcome"]) == (status, outcome)
    assert await SearchAreaRepository(pool).get("Epsom") == before


async def test_the_routes_need_the_token(api):
    client, _ = api
    for method, path, body in (("GET", "/api/search-areas", None),
                               ("POST", "/api/search-areas", {"area": TEST_AREA, "region_id": 1, "max_price": 1}),
                               ("PATCH", "/api/search-areas/Epsom", {"enabled": False})):
        assert (await client.request(method, path, json=body)).status_code == 401
