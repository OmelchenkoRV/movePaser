"""
The bearer token check and the rate limit (FR-10.3).

require_token is a dependency of every route but /api/health. The token
is compared in constant time. A missing or wrong token gets 401 with
`WWW-Authenticate: Bearer`; when API_TOKEN is not configured, every
protected route answers 503, so the API fails closed.

RateLimitMiddleware lets each client address make RATE_LIMIT requests in
any RATE_WINDOW_SECONDS, the health check included, and answers the rest
with 429 and Retry-After. It runs before the token check, so it also
limits token guessing. Only allowed requests count, so a client that keeps
sending while refused gets through again a minute after its last allowed
request. The client address is the one uvicorn takes from Caddy's
X-Forwarded-For (run_api.py). The counts live in the process: the API runs
as one process, and a restart clears them.

A refused client is logged once, when it reaches the limit, and once more
with the number refused when it is let through again, so a flood does not
flood the logs.
"""
import hmac
import logging
import math
import time
from collections import deque
from typing import Callable, Deque, Dict, Optional

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from api.settings import RATE_LIMIT, RATE_WINDOW_SECONDS

logger = logging.getLogger(__name__)

_bearer = HTTPBearer(auto_error=False, description="The API_TOKEN of the deployment")


async def require_token(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer),
) -> None:
    expected = request.app.state.settings.token
    if not expected:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "The API token is not configured")
    given = credentials.credentials if credentials is not None else ""
    if not hmac.compare_digest(given.encode(), expected.encode()):
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "A valid bearer token is required",
            headers={"WWW-Authenticate": "Bearer"},
        )


def client_address(scope: Scope) -> str:
    client = scope.get("client")
    return client[0] if client else "unknown"


class RateLimitMiddleware:
    # Forget clients with no recent request once this many are tracked.
    _PRUNE_ABOVE = 1024

    def __init__(
        self,
        app: ASGIApp,
        limit: int = RATE_LIMIT,
        window: float = RATE_WINDOW_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.app = app
        self.limit = limit
        self.window = window
        self.clock = clock
        self._hits: Dict[str, Deque[float]] = {}
        self._refused: Dict[str, int] = {}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        client = client_address(scope)
        retry_after = self._check(client, self.clock())
        if retry_after is None:
            await self.app(scope, receive, send)
            return
        response = JSONResponse(
            {"detail": "Too many requests"},
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            headers={"Retry-After": str(retry_after)},
        )
        await response(scope, receive, send)

    def _check(self, client: str, now: float) -> Optional[int]:
        """Count the request and return None, or return the seconds to
        wait when the client is at the limit."""
        if len(self._hits) > self._PRUNE_ABOVE:
            self._prune(now)
        hits = self._hits.setdefault(client, deque())
        while hits and hits[0] <= now - self.window:
            hits.popleft()
        if len(hits) < self.limit:
            hits.append(now)
            refused = self._refused.pop(client, 0)
            if refused:
                logger.info("API rate limit lifted", extra={"client": client, "refused": refused})
            return None
        refused = self._refused.get(client, 0) + 1
        self._refused[client] = refused
        if refused == 1:
            logger.warning(
                "API rate limit reached",
                extra={"client": client, "limit": self.limit, "window_seconds": self.window},
            )
        return max(1, math.ceil(hits[0] + self.window - now))

    def _prune(self, now: float) -> None:
        stale = [c for c, hits in self._hits.items() if not hits or hits[-1] <= now - self.window]
        for client in stale:
            del self._hits[client]
