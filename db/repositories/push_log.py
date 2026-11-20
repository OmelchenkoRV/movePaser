"""
push_log: one row per push event, so each event is sent once (FR-5.7,
FR-5.9).

A row is inserted as pending when the push step first sees the event. It
becomes sent when ntfy accepts the message, and stays pending after a
failed attempt, so the next push step tries again. A pending row older
than the event window becomes failed. The key names the event:
'snapshot:<uuid>' for a change to a listing,
'match:<listing_a>:<listing_b>:<confidence>' for a match (FR-5.8),
'check_failing:<listing_id>:<London date>' for the daily "check failing"
alert (FR-2.13), and 'backoff:<until>:<HTTP status>' for the alert that
the watchlist paused after Rightmove refused a check (NFR-2), with
<until> the end of the pause in UTC, as 20261118T1515Z.

Rows older than 90 days are purged by the nightly cleanup (NFR-6).

Works on one connection, so the push step can claim pending rows with
FOR UPDATE SKIP LOCKED and hold them while it sends.
"""
import logging
from datetime import date, datetime, timezone
from typing import Dict, List, Optional, Sequence, Tuple

import asyncpg

logger = logging.getLogger(__name__)

# The push look-back (FR-5.7): events older than this are not pushed,
# and a pending row older than this becomes failed. A setting
# (push.look_back_days, db/app_settings.py); this is its default.
EVENT_WINDOW_DAYS = 7

SNAPSHOT_PREFIX = "snapshot:"
MATCH_PREFIX = "match:"
CHECK_FAILING_PREFIX = "check_failing:"
BACKOFF_PREFIX = "backoff:"
ALERT_PREFIXES = (CHECK_FAILING_PREFIX, BACKOFF_PREFIX)
PUSHED_PREFIXES = (SNAPSHOT_PREFIX, MATCH_PREFIX, *ALERT_PREFIXES)

_KEY_TIME = "%Y%m%dT%H%MZ"


def snapshot_key(snapshot_id: str) -> str:
    return f"{SNAPSHOT_PREFIX}{snapshot_id}"


def check_failing_key(listing_id: str, day: date) -> str:
    """One "check failing" alert per listing and London day."""
    return f"{CHECK_FAILING_PREFIX}{listing_id}:{day.isoformat()}"


def check_failing_listing(event_key: str) -> str:
    return event_key[len(CHECK_FAILING_PREFIX):].split(":", 1)[0]


def backoff_key(until: datetime, http_status: Optional[int]) -> str:
    """One back-off alert per pause."""
    return f"{BACKOFF_PREFIX}{until.astimezone(timezone.utc):{_KEY_TIME}}:{http_status or ''}"


def parse_backoff_key(event_key: str) -> Optional[Dict]:
    """{'event_key', 'until', 'http_status'} from a back-off key, or None
    when the key is not one."""
    if not event_key.startswith(BACKOFF_PREFIX):
        return None
    until, _, status = event_key[len(BACKOFF_PREFIX):].partition(":")
    try:
        when = datetime.strptime(until, _KEY_TIME).replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return {"event_key": event_key, "until": when, "http_status": int(status) if status.isdigit() else None}


class PushLogRepository:
    def __init__(self, conn: asyncpg.Connection):
        self.conn = conn

    async def record(self, events: Sequence[Tuple[str, str]], channel: str = "ntfy") -> List[str]:
        """Insert (event_key, title) pairs as pending; returns the keys that
        were new. A key already present is left as it is."""
        if not events:
            return []
        rows = await self.conn.fetch(
            """INSERT INTO push_log (event_key, title, channel)
               SELECT k, t, $3 FROM unnest($1::text[], $2::text[]) AS e(k, t)
               ON CONFLICT (event_key) DO NOTHING
               RETURNING event_key""",
            [k for k, _ in events],
            [t for _, t in events],
            channel,
        )
        return [r["event_key"] for r in rows]

    async def has_pending(self, prefixes=PUSHED_PREFIXES, channel: str = "ntfy") -> bool:
        """Whether any row of the given kinds waits to be sent."""
        return await self.conn.fetchval(
            """SELECT EXISTS (
                   SELECT 1 FROM push_log
                   WHERE status = 'pending' AND channel = $2
                     AND split_part(event_key, ':', 1) || ':' = ANY($1::text[])
               )""",
            list(prefixes),
            channel,
        )

    async def expire(self, older_than_days: int) -> int:
        """Give up on pending rows older than the event window."""
        result = await self.conn.execute(
            """UPDATE push_log SET status = 'failed'
               WHERE status = 'pending'
                 AND created_at < now() - make_interval(days => $1)""",
            older_than_days,
        )
        return int(result.split()[-1])

    async def claim_pending(self, prefixes=PUSHED_PREFIXES, channel: str = "ntfy") -> List[str]:
        """Pending keys of the given kinds, oldest first, locked for this
        transaction. Rows another push step holds are skipped."""
        rows = await self.conn.fetch(
            """SELECT event_key FROM push_log
               WHERE status = 'pending' AND channel = $2
                 AND split_part(event_key, ':', 1) || ':' = ANY($1::text[])
               ORDER BY created_at, event_key
               FOR UPDATE SKIP LOCKED""",
            list(prefixes),
            channel,
        )
        return [r["event_key"] for r in rows]

    async def mark_sent(self, event_key: str, title: str, attempts: int) -> None:
        await self.conn.execute(
            """UPDATE push_log
               SET status = 'sent', sent_at = now(), title = $2, attempts = attempts + $3
               WHERE event_key = $1""",
            event_key, title, attempts,
        )

    async def mark_attempted(self, event_key: str, attempts: int) -> None:
        await self.conn.execute(
            "UPDATE push_log SET attempts = attempts + $2 WHERE event_key = $1",
            event_key, attempts,
        )

    async def mark_failed(self, event_key: str, attempts: int = 0) -> None:
        await self.conn.execute(
            "UPDATE push_log SET status = 'failed', attempts = attempts + $2 WHERE event_key = $1",
            event_key, attempts,
        )
