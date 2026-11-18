"""
ntfy provider (FR-5.2, FR-5.9, FR-5.10, NFR-15).

Publishes one message as JSON to the server root, so "£" and arrows need
no header encoding. The topic is an argument, never read here: only the
caller reads NTFY_TOPIC, so a per-user version can pass each user's topic.

A request that fails for a reason that may pass (no connection, timeout,
HTTP 429 or 5xx) is retried 3 times, after 2, 4 and 8 seconds. Any other
HTTP error is final for this attempt. publish() never raises: it returns
a PublishResult, and the caller keeps the event unsent for the next push
step.
"""
import asyncio
import logging
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Iterable, Optional

import aiohttp

logger = logging.getLogger(__name__)

RETRIES = 3
BACKOFF_SECONDS = (2, 4, 8)
TIMEOUT_SECONDS = 10


@dataclass
class PublishResult:
    ok: bool
    attempts: int
    http_status: Optional[int] = None
    error: Optional[str] = None

    @property
    def retryable(self) -> bool:
        """True when a later attempt may succeed without any change:
        the server was unreachable, overloaded or rate limiting."""
        return not self.ok and (self.http_status is None or self.http_status == 429 or self.http_status >= 500)


class NtfyClient:
    """Posts messages to one ntfy server."""

    def __init__(
        self,
        base_url: str,
        token: Optional[str] = None,
        session: Optional[aiohttp.ClientSession] = None,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
        timeout_seconds: float = TIMEOUT_SECONDS,
    ):
        self.url = base_url.rstrip("/") + "/"
        self.token = token
        self.session = session
        self.sleep = sleep
        self.timeout = aiohttp.ClientTimeout(total=timeout_seconds)

    async def publish(
        self,
        topic: str,
        title: str,
        message: str,
        priority: int = 3,
        tags: Iterable[str] = (),
        click: Optional[str] = None,
    ) -> PublishResult:
        body = {"topic": topic, "title": title, "message": message, "priority": priority}
        if tags:
            body["tags"] = list(tags)
        if click:
            body["click"] = click
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"

        own_session = self.session is None
        session = self.session or aiohttp.ClientSession()
        try:
            result = PublishResult(ok=False, attempts=0)
            for attempt in range(RETRIES + 1):
                if attempt:
                    await self.sleep(BACKOFF_SECONDS[attempt - 1])
                result = await self._post_once(session, body, headers, attempt + 1)
                if result.ok or not result.retryable:
                    return result
            return result
        finally:
            if own_session:
                await session.close()

    async def _post_once(self, session, body, headers, attempt: int) -> PublishResult:
        try:
            async with session.post(self.url, json=body, headers=headers, timeout=self.timeout) as resp:
                if 200 <= resp.status < 300:
                    return PublishResult(ok=True, attempts=attempt, http_status=resp.status)
                text = (await resp.text())[:200]
                return PublishResult(ok=False, attempts=attempt, http_status=resp.status,
                                     error=f"HTTP {resp.status}: {text.strip()}")
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            return PublishResult(ok=False, attempts=attempt,
                                 error=f"{type(e).__name__}: {e}" if str(e) else type(e).__name__)
