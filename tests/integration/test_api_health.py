"""
Integration test for the management API's health check against the test
database: the app opens its own pool from DB_CONFIG, as in production,
and answers /api/health without a token.
"""
import httpx
import pytest

from api.app import create_app
from api.settings import ApiSettings

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.asyncio]


async def test_health_reaches_the_database():
    app = create_app(ApiSettings(token="k" * 64))
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app, client=("203.0.113.5", 50000))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get("/api/health")
        size = app.state.pool.get_size()
    assert (response.status_code, response.json()) == (200, {"status": "ok"})
    assert size >= 1            # the pool opened a connection for the request
