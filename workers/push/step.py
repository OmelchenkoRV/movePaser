"""
The push step (FR-5.1, FR-5.7, FR-5.9, FR-5.10): runs at the end of every
scraper task, targeted or daily.

1. Find the new snapshots of watched houses: written after the house was
   added to the watchlist, within the look-back (7 days by default, the
   setting push.look_back_days, FR-10.4), and not yet in
   push_log. Nothing is filtered by change type. Find the new matches
   that involve a watched house the same way (FR-5.8).
2. Record each as a pending push_log row, so it is sent once even if
   another scraper task finishes meanwhile. The watchlist check records
   its own alerts the same way, "check failing" (FR-2.13) and the
   back-off (NFR-2), and runs this step to send them.
3. Send every pending row, oldest first, rebuilding the message from the
   database for rows left from an earlier step. A listing that joins a
   watched house by a match gets one push, the match's: the "new
   listing" push of its first snapshot is folded into it and marked sent
   without sending (AC-4). A sent row is marked
   sent. A failed one stays pending for the next step; when ntfy is
   unreachable or refuses our token, the rest wait too.

Configuration comes from the environment and is read only here (NFR-15):
NTFY_URL, NTFY_TOPIC and NTFY_TOKEN. The look-back and the flag phrases
come from app_settings, read when the step starts (db/app_settings.py). Without a topic the step logs a
warning and does nothing. The step never raises into the scrape: its
caller logs any exception and carries on.
"""
import logging
import os
from dataclasses import dataclass
from typing import Any, Dict, Optional

import asyncpg

from db.config import DB_CONFIG
from db.repositories.app_settings import load_app_settings
from db.repositories.push_log import (
    BACKOFF_PREFIX, CHECK_FAILING_PREFIX, MATCH_PREFIX, SNAPSHOT_PREFIX, PushLogRepository,
    check_failing_listing, parse_backoff_key, snapshot_key,
)
from db.repositories.watchlist import WatchlistRepository
from workers.push.content import (
    PushMessage, build_backoff_push, build_check_failing_push, build_match_push, build_push, other_side,
)
from workers.push.ntfy import NtfyClient

logger = logging.getLogger(__name__)

# HTTP statuses that mean every message would fail the same way: the
# token is missing, wrong or lacks write access to the topic.
_AUTH_FAILURES = {401, 403}


@dataclass(frozen=True)
class PushSettings:
    url: Optional[str]
    topic: Optional[str]
    token: Optional[str]

    @classmethod
    def from_env(cls) -> "PushSettings":
        def env(name: str) -> Optional[str]:
            value = os.environ.get(name, "").strip()
            return value or None
        return cls(url=env("NTFY_URL"), topic=env("NTFY_TOPIC"), token=env("NTFY_TOKEN"))


def _new_stats() -> Dict[str, Any]:
    return {"new": 0, "sent": 0, "folded": 0, "failed": 0, "pending": 0, "expired": 0, "skipped": None}


async def run_push_step(
    settings: Optional[PushSettings] = None,
    client: Optional[NtfyClient] = None,
) -> Dict[str, Any]:
    """Push every new change to a watched house. Returns counters:
    new (events found), sent, failed (given up), pending (left for the
    next step), expired, and skipped (a reason when nothing was done)."""
    settings = settings or PushSettings.from_env()
    if not settings.topic or not settings.url:
        missing = "NTFY_TOPIC" if not settings.topic else "NTFY_URL"
        logger.warning(
            "Watchlist pushes are off: %s is not set", missing,
            extra={"missing": missing},
        )
        return {**_new_stats(), "skipped": f"{missing.lower()}_not_set"}

    client = client or NtfyClient(settings.url, settings.token)
    pool = await asyncpg.create_pool(**DB_CONFIG, min_size=1, max_size=2)
    try:
        return await _push(pool, settings.topic, client)
    finally:
        await pool.close()


