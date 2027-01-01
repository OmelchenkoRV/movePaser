"""
search_areas against the test database (FR-10.8): the seed is today's six
searches and Reading's 2-bed semis and terraces (Alembic 067), the daily scrape builds the same URLs from the rows as from the
hand-written list (AC-39), and the routes list, add, switch and re-cap
them under the table's rules.

The seeded rows are shared, so a test that changes one puts it back, and
an added area uses a test-only name that the fixture deletes.
"""
import httpx
import pytest

from api.app import create_app
from api.settings import ApiSettings
from db.repositories.search_areas import SearchAreaRepository, quiet_listings
from scraper.search_urls import build_url, get_enabled_urls
from tests.unit.scraper.test_search_urls import TODAY, _query

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.asyncio]

TOKEN = "k" * 64
AUTH = {"Authorization": f"Bearer {TOKEN}"}
TEST_AREA = "Testshire"
SEMIS, TERRACES = "Reading-2-bed-semis", "Reading-2-bed-terraces"
LISTINGS = [f"996700{n:02d}" for n in range(1, 6)]


@pytest.fixture
async def api():
    app = create_app(ApiSettings(token=TOKEN))
    async with app.router.lifespan_context(app):
        pool = app.state.pool
        before = {r["name"]: (r["enabled"], r["max_price"], r["notify"]) for r in await SearchAreaRepository(pool).all()}
        transport = httpx.ASGITransport(app=app, client=("203.0.113.5", 50000))
        try:
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                yield client, pool
        finally:
            async with pool.acquire() as conn:
                await conn.execute("DELETE FROM search_listings WHERE listing_id = ANY($1::text[])", LISTINGS)
                await conn.execute("DELETE FROM listing_state WHERE listing_id = ANY($1::text[])", LISTINGS)
                await conn.execute("DELETE FROM search_areas WHERE lower(area) = lower($1)", TEST_AREA)
                for name, (enabled, cap, notify) in before.items():
                    await conn.execute("UPDATE search_areas SET enabled = $2, max_price = $3, notify = $4 "
                                       "WHERE name = $1", name, enabled, cap, notify)


async def test_ac39_the_scrape_builds_today_s_urls_from_the_table(api):
    _, pool = api
    searches = await SearchAreaRepository(pool).enabled()
    assert [s.name for s in searches] == [*TODAY, SEMIS, TERRACES]
    configs = get_enabled_urls(searches[:-2])
    for config in configs:
        assert _query(config["url"]) == _query(TODAY[config["area"]])


async def test_list(api):
    client, _ = api
    r = await client.get("/api/search-areas", headers=AUTH)
    assert r.status_code == 200
    body = r.json()
    assert [a["name"] for a in body["areas"]] == [*TODAY, SEMIS, TERRACES] and body["enabled"] == 8
    reading = next(a for a in body["areas"] if a["name"] == "Reading")
    assert (reading["region_id"], reading["max_price"], reading["min_bedrooms"]) == (1114, 400000, 3)
    assert _query(reading["url"]) == _query(TODAY["Reading"])


@pytest.mark.parametrize("name, kind", [(SEMIS, "semi-detached"), (TERRACES, "terraced")])
async def test_reading_s_2_bed_houses_are_searched_for_beside_its_own(api, name, kind):
    client, pool = api
    row = await SearchAreaRepository(pool).get(name)
    reading = await SearchAreaRepository(pool).get("Reading")
    assert (row["area"], row["region_id"], row["max_price"]) == ("Reading", reading["region_id"], reading["max_price"])
    assert (row["min_bedrooms"], row["max_bedrooms"], list(row["property_types"])) == (2, 2, [kind])
    assert (row["notify"], reading["notify"]) == (False, True)

    # Changed by its own name, and Reading's own search is left alone.
    r = await client.patch(f"/api/search-areas/{name.lower()}", headers=AUTH, json={"max_price": 350000})
    assert (r.status_code, r.json()["area"]["name"], r.json()["area"]["max_price"]) == (200, name, 350000)
    assert "minBedrooms=2&maxBedrooms=2" in r.json()["area"]["url"]
    assert await SearchAreaRepository(pool).get("Reading") == reading


async def _quiet(pool):
    async with pool.acquire() as conn:
        return await quiet_listings(conn, LISTINGS)


async def test_only_what_a_quiet_search_alone_found_is_quiet(api):
    client, pool = api
    repo = SearchAreaRepository(pool)
    semi, both, before, house, unknown = LISTINGS
    async with pool.acquire() as conn:          # stored by a scrape of before search_listings
        await conn.execute("INSERT INTO listing_state (listing_id, url, scrape_status) VALUES ($1, 'u', 'completed')",
                           before)
    await repo.found("Reading", [both, house])
    await repo.found(SEMIS.lower(), [semi, both, before])
    await repo.found(SEMIS, [semi, both, before, semi])           # the next day's scrape
    assert await _quiet(pool) == {semi}

    # A third bedroom, or its agent's correction: Reading's own search finds it too.
    await repo.found("Reading", [semi])
    assert await _quiet(pool) == set()


async def test_switching_notify_on_ends_the_quiet(api):
    client, pool = api
    await SearchAreaRepository(pool).found(SEMIS, LISTINGS[:2])
    assert await _quiet(pool) == set(LISTINGS[:2])
    r = await client.patch(f"/api/search-areas/{SEMIS}", headers=AUTH, json={"notify": True})
    assert (r.status_code, r.json()["area"]["notify"], r.json()["area"]["enabled"]) == (200, True, True)
    assert await _quiet(pool) == set()
    r = await client.patch(f"/api/search-areas/{SEMIS}", headers=AUTH, json={"notify": False})
    assert r.json()["area"]["notify"] is False and await _quiet(pool) == set(LISTINGS[:2])


async def test_an_area_takes_a_second_search_with_a_name_of_its_own(api):
    client, pool = api
    first = {"area": TEST_AREA, "region_id": 99999, "max_price": 350000}
    assert (await client.post("/api/search-areas", headers=AUTH, json=first)).status_code == 201
    second = {**first, "name": "Testshire-flats", "min_bedrooms": 1, "max_bedrooms": 2, "property_types": ["flat"]}
    r = await client.post("/api/search-areas", headers=AUTH, json=second)
    assert (r.status_code, r.json()["area"]["name"], r.json()["area"]["max_bedrooms"]) == (201, "Testshire-flats", 2)
    again = await client.post("/api/search-areas", headers=AUTH, json={**second, "name": "TESTSHIRE-FLATS"})
    assert (again.status_code, again.json()["outcome"]) == (409, "area_exists")
    assert [s.name for s in await SearchAreaRepository(pool).enabled()][-2:] == [TEST_AREA, "Testshire-flats"]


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
    {"area": TEST_AREA, "region_id": 1, "max_price": 1, "min_bedrooms": 3, "max_bedrooms": 2},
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
