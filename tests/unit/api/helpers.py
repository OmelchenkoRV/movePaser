"""
Shared helpers for the API's unit tests: a fake database pool, a clock
for the rate limit, and an HTTP client on an app with its lifespan run.
"""
from contextlib import asynccontextmanager

import httpx

from api.app import create_app
from api.settings import ApiSettings

TOKEN = "k" * 64
AUTH = {"Authorization": f"Bearer {TOKEN}"}
CLIENT = "203.0.113.5"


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


def make_app(routers, settings=None, pool=None, clock=None, docs=False):
    pool = pool or FakePool()

    async def pool_factory():
        return pool
    return create_app(settings or ApiSettings(token=TOKEN, docs=docs), pool_factory=pool_factory,
                      routers=routers, clock=clock or Clock())


@asynccontextmanager
async def running(app):
    async with app.router.lifespan_context(app):
        yield


def client(app, address=CLIENT):
    transport = httpx.ASGITransport(app=app, client=(address, 50000), raise_app_exceptions=False)
    return httpx.AsyncClient(transport=transport, base_url="http://test")


def audit_records(caplog):
    return [r for r in caplog.records if r.name == "api.audit"]
