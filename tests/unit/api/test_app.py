"""
Unit tests for the management API's frame (FR-10.1, FR-10.3): the token
check, the rate limit, the write log, the listing ID type and the health
check. A test router stands in for the watchlist routes, which come later
in phase 9; the database pool is a fake. The health check against a real
database is in tests/integration/test_api_health.py.
"""
import logging
from contextlib import asynccontextmanager

import httpx
import pytest
from fastapi import APIRouter
from pydantic import BaseModel

from api.app import PROTECTED_ROUTERS, create_app
from api.settings import MIN_TOKEN_LENGTH, RATE_LIMIT, RATE_WINDOW_SECONDS, ApiSettings
from api.types import ListingId, ListingIdPath

pytestmark = [pytest.mark.unit]

TOKEN = "k" * 64
AUTH = {"Authorization": f"Bearer {TOKEN}"}
CLIENT = "203.0.113.5"


# A stand-in for the routes of later issues.
router = APIRouter()


class Item(BaseModel):
    listing_id: ListingId


@router.get("/test/items/{listing_id}")
async def read_item(listing_id: ListingIdPath):
    return {"listing_id": listing_id}


@router.post("/test/items")
async def add_item(item: Item):
    return {"listing_id": item.listing_id}


@router.post("/test/boom")
async def boom():
    raise RuntimeError("boom")


class FakePool:
    def __init__(self, fail=False):
        self.fail = fail
        self.closed = False

    @asynccontextmanager
    async def acquire(self, timeout=None):
        if self.fail:
            raise ConnectionRefusedError("database down")
        yield self

    async def fetchval(self, sql, timeout=None):
        return 1

    async def close(self):
        self.closed = True


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def make_app(settings=None, pool=None, clock=None, docs=False):
    pool = pool or FakePool()

    async def pool_factory():
        return pool
    return create_app(settings or ApiSettings(token=TOKEN, docs=docs), pool_factory=pool_factory,
                      routers=[router], clock=clock or Clock())


@asynccontextmanager
async def running(app):
    async with app.router.lifespan_context(app):
        yield


def client(app, address=CLIENT):
    transport = httpx.ASGITransport(app=app, client=(address, 50000), raise_app_exceptions=False)
    return httpx.AsyncClient(transport=transport, base_url="http://test")


def audit_records(caplog):
    return [r for r in caplog.records if r.name == "api.audit"]


# Health check

async def test_health_needs_no_token():
    app = make_app()
    async with running(app), client(app) as c:
        r = await c.get("/api/health")
    assert (r.status_code, r.json()) == (200, {"status": "ok"})


async def test_health_is_503_when_the_database_does_not_answer(caplog):
    app = make_app(pool=FakePool(fail=True))
    async with running(app), client(app) as c:
        r = await c.get("/api/health")
    assert (r.status_code, r.json()) == (503, {"status": "unavailable"})
    assert "database down" not in r.text
    assert any(r.message.startswith("API health check") for r in caplog.records)


async def test_the_pool_is_closed_when_the_app_stops():
    pool = FakePool()
    app = make_app(pool=pool)
    async with running(app):
        assert app.state.pool is pool and not pool.closed
    assert pool.closed


# Token

async def test_a_protected_route_answers_with_the_token():
    app = make_app()
    async with running(app), client(app) as c:
        r = await c.get("/api/test/items/123456789", headers=AUTH)
    assert (r.status_code, r.json()) == (200, {"listing_id": "123456789"})


@pytest.mark.parametrize("headers", [
    {},
    {"Authorization": "Bearer wrong"},
    {"Authorization": f"Bearer {TOKEN}x"},
    {"Authorization": f"Bearer {TOKEN[:-1]}"},
    {"Authorization": f"Basic {TOKEN}"},
    {"Authorization": TOKEN},
    {"Authorization": "Bearer "},
], ids=["none", "wrong", "longer", "shorter", "basic", "no-scheme", "empty"])
async def test_a_protected_route_refuses_a_missing_or_wrong_token(headers):
    app = make_app()
    async with running(app), client(app) as c:
        r = await c.get("/api/test/items/123456789", headers=headers)
        w = await c.post("/api/test/items", json={"listing_id": "123456789"}, headers=headers)
    for response in (r, w):
        assert response.status_code == 401
        assert response.headers["WWW-Authenticate"] == "Bearer"


async def test_without_a_configured_token_protected_routes_answer_503():
    app = make_app(settings=ApiSettings(token=None))
    async with running(app), client(app) as c:
        refused = await c.get("/api/test/items/123456789", headers={"Authorization": "Bearer anything"})
        health = await c.get("/api/health")
    assert refused.status_code == 503
    assert health.status_code == 200


