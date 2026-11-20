"""
The task_payload of a scheduled_tasks row: the settings of one task
(FR-10.5), shown and changed by the settings routes (FR-10.6).

The scheduler copies a schedule's payload into each task it enqueues, so
a change applies from the next task: one already queued keeps the payload
it was queued with.

change_payload() reads the row FOR UPDATE, so two changes at once cannot
lose one another, and lets the caller check the whole new payload before
it is written: a payload the task would refuse is never stored.
"""
import json
from typing import Any, Callable, Dict, Optional

import asyncpg

# The watchlist check's schedule (Alembic 022).
WATCHLIST_SCHEDULE = "watchlist_check_15m"

REMOVE = object()   # change_payload() value: remove the key


def _decode(value: Any) -> Dict[str, Any]:
    if value is None:
        return {}
    return json.loads(value) if isinstance(value, str) else dict(value)


class ScheduleRepository:
    def __init__(self, pool: asyncpg.Pool):
        self.pool = pool

    async def payload(self, name: str) -> Optional[Dict[str, Any]]:
        """The schedule's task_payload, or None when there is no such schedule."""
        row = await self.pool.fetchrow("SELECT task_payload FROM scheduled_tasks WHERE name = $1", name)
        return None if row is None else _decode(row["task_payload"])

    async def change_payload(self, name: str, key: str, value: Any,
                             check: Callable[[Dict[str, Any]], None]) -> Optional[Dict[str, Any]]:
        """Set one key of the payload, or remove it when value is REMOVE.
        check(new_payload) raises ValueError to refuse the change: then
        nothing is written. Returns the new payload, or None when there is
        no such schedule."""
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                row = await conn.fetchrow(
                    "SELECT task_payload FROM scheduled_tasks WHERE name = $1 FOR UPDATE", name)
                if row is None:
                    return None
                payload = _decode(row["task_payload"])
                if value is REMOVE:
                    payload.pop(key, None)
                else:
                    payload[key] = value
                check(payload)
                await conn.execute("UPDATE scheduled_tasks SET task_payload = $2::jsonb WHERE name = $1",
                                   name, json.dumps(payload))
        return payload
