"""
The management API app (FR-10.1, FR-10.3).

create_app() builds the app; run_api.py serves it with uvicorn. Every
route is under /api, which is the path Caddy sends to this container
(Caddyfile), so the app needs no root path and its redirects stay right.

    GET /api/health      no token: 200 when the database answers, else 503
    /api/watchlist...    the watchlist routes (watchlist.py, FR-10.2)
    /api/search-areas... the searches of the daily scrape (search_areas.py, FR-10.8)
    /api/settings...     the cross-cutting settings and the watchlist schedule's
                         payload (app_settings.py, FR-10.6)
    /api/viewings...     viewings of a house and their photos (viewings.py, FR-11.9)
    /api/findings...     what the viewings saw, and the house's estimate (findings.py, FR-11.9)

Routes that need the token are added through PROTECTED_ROUTERS, which
include_router() gives the token check, so a route cannot be added
without it.

The database pool is opened when the app starts and closed when it stops.
It opens no connection until a request needs one, so the API starts, and
its health check reports 503, while the database is down.
"""
import logging
import time
from contextlib import asynccontextmanager
from typing import Awaitable, Callable, Iterable, Optional

import asyncpg
from fastapi import APIRouter, Depends, FastAPI, Request, Response

from api import app_settings, findings, search_areas, viewings, watchlist
from api.audit import AuditLogMiddleware
from api.schemas import GUARD_RESPONSES, TOKEN_RESPONSES, Health
from api.security import RateLimitMiddleware, require_token
from api.settings import RATE_LIMIT, ApiSettings

logger = logging.getLogger(__name__)

PREFIX = "/api"
HEALTH_TIMEOUT_SECONDS = 3

# Routers whose routes need the token.
PROTECTED_ROUTERS: tuple = (watchlist.router, search_areas.router, app_settings.router, viewings.router,
                            findings.router)


async def create_pool() -> asyncpg.Pool:
    from db.config import DB_CONFIG
    return await asyncpg.create_pool(**DB_CONFIG, min_size=0, max_size=4, command_timeout=30)


health_router = APIRouter(tags=["health"])


@health_router.get("/health", response_model=Health, responses={
    **GUARD_RESPONSES, 503: {"model": Health, "description": "The database does not answer"}})
async def health(request: Request, response: Response) -> Health:
    """Whether the API and its database answer. Needs no token."""
    try:
        async with request.app.state.pool.acquire(timeout=HEALTH_TIMEOUT_SECONDS) as conn:
            await conn.fetchval("SELECT 1", timeout=HEALTH_TIMEOUT_SECONDS)
    except Exception as e:      # any failure means unhealthy, never a 500
        logger.warning("API health check: the database does not answer", extra={"error": type(e).__name__})
        response.status_code = 503
        return Health(status="unavailable")
    return Health(status="ok")


def create_app(
    settings: Optional[ApiSettings] = None,
    pool_factory: Callable[[], Awaitable] = create_pool,
    routers: Optional[Iterable[APIRouter]] = None,
    clock: Callable[[], float] = time.monotonic,
) -> FastAPI:
    """The app. The arguments are for tests: by default the settings come
    from the environment, the pool from DB_CONFIG, the routers from
    PROTECTED_ROUTERS, and the rate limit's clock is the monotonic one."""
    settings = settings if settings is not None else ApiSettings.from_env()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.pool = await pool_factory()
        if not settings.token:
            logger.error("API_TOKEN is not set: every route but /api/health answers 503")
        logger.info("API started", extra={"docs": settings.docs, "rate_limit_per_minute": RATE_LIMIT})
        try:
            yield
        finally:
            await app.state.pool.close()
            logger.info("API stopped")

    app = FastAPI(
        title="movePaser API",
        version="1",
        lifespan=lifespan,
        docs_url=f"{PREFIX}/docs" if settings.docs else None,
        redoc_url=None,
        openapi_url=f"{PREFIX}/openapi.json" if settings.docs else None,
    )
    app.state.settings = settings
    app.include_router(health_router, prefix=PREFIX)
    for router in (PROTECTED_ROUTERS if routers is None else routers):
        app.include_router(router, prefix=PREFIX, dependencies=[Depends(require_token)],
                           responses=TOKEN_RESPONSES)

    # The last added runs first: the write log sees every answer, the
    # rate limit's 429s included, and the rate limit runs before routing
    # and the token check.
    app.add_middleware(RateLimitMiddleware, clock=clock)
    app.add_middleware(AuditLogMiddleware)
    return app
