"""
Unit tests for the watchlist routes (FR-10.2): each route calls the shared
watchlist command with the parsed input and turns its outcome into a
status code and a body. The commands themselves run against the database
in tests/integration/test_api_watchlist.py and through the CLI in
tests/integration/test_watchlist_repository.py.
"""
import logging
from datetime import datetime, timedelta, timezone

import pytest

from api import watchlist as routes
from db import watchlist_commands as commands
from db.repositories.watchlist import (
    ADDED, HOT_CLEARED, HOT_SET, LIMIT_REACHED, NOT_WATCHED, REACTIVATED, UPDATED,
)
from tests.unit.api import helpers
from tests.unit.api.helpers import AUTH, audit_records, client, running

pytestmark = [pytest.mark.unit]

LISTING = "123456789"
LONDON_ADDED = "2026-11-19T09:00:00Z"            # London time; a zero offset is written Z

WATCH = dict(
    dwelling_id=7, added_via_listing_id=LISTING, reason="Auction", check_every=timedelta(hours=8),
    hot_until=None, active=True, added_at=datetime(2026, 11, 19, 9, 0, tzinfo=timezone.utc), deactivated_at=None,
    paon="14", saon=None, street="Test Road", postcode="ZZ1 1ZZ", live_listings=1,
    listings=[{"listing_id": LISTING, "agent": "Test Agents", "branch_id": "1", "status": None,
               "price": 300000, "live": True}],
)


class FakeCommands:
    """Stands in for the four watchlist commands and records their calls."""

    def __init__(self, monkeypatch):
        self.calls = []
        self.outcome = ADDED
        self.first_sight = None
        self.raises = None
        for name in ("add", "remove", "set_hot", "set_interval"):
            monkeypatch.setattr(commands, name, self._command(name))

    def _command(self, name):
        async def command(pool, listing_id, *args):
            self.calls.append((name, listing_id, *args))
            if self.raises:
                raise self.raises
            return commands.Result(self.outcome, listing_id, dwelling={"id": WATCH["dwelling_id"]},
                                   first_sight=self.first_sight)
        return command


class FakeRepository:
    rows = [WATCH]
    include_inactive = None

    def __init__(self, pool):
        pass

    async def list(self, include_inactive=False):
        FakeRepository.include_inactive = include_inactive
        return [dict(r) for r in self.rows]


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setattr(routes, "WatchlistRepository", FakeRepository)
    FakeRepository.rows = [WATCH]
    return FakeCommands(monkeypatch)


@pytest.fixture
async def api():
    app = helpers.make_app([routes.router])
    async with running(app), client(app) as c:
        yield c


HOUSE = {
    "dwelling_id": 7, "address": "14, Test Road, ZZ1 1ZZ", "postcode": "ZZ1 1ZZ", "active": True,
    "reason": "Auction", "check_every": "8h", "hot_until": None, "hot": False,
    "added_via_listing_id": LISTING, "added_at": LONDON_ADDED, "deactivated_at": None,
    "live_listings": 1, "listings": [dict(WATCH["listings"][0], is_auction=None)],
}


# Add

async def test_add_watches_a_house_with_the_cli_rules(api, fake):
    fake.first_sight = commands.FirstSight(agent="Parkers, Woodley", queued=True)
    r = await api.post("/api/watchlist", json={"listing_id": LISTING, "reason": "Auction", "every": "4h"},
                       headers=AUTH)

    assert r.status_code == 201
    assert r.json() == {"outcome": "added", "listing_id": LISTING, "house": HOUSE,
                        "first_sight": {"agent": "Parkers, Woodley", "queued": True}}
    assert fake.calls == [("add", LISTING, "Auction", timedelta(hours=4), commands.light_fetch)]


async def test_add_without_a_reason_or_interval_passes_none(api, fake):
    r = await api.post("/api/watchlist", json={"listing_id": LISTING}, headers=AUTH)
    assert r.status_code == 201 and r.json()["first_sight"] is None
    assert fake.calls == [("add", LISTING, None, None, commands.light_fetch)]


@pytest.mark.parametrize("outcome, status", [
    (ADDED, 201), (REACTIVATED, 201), (UPDATED, 200),
    (LIMIT_REACHED, 409), (commands.LISTING_NOT_FOUND, 422), (commands.LISTING_REMOVED, 422),
    (commands.NO_AGENT, 422),
    (commands.FETCH_FAILED, 502),
])
async def test_each_add_outcome_has_its_status(api, fake, outcome, status):
    fake.outcome = outcome
    r = await api.post("/api/watchlist", json={"listing_id": LISTING}, headers=AUTH)
    assert (r.status_code, r.json()["outcome"]) == (status, outcome)
    if status >= 400:
        assert r.json()["detail"] and "house" not in r.json()


