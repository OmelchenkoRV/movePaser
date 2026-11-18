"""
push_log: one row per push event, so each event is sent once (FR-5.7,
FR-5.9).

A row is inserted as pending when the push step first sees the event. It
becomes sent when ntfy accepts the message, and stays pending after a
failed attempt, so the next push step tries again. A pending row older
than the event window becomes failed. The key names the event:
'snapshot:<uuid>' for a change to a listing, and
'match:<listing_a>:<listing_b>:<confidence>' for a match (FR-5.8).

Works on one connection, so the push step can claim pending rows with
FOR UPDATE SKIP LOCKED and hold them while it sends.
"""
import logging
from typing import List, Sequence, Tuple

import asyncpg

logger = logging.getLogger(__name__)

SNAPSHOT_PREFIX = "snapshot:"
MATCH_PREFIX = "match:"
PUSHED_PREFIXES = (SNAPSHOT_PREFIX, MATCH_PREFIX)


def snapshot_key(snapshot_id: str) -> str:
    return f"{SNAPSHOT_PREFIX}{snapshot_id}"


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
