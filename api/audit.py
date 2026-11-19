"""
The log of every write (FR-10.3).

Every POST, PUT, PATCH and DELETE is logged once it is answered, with its
route, status and outcome: INFO when it succeeded, WARNING when it was
refused (no token, invalid input, unknown route), ERROR when it failed.
The route is the template, such as /api/watchlist/{listing_id}, so log
queries can group by it; the listing ID itself is in `path`. A route can
name what its command did in request.state.result (added, not_watched,
limit_reached ...), which is logged as `result`.

A read is logged only when it is refused for its token or fails. Requests
refused by the rate limit are not logged here: the limiter logs each
client once (security.py).

Nothing from the request's headers or body is logged, so the token never
reaches the log.
"""
import logging
import time

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from api.security import client_address

logger = logging.getLogger(__name__)

WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

_OUTCOMES = {401: "unauthorized", 404: "not_found", 422: "invalid", 503: "unavailable"}


def outcome_of(status: int) -> str:
    if status in _OUTCOMES:
        return _OUTCOMES[status]
    if status < 400:
        return "ok"
    return "rejected" if status < 500 else "error"


class AuditLogMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        started = time.perf_counter()
        response_status = 500          # if the app raises before it answers

        async def send_and_note_status(message: Message) -> None:
            nonlocal response_status
            if message["type"] == "http.response.start":
                response_status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_and_note_status)
        finally:
            self._log(scope, response_status, time.perf_counter() - started)

    @staticmethod
    def _log(scope: Scope, status: int, seconds: float) -> None:
        if status == 429:
            return
        method = scope.get("method", "")
        write = method in WRITE_METHODS
        if not write and status != 401 and status < 500:
            return
        if status >= 500:
            level = logging.ERROR
        elif status >= 400:
            level = logging.WARNING
        else:
            level = logging.INFO
        route = getattr(scope.get("route"), "path", None) or "unmatched"
        logger.log(
            level,
            "API write" if write else "API request refused" if status < 500 else "API request failed",
            extra={
                "method": method,
                "route": route,
                "path": scope.get("path", "")[:200],
                "status": status,
                "outcome": outcome_of(status),
                "result": (scope.get("state") or {}).get("result"),
                "client": client_address(scope),
                "duration_ms": round(seconds * 1000, 1),
            },
        )