async def test_an_id_rightmove_does_not_know_is_not_found_rather_than_removed(api, fake):
    fake.outcome = commands.LISTING_NOT_FOUND
    r = await api.post("/api/watchlist", json={"listing_id": LISTING}, headers=AUTH)
    assert r.status_code == 422
    assert r.json() == {"outcome": "listing_not_found",
                        "detail": f"Listing {LISTING} was not found on Rightmove: "
                                  "the ID does not exist, or its page was taken down."}


@pytest.mark.parametrize("body", [
    {"listing_id": LISTING, "every": "45m"},            # under an hour
    {"listing_id": LISTING, "every": "often"},
    {"listing_id": LISTING, "every": "9999999d"},
])
async def test_add_refuses_an_invalid_interval_before_the_command(api, fake, body):
    r = await api.post("/api/watchlist", json=body, headers=AUTH)
    assert (r.status_code, r.json()["outcome"]) == (422, "invalid")
    assert fake.calls == []


@pytest.mark.parametrize("body", [
    {"listing_id": "12a"},
    {"listing_id": int(LISTING)},
    {"listing": LISTING},
    {"listing_id": LISTING, "evry": "4h"},              # unknown fields are refused, not ignored
    {"listing_id": LISTING, "reason": "x" * 2001},
])
async def test_add_refuses_a_malformed_body(api, fake, body):
    r = await api.post("/api/watchlist", json=body, headers=AUTH)
    assert r.status_code == 422
    assert fake.calls == []


async def test_a_rule_broken_inside_a_command_is_a_422(api, fake):
    fake.raises = commands.InvalidInput("The reason must be at most 500 characters")
    r = await api.post("/api/watchlist", json={"listing_id": LISTING, "reason": "x" * 600}, headers=AUTH)
    assert r.status_code == 422
    assert r.json() == {"outcome": "invalid", "detail": "The reason must be at most 500 characters"}


# Interval, hot window, remove

async def test_patch_changes_the_interval(api, fake):
    fake.outcome = commands.INTERVAL_SET
    r = await api.patch(f"/api/watchlist/{LISTING}", json={"every": "2d"}, headers=AUTH)
    assert (r.status_code, r.json()["outcome"]) == (200, "interval_set")
    assert fake.calls == [("set_interval", LISTING, timedelta(days=2))]


async def test_patch_needs_an_interval_of_an_hour_or_more(api, fake):
    for body in ({"every": "30m"}, {}, {"every": None}, {"every": "4h", "reason": "x"}):
        r = await api.patch(f"/api/watchlist/{LISTING}", json=body, headers=AUTH)
        assert r.status_code == 422, body
    assert fake.calls == []


async def test_put_hot_sets_the_window(api, fake):
    fake.outcome = HOT_SET
    before = datetime.now(timezone.utc)
    r = await api.put(f"/api/watchlist/{LISTING}/hot", json={"until": "48h"}, headers=AUTH)
    assert (r.status_code, r.json()["outcome"]) == (200, "hot_set")
    name, listing_id, until = fake.calls[0]
    assert (name, listing_id) == ("set_hot", LISTING)
    assert timedelta(hours=48) <= until - before < timedelta(hours=48, seconds=5)


async def test_put_hot_with_a_date_means_the_start_of_that_day_in_london(api, fake):
    fake.outcome = HOT_SET
    year = datetime.now().year + 1
    await api.put(f"/api/watchlist/{LISTING}/hot", json={"until": f"{year}-07-03"}, headers=AUTH)
    assert fake.calls[0][2] == datetime(year, 7, 3, tzinfo=commands.LONDON)


@pytest.mark.parametrize("until", ["2020-01-01", "yesterday", ""])
async def test_put_hot_refuses_a_past_or_unreadable_time(api, fake, until):
    r = await api.put(f"/api/watchlist/{LISTING}/hot", json={"until": until}, headers=AUTH)
    assert (r.status_code, r.json()["outcome"]) == (422, "invalid")
    assert fake.calls == []


async def test_put_hot_off_and_delete_hot_both_clear_the_window(api, fake):
    fake.outcome = HOT_CLEARED
    a = await api.put(f"/api/watchlist/{LISTING}/hot", json={"until": "off"}, headers=AUTH)
    b = await api.delete(f"/api/watchlist/{LISTING}/hot", headers=AUTH)
    assert (a.status_code, b.status_code) == (200, 200)
    assert fake.calls == [("set_hot", LISTING, None), ("set_hot", LISTING, None)]


async def test_hot_limit_is_a_409(api, fake):
    fake.outcome = LIMIT_REACHED
    r = await api.put(f"/api/watchlist/{LISTING}/hot", json={"until": "48h"}, headers=AUTH)
    assert r.status_code == 409
    assert "hot window" in r.json()["detail"]


