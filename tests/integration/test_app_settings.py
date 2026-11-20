"""
The settings against the test database (FR-10.4 to FR-10.6): AC-38, the
routes that list, change and reset a setting of app_settings or of the
watchlist schedule's task_payload, and the runs that read them when they
start.

The fixture empties app_settings and puts the watchlist schedule's
payload back after each test.
"""
import json
import logging

import httpx
import pytest

from api.app import create_app
from api.settings import ApiSettings
from db.app_settings import SETTINGS, as_json
from db.database import DatabaseConnector
from db.matching import match_new_listing
from db.photo_matching import compare_listings, match_photos
from db.repositories.app_settings import load_app_settings
from db.repositories.schedules import WATCHLIST_SCHEDULE
from tests.integration.test_photo_matching import IDS, _rows, _scraped, pool  # noqa: F401  (pool is a fixture)
from workers.watchlist import PAYLOAD_KEYS, CheckSettings

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.asyncio]

TOKEN = "k" * 64
AUTH = {"Authorization": f"Bearer {TOKEN}"}
WHITE = "photo.white_canvas_share"


@pytest.fixture
async def api():
    app = create_app(ApiSettings(token=TOKEN))
    async with app.router.lifespan_context(app):
        pool = app.state.pool
        async with pool.acquire() as conn:
            assert await conn.fetchval("SELECT count(*) FROM app_settings") == 0, \
                "app_settings is not empty in the test database"
            payload = await conn.fetchval("SELECT task_payload FROM scheduled_tasks WHERE name = $1",
                                          WATCHLIST_SCHEDULE)
        transport = httpx.ASGITransport(app=app, client=("203.0.113.5", 50000))
        try:
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                yield client, pool
        finally:
            async with pool.acquire() as conn:
                await conn.execute("DELETE FROM app_settings")
                await conn.execute("UPDATE scheduled_tasks SET task_payload = $2::jsonb WHERE name = $1",
                                   WATCHLIST_SCHEDULE, payload)


async def _setting(client, key):
    r = await client.get(f"/api/settings/{key}", headers=AUTH)
    assert r.status_code == 200
    return r.json()


async def _payload(db):
    return json.loads(await db.fetchval("SELECT task_payload FROM scheduled_tasks WHERE name = $1",
                                          WATCHLIST_SCHEDULE))


# ---------------------------------------------------------------------------
# AC-38
# ---------------------------------------------------------------------------


async def test_ac38_a_changed_threshold_applies_at_the_next_run_and_a_bad_one_is_refused(api, pool):  # noqa: F811
    client, _ = api
    a, b = IDS[0], IDS[1]
    await _scraped(pool, a, "ITEST-P-ROMANS")
    await _scraped(pool, b, "ITEST-P-DAVIS", metres_north=20)
    room_1, room_2 = 0x1234_5678_9ABC_DEF0, 0x0FED_CBA9_8765_4321
    # Two bright rooms both listings show, at a white share of 0.55.
    await _rows(pool, a, [(room_1, 0.55), (room_2, 0.55)])
    await _rows(pool, b, [(room_1, 0.55), (room_2, 0.55)])

    white = await _setting(client, WHITE)
    assert (white["default"], white["value"], white["stored"]) == (0.5, 0.5, None)
    assert await match_photos(pool, b, apply=False) == []               # left out as white canvas

    r = await client.put(f"/api/settings/{WHITE}", headers=AUTH, json={"value": 0.60})
    assert (r.status_code, r.json()["outcome"], r.json()["setting"]["value"]) == (200, "updated", 0.6)
    # The next run reads the table: no restart, nothing passed in.
    [found] = await match_photos(pool, b, apply=False)
    assert (found.other_listing_id, len(found.pairs), found.confidence) == (a, 2, "MATCH")
    assert (await compare_listings(pool, a, b)).settings.white_canvas == 0.6

    r = await client.put(f"/api/settings/{WHITE}", headers=AUTH, json={"value": 5})
    assert (r.status_code, r.json()["outcome"]) == (422, "invalid")
    assert "at most 1" in r.json()["detail"]
    white = await _setting(client, WHITE)
    assert (white["value"], white["stored"]) == (0.6, 0.6)
    assert len(await match_photos(pool, b, apply=False)) == 1


# ---------------------------------------------------------------------------
# The list, and app_settings
# ---------------------------------------------------------------------------