def test_there_are_no_unprotected_routers_but_health():
    # Routes that need the token are added only through PROTECTED_ROUTERS,
    # which create_app() includes with the token check.
    app = create_app(ApiSettings(token=TOKEN))
    paths = {route.path for route in app.routes}
    assert paths == {"/api/health"} | {f"/api{r.path}" for router_ in PROTECTED_ROUTERS for r in router_.routes}


# Settings

def test_settings_read_the_token_and_docs_from_the_environment():
    s = ApiSettings.from_env({"API_TOKEN": f"  {TOKEN}\n", "API_DOCS": "True"})
    assert (s.token, s.docs) == (TOKEN, True)
    assert ApiSettings.from_env({}) == ApiSettings(token=None, docs=False)
    assert ApiSettings.from_env({"API_TOKEN": "   ", "API_DOCS": "no"}) == ApiSettings(token=None, docs=False)


def test_a_short_token_counts_as_unset(caplog):
    short = "s" * (MIN_TOKEN_LENGTH - 1)
    assert ApiSettings.from_env({"API_TOKEN": short}).token is None
    assert ApiSettings.from_env({"API_TOKEN": "s" * MIN_TOKEN_LENGTH}).token == "s" * MIN_TOKEN_LENGTH
    assert short not in caplog.text


def test_settings_never_show_the_token():
    assert TOKEN not in repr(ApiSettings(token=TOKEN))
    assert TOKEN not in str(ApiSettings(token=TOKEN))


# Rate limit

async def test_a_client_gets_30_requests_a_minute():
    clock = Clock()
    app = make_app(clock=clock)
    async with running(app), client(app) as c, client(app, "198.51.100.7") as other:
        answers = [(await c.get("/api/health")).status_code for _ in range(RATE_LIMIT)]
        refused = await c.get("/api/health")
        other_client = await other.get("/api/health")
        clock.now += RATE_WINDOW_SECONDS - 1
        still_refused = await c.get("/api/health")
        clock.now += 1
        again = await c.get("/api/health")

    assert answers == [200] * RATE_LIMIT
    assert refused.status_code == 429
    assert refused.headers["Retry-After"] == str(RATE_WINDOW_SECONDS)
    assert other_client.status_code == 200
    assert (still_refused.status_code, still_refused.headers["Retry-After"]) == (429, "1")
    assert again.status_code == 200