async def test_delete_stops_watching(api, fake):
    fake.outcome = commands.DEACTIVATED
    FakeRepository.rows = [dict(WATCH, active=False, deactivated_at=datetime(2026, 11, 20, 12, tzinfo=timezone.utc))]
    r = await api.delete(f"/api/watchlist/{LISTING}", headers=AUTH)
    assert (r.status_code, r.json()["outcome"]) == (200, "deactivated")
    assert r.json()["house"]["active"] is False
    assert r.json()["house"]["deactivated_at"] == "2026-11-20T12:00:00Z"
    assert fake.calls == [("remove", LISTING)]


@pytest.mark.parametrize("method, path, body", [
    ("PATCH", f"/api/watchlist/{LISTING}", {"every": "4h"}),
    ("PUT", f"/api/watchlist/{LISTING}/hot", {"until": "48h"}),
    ("DELETE", f"/api/watchlist/{LISTING}/hot", None),
    ("DELETE", f"/api/watchlist/{LISTING}", None),
])
async def test_a_listing_that_is_not_watched_is_a_404(api, fake, method, path, body):
    fake.outcome = NOT_WATCHED
    r = await api.request(method, path, json=body, headers=AUTH)
    assert r.status_code == 404
    assert r.json() == {"outcome": "not_watched", "detail": f"Listing {LISTING} is not part of a watched house."}


@pytest.mark.parametrize("path", ["/api/watchlist/12a", "/api/watchlist/1234567890123", "/api/watchlist/%D9%A1/hot"])
async def test_a_listing_id_in_the_path_is_digits_only(api, fake, path):
    r = await api.delete(path, headers=AUTH)
    assert r.status_code == 422
    assert fake.calls == []


# List

async def test_list_shows_the_houses(api, fake):
    hot_until = datetime.now(timezone.utc) + timedelta(hours=5)
    FakeRepository.rows = [dict(WATCH, hot_until=hot_until, saon="Flat 2", paon=None, postcode=None)]
    r = await api.get("/api/watchlist", headers=AUTH)
    assert r.status_code == 200
    house = r.json()["houses"][0]
    assert (house["address"], house["hot"], house["check_every"]) == ("Flat 2, Test Road", True, "8h")
    assert datetime.fromisoformat(house["hot_until"]) == hot_until
    assert r.json()["active"] == 1
    assert FakeRepository.include_inactive is False


async def test_list_all_includes_inactive_houses(api, fake):
    FakeRepository.rows = [WATCH, dict(WATCH, dwelling_id=8, active=False, hot_until=datetime.now(timezone.utc) + timedelta(hours=1))]
    r = await api.get("/api/watchlist?all=true", headers=AUTH)
    assert FakeRepository.include_inactive is True
    assert [(h["dwelling_id"], h["active"], h["hot"]) for h in r.json()["houses"]] == [(7, True, False), (8, False, False)]
    assert r.json()["active"] == 1


# Token and write log

@pytest.mark.parametrize("method, path, body", [
    ("GET", "/api/watchlist", None),
    ("POST", "/api/watchlist", {"listing_id": LISTING}),
    ("PATCH", f"/api/watchlist/{LISTING}", {"every": "4h"}),
    ("PUT", f"/api/watchlist/{LISTING}/hot", {"until": "48h"}),
    ("DELETE", f"/api/watchlist/{LISTING}/hot", None),
    ("DELETE", f"/api/watchlist/{LISTING}", None),
])
async def test_every_watchlist_route_needs_the_token(api, fake, method, path, body):
    r = await api.request(method, path, json=body)
    assert r.status_code == 401
    assert fake.calls == []


async def test_the_write_log_records_the_command_outcome(api, fake, caplog):
    caplog.set_level(logging.INFO)
    fake.outcome = LIMIT_REACHED
    await api.post("/api/watchlist", json={"listing_id": LISTING}, headers=AUTH)
    fake.outcome = ADDED
    await api.post("/api/watchlist", json={"listing_id": LISTING}, headers=AUTH)
    await api.post("/api/watchlist", json={"listing_id": LISTING, "every": "5m"}, headers=AUTH)
    await api.post("/api/watchlist", json={"listing_id": LISTING})

    assert [(r.levelname, r.route, r.status, r.outcome, r.result) for r in audit_records(caplog)] == [
        ("WARNING", "/api/watchlist", 409, "rejected", "limit_reached"),
        ("INFO", "/api/watchlist", 201, "ok", "added"),
        ("WARNING", "/api/watchlist", 422, "invalid", "invalid"),
        ("WARNING", "/api/watchlist", 401, "unauthorized", None),
    ]