async def test_the_list_has_every_setting_at_its_default(api):
    client, _ = api
    r = await client.get("/api/settings", headers=AUTH)
    assert r.status_code == 200
    settings = r.json()["settings"]
    assert [s["key"] for s in settings] == list(SETTINGS) + [f"watchlist_check.{k}" for k in PAYLOAD_KEYS]
    assert {s["stored_in"] for s in settings[:len(SETTINGS)]} == {"app_settings"}
    assert {s["stored_in"] for s in settings[len(SETTINGS):]} == {"task_payload"}
    assert all(s["value"] == s["default"] and s["stored"] is None and s["problem"] is None for s in settings)
    by_key = {s["key"]: s for s in settings}
    assert by_key["flags.phrases"]["default"] == ["sold at auction", "auction", "reserve", "withdrawn",
                                                  "no onward chain"]
    assert by_key["watchlist_check.daily_request_cap"]["default"] == 300
    assert by_key["watchlist_check.active_from"]["default"] == "07:00"


async def test_a_value_is_stored_as_its_rule_reads_it_and_reset_deletes_it(api):
    client, db = api
    r = await client.put("/api/settings/flags.phrases", headers=AUTH,
                         json={"value": [" Sold  At Auction", "Chain-Free"]})
    assert r.status_code == 200
    setting = r.json()["setting"]
    assert setting["value"] == setting["stored"] == ["sold at auction", "chain-free"]
    assert setting["updated_at"] is not None
    row = await db.fetchrow("SELECT value, description FROM app_settings WHERE key = 'flags.phrases'")
    assert json.loads(row["value"]) == ["sold at auction", "chain-free"]
    assert row["description"] == SETTINGS["flags.phrases"].description
    assert (await load_app_settings(db)).flag_phrases.of("A chain-free sale.") == {"chain-free"}

    r = await client.delete("/api/settings/flags.phrases", headers=AUTH)
    assert (r.status_code, r.json()["outcome"], r.json()["setting"]["stored"]) == (200, "reset", None)
    assert await db.fetchval("SELECT count(*) FROM app_settings") == 0
    again = await client.delete("/api/settings/flags.phrases", headers=AUTH)
    assert (again.status_code, again.json()["outcome"]) == (200, "reset")


@pytest.mark.parametrize("key, value", [
    ("photo.white_canvas_share", 0),
    ("photo.white_canvas_share", "0.6"),
    ("photo.max_hash_distance", 8.5),
    ("photo.max_hash_distance", 40),
    ("push.look_back_days", 0),
    ("flags.phrases", ["auction!"]),
    ("flags.phrases", ["auction", "AUCTION"]),
])
async def test_a_value_the_rule_refuses_changes_nothing(api, key, value):
    client, db = api
    stored = await client.put(f"/api/settings/{key}", headers=AUTH, json={"value": as_json(SETTINGS[key].default)})
    assert stored.status_code == 200
    before = await db.fetchrow("SELECT value, updated_at FROM app_settings WHERE key = $1", key)
    r = await client.put(f"/api/settings/{key}", headers=AUTH, json={"value": value})
    assert (r.status_code, r.json()["outcome"]) == (422, "invalid")
    assert r.json()["detail"].startswith(f"{key}: ")
    assert await db.fetchrow("SELECT value, updated_at FROM app_settings WHERE key = $1", key) == before


@pytest.mark.parametrize("body", [{"value": True}, {"value": None}, {"value": {"a": 1}}, {}, {"value": 1, "x": 2}])
async def test_a_malformed_request_is_fastapi_s_422(api, body):
    client, db = api
    r = await client.put(f"/api/settings/{WHITE}", headers=AUTH, json=body)
    assert r.status_code == 422 and isinstance(r.json()["detail"], list)
    assert await db.fetchval("SELECT count(*) FROM app_settings") == 0


async def test_a_row_the_rules_refuse_is_ignored_with_a_warning(api, caplog):
    client, db = api
    await db.execute("INSERT INTO app_settings (key, value, description) VALUES ($1, '5', 'by hand')", WHITE)
    with caplog.at_level(logging.WARNING, logger="db.app_settings"):
        assert (await load_app_settings(db)).white_canvas_share == 0.50
    assert any(r.getMessage().startswith("Setting in app_settings ignored") for r in caplog.records)
    white = await _setting(client, WHITE)
    assert (white["value"], white["stored"]) == (0.5, 5)
    assert "the default applies" in white["problem"]


@pytest.mark.parametrize("method", ["GET", "PUT", "DELETE"])
async def test_an_unknown_setting(api, method):
    client, _ = api
    for key in ("photo.nothing", "watchlist_check.nothing"):
        r = await client.request(method, f"/api/settings/{key}", headers=AUTH,
                                 json={"value": 1} if method == "PUT" else None)
        assert (r.status_code, r.json()["outcome"]) == (404, "setting_not_found")
    r = await client.request(method, "/api/settings/Photo.White", headers=AUTH,
                             json={"value": 1} if method == "PUT" else None)
    assert r.status_code == 422