async def _push(pool: asyncpg.Pool, topic: str, client: NtfyClient) -> Dict[str, Any]:
    stats = _new_stats()
    watchlist = WatchlistRepository(pool)
    settings = await load_app_settings(pool)
    look_back, flags = settings.push_look_back_days, settings.flag_phrases

    messages: Dict[str, PushMessage] = {}
    events: Dict[str, Dict[str, Any]] = {}
    for event in await watchlist.new_snapshot_events(look_back):
        key = snapshot_key(event["snapshot_id"])
        events[key] = event
        messages[key] = build_push(event, flags)
    for event in await watchlist.new_match_events(look_back):
        events[event["event_key"]] = event
        messages[event["event_key"]] = build_match_push(event)

    async with pool.acquire() as conn:
        log = PushLogRepository(conn)
        stats["expired"] = await log.expire(look_back)
        new_keys = await log.record([(key, msg.title) for key, msg in messages.items()])
    stats["new"] = len(new_keys)

    async with pool.acquire() as conn:
        async with conn.transaction():
            log = PushLogRepository(conn)
            pending = await log.claim_pending()

            # Rows left unsent by an earlier step: rebuild their messages.
            missing = [key for key in pending if key not in messages]
            snapshot_ids = [k[len(SNAPSHOT_PREFIX):] for k in missing if k.startswith(SNAPSHOT_PREFIX)]
            for event in await watchlist.snapshot_events(snapshot_ids):
                key = snapshot_key(event["snapshot_id"])
                events[key] = event
                messages[key] = build_push(event, flags)
            for event in await watchlist.match_events([k for k in missing if k.startswith(MATCH_PREFIX)]):
                events[event["event_key"]] = event
                messages[event["event_key"]] = build_match_push(event)
            await _alert_messages(watchlist, missing, events, messages)

            # Send in the order the changes happened: changes to listings
            # first, then matches. Rows recorded in one step share their
            # created_at, so push_log's order is not enough.
            pending.sort(key=_send_order(events))

            # A listing that joined a watched house by a match in this step:
            # the match push announces it, so its first snapshot is not
            # pushed on its own.
            joined = {other_side(events[k])["listing_id"] for k in pending
                      if k.startswith(MATCH_PREFIX) and k in events and events[k]["confidence"] == "MATCH"}
            for key in [k for k in pending if k.startswith(SNAPSHOT_PREFIX) and k in events]:
                event = events[key]
                if not event.get("has_previous") and event["listing_id"] in joined:
                    await log.mark_sent(key, f"(in the match push) {messages[key].title}", 0)
                    pending.remove(key)
                    stats["folded"] += 1
                    logger.info("Push folded into the match push",
                                extra={"event_key": key, "listing_id": event["listing_id"]})

            for index, key in enumerate(pending):
                message = messages.get(key)
                if message is None:
                    # The snapshot is gone, its house is no longer watched,
                    # or the failing checks have recovered.
                    await log.mark_failed(key)
                    stats["failed"] += 1
                    logger.info("Push dropped: the event no longer applies", extra={"event_key": key})
                    continue

                result = await client.publish(
                    topic, message.title, message.message,
                    priority=message.priority, tags=message.tags, click=message.click,
                )
                listing_id = events[key].get("listing_id") or events[key].get("listing_id_a")
                if result.ok:
                    await log.mark_sent(key, message.title, result.attempts)
                    stats["sent"] += 1
                    logger.info(
                        "Push sent",
                        extra={"event_key": key, "listing_id": listing_id,
                               "priority": message.priority, "title": message.title},
                    )
                    continue

                logger.warning(
                    "Push failed; the event stays unsent for the next push step",
                    extra={"event_key": key, "listing_id": listing_id, "http_status": result.http_status,
                           "error": result.error, "attempts": result.attempts},
                )
                if result.retryable or result.http_status in _AUTH_FAILURES:
                    # Every other message would fail the same way.
                    await log.mark_attempted(key, result.attempts)
                    stats["pending"] = len(pending) - index
                    break
                # The server refused this message itself; retrying cannot help.
                await log.mark_failed(key, result.attempts)
                stats["failed"] += 1

    logger.info("Push step complete", extra={k: v for k, v in stats.items() if v is not None})
    return stats


async def _alert_messages(
    watchlist: WatchlistRepository,
    keys,
    events: Dict[str, Dict[str, Any]],
    messages: Dict[str, PushMessage],
) -> None:
    """Build the pending alerts among `keys`: "check failing" from the
    listing's current state, so one whose checks recovered is dropped, and
    the back-off from its key."""
    failing = {}
    for key in keys:
        if key.startswith(CHECK_FAILING_PREFIX):
            failing.setdefault(check_failing_listing(key), []).append(key)
        elif key.startswith(BACKOFF_PREFIX):
            event = parse_backoff_key(key)
            if event is not None:
                events[key] = event
                messages[key] = build_backoff_push(event)
    for event in await watchlist.failing_check_events(sorted(failing)):
        for key in failing.get(event["listing_id"], []):
            events[key] = {**event, "event_key": key}
            messages[key] = build_check_failing_push(event)


def _send_order(events: Dict[str, Dict[str, Any]]):
    """Sort key for pending event keys: unknown first (they are dropped),
    then snapshots by time, then matches by time, then alerts."""
    def key(event_key: str):
        event = events.get(event_key)
        if event is None:
            return (0, "", event_key)
        if event_key.startswith(SNAPSHOT_PREFIX):
            return (1, str(event["created_at"]), event_key)
        if event_key.startswith(MATCH_PREFIX):
            return (2, str(event["updated_at"]), event_key)
        return (3, "", event_key)
    return key
