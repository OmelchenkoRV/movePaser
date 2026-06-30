"""
Task deduplication utilities.

Single source of truth for the question "is an identical task already
in flight on the task_queue?". `workers.task_queue.enqueue_task`
delegates here so the dedup SQL contract lives in exactly one place.

The two `*_duplicate_tasks` admin functions are kept as ops helpers
(callable from one-off cleanup scripts / psql wrappers) even though no
worker calls them on the hot path - they're cheap to maintain and
genuinely useful when an operator needs to inspect or prune the queue.
"""
import asyncpg
import json
from typing import Any, Dict

import logging

logger = logging.getLogger(__name__)


async def is_task_pending(
    conn: asyncpg.Connection,
    task_type: str,
    task_payload: Dict[str, Any],
) -> bool:
    """
    Check if an identical task is already pending or claimed (in flight).

    The status filter MUST include 'claimed' as well as 'pending' - the
    worker flips a task to 'claimed' the instant it picks it up, and a
    duplicate enqueued while a worker is mid-process would otherwise
    slip past dedup. The CHECK constraint on task_queue.status is
    ('pending', 'claimed', 'completed', 'failed'); we want both
    in-flight states.

    Payload comparison is JSONB-aware (asyncpg encodes the dict
    parameter to JSONB), so payload `{"a": 1, "b": 2}` matches
    `{"b": 2, "a": 1}` thanks to Postgres' canonical JSONB form.
    """
    return await conn.fetchval(
        """
        SELECT EXISTS(
            SELECT 1
            FROM task_queue
            WHERE task_type = $1
              AND task_payload = $2
              AND status IN ('pending', 'claimed')
        )
        """,
        task_type,
        json.dumps(task_payload),
    )


async def remove_duplicate_tasks(conn: asyncpg.Connection) -> int:
    """
    Remove duplicate pending tasks, keeping the oldest one.

    Admin / cleanup helper. Not called on the hot path.
    """
    removed = await conn.execute(
        """
        DELETE FROM task_queue
        WHERE id IN (
            SELECT id
            FROM (
                SELECT id,
                       ROW_NUMBER() OVER (
                           PARTITION BY task_type, task_payload::text
                           ORDER BY created_at ASC
                       ) as row_num
                FROM task_queue
                WHERE status = 'pending'
            ) as ranked
            WHERE row_num > 1
        )
        """
    )

    count = int(removed.split()[-1]) if removed else 0
    logger.info("Removed %s duplicate pending tasks", count)
    return count


async def get_duplicate_tasks(conn: asyncpg.Connection) -> list:
    """
    Get list of duplicate pending tasks, grouped by (task_type, payload).

    Admin / visibility helper. Not called on the hot path.
    """
    duplicates = await conn.fetch(
        """
        SELECT task_type,
               task_payload,
               COUNT(*) as duplicate_count,
               MIN(id) as first_task_id,
               MAX(id) as last_task_id
        FROM task_queue
        WHERE status = 'pending'
        GROUP BY task_type, task_payload::text
        HAVING COUNT(*) > 1
        ORDER BY duplicate_count DESC
        """
    )

    return [dict(row) for row in duplicates]