async def test_the_routes_need_the_token(api):
    client, _ = api
    for method, path, body in (("GET", "/api/settings", None), ("GET", f"/api/settings/{WHITE}", None),
                               ("PUT", f"/api/settings/{WHITE}", {"value": 0.6}),
                               ("DELETE", f"/api/settings/{WHITE}", None)):
        assert (await client.request(method, path, json=body)).status_code == 401


# ---------------------------------------------------------------------------
# The watchlist schedule's task_payload (FR-10.5, FR-10.6)
# ---------------------------------------------------------------------------


async def test_a_payload_key_is_changed_in_the_schedule_and_reset(api):
    client, db = api
    r = await client.put("/api/settings/watchlist_check.daily_request_cap", headers=AUTH, json={"value": 150})
    assert r.status_code == 200
    setting = r.json()["setting"]
    assert (setting["stored_in"], setting["value"], setting["stored"], setting["updated_at"]) == (
        "task_payload", 150, 150, None)
    assert await _payload(db) == {"daily_request_cap": 150}
    # The scheduler copies the payload into the next check it enqueues.
    assert CheckSettings.from_payload(await _payload(db)).daily_request_cap == 150

    r = await client.put("/api/settings/watchlist_check.active_from", headers=AUTH, json={"value": "08:30:00"})
    assert r.json()["setting"]["value"] == "08:30"
    assert await _payload(db) == {"daily_request_cap": 150, "active_from": "08:30"}

    r = await client.delete("/api/settings/watchlist_check.daily_request_cap", headers=AUTH)
    assert (r.json()["outcome"], r.json()["setting"]["value"], r.json()["setting"]["stored"]) == ("reset", 300, None)
    assert await _payload(db) == {"active_from": "08:30"}


async def test_a_payload_the_check_would_refuse_is_never_stored(api):
    client, db = api
    r = await client.put("/api/settings/watchlist_check.active_from", headers=AUTH, json={"value": "22:00"})
    assert (r.status_code, r.json()["outcome"]) == (422, "invalid")
    assert "active_from must be earlier than active_until" in r.json()["detail"]
    for value in ("300", -1, 2.5, ["300"]):
        r = await client.put("/api/settings/watchlist_check.daily_request_cap", headers=AUTH, json={"value": value})
        assert (r.status_code, r.json()["outcome"]) == (422, "invalid")
    assert await _payload(db) == {}

    # Later hours: the end first, then the start. Resetting the end alone
    # would leave 22:00 to 21:00, so it is refused.
    assert (await client.put("/api/settings/watchlist_check.active_until", headers=AUTH,
                             json={"value": "23:00"})).status_code == 200
    assert (await client.put("/api/settings/watchlist_check.active_from", headers=AUTH,
                             json={"value": "22:00"})).status_code == 200
    r = await client.delete("/api/settings/watchlist_check.active_until", headers=AUTH)
    assert (r.status_code, r.json()["outcome"]) == (422, "invalid")
    assert await _payload(db) == {"active_until": "23:00", "active_from": "22:00"}


async def test_a_payload_value_the_check_refuses_is_shown(api):
    client, db = api
    await db.execute("UPDATE scheduled_tasks SET task_payload = '{\"daily_request_cap\": -1}' WHERE name = $1",
                       WATCHLIST_SCHEDULE)
    cap = await _setting(client, "watchlist_check.daily_request_cap")
    assert (cap["value"], cap["stored"]) == (300, -1)
    assert "every watchlist check fails" in cap["problem"]


# ---------------------------------------------------------------------------
# The runs read the table when they start (FR-10.4)
# ---------------------------------------------------------------------------


async def test_the_scrape_reads_the_settings_when_it_connects(api):
    client, _ = api
    await client.put("/api/settings/flags.phrases", headers=AUTH, json={"value": ["chain-free"]})
    await client.put("/api/settings/location.latitude_tolerance", headers=AUTH, json={"value": 0.001})
    db = DatabaseConnector()
    await db.connect()
    try:
        assert db.settings.latitude_tolerance == 0.001
        assert db._snapshots.flags.phrases == ("chain-free",)
    finally:
        await db.disconnect()


async def test_the_location_tolerance_applies_to_the_next_new_listing(api, pool):  # noqa: F811
    client, _ = api
    a, b = IDS[0], IDS[1]
    await _scraped(pool, a, "ITEST-P-ROMANS")
    await _scraped(pool, b, "ITEST-P-DAVIS", metres_north=60)        # about 0.00054 degrees north
    assert await match_new_listing(pool, b) == []
    await client.put("/api/settings/location.latitude_tolerance", headers=AUTH, json={"value": 0.001})
    [result] = await match_new_listing(pool, b)
    assert (result.other_listing_id, result.confidence, result.basis) == (a, "POSSIBLE", "LOCATION")