async def test_the_window_slides():
    clock = Clock()
    app = make_app(clock=clock)
    async with running(app), client(app) as c:
        for _ in range(RATE_LIMIT // 2):
            await c.get("/api/health")
        clock.now += 30
        for _ in range(RATE_LIMIT - RATE_LIMIT // 2):
            await c.get("/api/health")
        refused = await c.get("/api/health")
        clock.now += 30                     # the first half is a minute old
        allowed = [(await c.get("/api/health")).status_code for _ in range(RATE_LIMIT // 2)]
        refused_again = await c.get("/api/health")
    assert refused.status_code == 429
    assert allowed == [200] * (RATE_LIMIT // 2)
    assert refused_again.status_code == 429


async def test_the_limit_comes_before_the_token_check():
    app = make_app()
    async with running(app), client(app) as c:
        answers = [(await c.get("/api/test/items/1", headers={"Authorization": "Bearer guess"})).status_code
                   for _ in range(RATE_LIMIT + 2)]
    assert answers == [401] * RATE_LIMIT + [429, 429]


async def test_a_refused_client_is_logged_once_then_with_its_count(caplog):
    caplog.set_level(logging.INFO)
    clock = Clock()
    app = make_app(clock=clock)
    async with running(app), client(app) as c:
        for _ in range(RATE_LIMIT + 3):
            await c.post("/api/test/items", json={"listing_id": "1"}, headers=AUTH)
        clock.now += RATE_WINDOW_SECONDS
        await c.get("/api/health")

    limiter = [(r.levelname, r.message, getattr(r, "refused", None))
               for r in caplog.records if r.name == "api.security"]
    assert limiter == [("WARNING", "API rate limit reached", None), ("INFO", "API rate limit lifted", 3)]
    assert all(r.status != 429 for r in audit_records(caplog))      # the 429s are not logged one by one


# Write log

async def test_every_write_is_logged_with_its_route_and_outcome(caplog):
    caplog.set_level(logging.INFO)
    app = make_app()
    async with running(app), client(app) as c:
        await c.post("/api/test/items", json={"listing_id": "123456789"}, headers=AUTH)
        await c.post("/api/test/items", json={"listing_id": "123456789"})
        await c.post("/api/test/items", json={"listing_id": "12a"}, headers=AUTH)
        await c.post("/api/test/boom", headers=AUTH)
        await c.post("/api/nowhere", headers=AUTH)
        await c.delete("/api/test/items/123456789", headers=AUTH)

    logged = [(r.levelname, r.message, r.method, r.route, r.status, r.outcome, r.client)
              for r in audit_records(caplog)]
    assert logged == [
        ("INFO", "API write", "POST", "/api/test/items", 200, "ok", CLIENT),
        ("WARNING", "API write", "POST", "/api/test/items", 401, "unauthorized", CLIENT),
        ("WARNING", "API write", "POST", "/api/test/items", 422, "invalid", CLIENT),
        ("ERROR", "API write", "POST", "/api/test/boom", 500, "error", CLIENT),
        ("WARNING", "API write", "POST", "unmatched", 404, "not_found", CLIENT),
        ("WARNING", "API write", "DELETE", "/api/test/items/{listing_id}", 405, "rejected", CLIENT),
    ]
    assert all(isinstance(r.duration_ms, float) for r in audit_records(caplog))


async def test_reads_are_logged_only_when_refused(caplog):
    caplog.set_level(logging.INFO)
    app = make_app()
    async with running(app), client(app) as c:
        await c.get("/api/health")
        await c.get("/api/test/items/123456789", headers=AUTH)
        await c.get("/api/test/items/123456789")

    logged = [(r.levelname, r.message, r.route, r.path, r.status, r.outcome) for r in audit_records(caplog)]
    assert logged == [("WARNING", "API request refused", "/api/test/items/{listing_id}",
                       "/api/test/items/123456789", 401, "unauthorized")]


async def test_the_token_never_reaches_the_log(caplog):
    caplog.set_level(logging.DEBUG)
    app = make_app()
    async with running(app), client(app) as c:
        await c.post("/api/test/items", json={"listing_id": "1"}, headers=AUTH)
        await c.post("/api/test/items", json={"listing_id": "1"}, headers={"Authorization": f"Bearer {TOKEN}x"})
        await c.post("/api/test/boom", headers=AUTH)
    assert len(audit_records(caplog)) == 3
    for record in caplog.records:
        assert not any(TOKEN in str(value) for value in vars(record).values())


# Listing IDs

@pytest.mark.parametrize("listing_id", ["1", "123456789", "999999999999"])
async def test_a_listing_id_of_digits_is_accepted(listing_id):
    app = make_app()
    async with running(app), client(app) as c:
        path = await c.get(f"/api/test/items/{listing_id}", headers=AUTH)
        body = await c.post("/api/test/items", json={"listing_id": listing_id}, headers=AUTH)
    assert (path.status_code, path.json()) == (200, {"listing_id": listing_id})
    assert (body.status_code, body.json()) == (200, {"listing_id": listing_id})


@pytest.mark.parametrize("listing_id", [
    "12a", "-1", "12.5", "1" * 13, "%20123", "123%20", "123%0A", "%D9%A1%D9%A2%D9%A3",   # the last is Arabic-Indic 123
    "1%2C2", "0x1F",
])
async def test_a_listing_id_in_the_path_must_be_digits_only(listing_id):
    app = make_app()
    async with running(app), client(app) as c:
        r = await c.get(f"/api/test/items/{listing_id}", headers=AUTH)
    assert r.status_code == 422


@pytest.mark.parametrize("listing_id", [123456789, "", " 123", "123 ", "12 3", "١٢٣", "123\n", None, "1" * 13])
async def test_a_listing_id_in_a_body_must_be_a_string_of_digits(listing_id):
    app = make_app()
    async with running(app), client(app) as c:
        r = await c.post("/api/test/items", json={"listing_id": listing_id}, headers=AUTH)
    assert r.status_code == 422


# Docs

async def test_the_docs_are_off_unless_asked_for():
    off, on = make_app(), make_app(docs=True)
    async with running(off), client(off) as c:
        assert (await c.get("/api/docs")).status_code == 404
        assert (await c.get("/api/openapi.json")).status_code == 404
    async with running(on), client(on) as c:
        assert (await c.get("/api/docs")).status_code == 200
        schema = (await c.get("/api/openapi.json")).json()
    assert "/api/health" in schema["paths"]
    assert schema["components"]["securitySchemes"]["HTTPBearer"]["scheme"] == "bearer"
