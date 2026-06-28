"""
Task deduplication utilities

Prevents duplicate tasks from being enqueued in the task_queue.
"""
import asyncpg
import hashlib
import json
from typing import Dict, Any, Optional
import logging

logger = logging.getLogger(__name__)


def generate_task_hash(task_type: str, task_payload: Dict[str, Any]) -> str:
    """
    Generate a unique hash for a task based on type and payload

    Args:
        task_type: Type of task (e.g., 'scraper', 'geocoding')
        task_payload: Task payload dictionary

    Returns:
        SHA256 hash of task type + payload
    """
    # Create deterministic string representation
    # Sort keys to ensure consistent hashing
    payload_str = json.dumps(task_payload, sort_keys=True)
    task_str = f"{task_type}:{payload_str}"

    # Generate hash
    return hashlib.sha256(task_str.encode()).hexdigest()


async def is_task_pending(
    conn: asyncpg.Connection,
    task_type: str,
    task_payload: Dict[str, Any]
) -> bool:
    """
    Check if an identical task is already pending or processing

    Args:
        conn: Database connection
        task_type: Type of task
        task_payload: Task payload

    Returns:
        True if duplicate task exists, False otherwise
    """
    # Check for identical pending/processing tasks
    exists = await conn.fetchval("""
        SELECT EXISTS(
            SELECT 1
            FROM task_queue
            WHERE task_type = $1
              AND task_payload = $2
              AND status IN ('pending', 'processing')
        )
    """, task_type, task_payload)

    return exists


async def enqueue_task_deduplicated(
    conn: asyncpg.Connection,
    task_type: str,
    task_payload: Dict[str, Any],
    priority: int = 0,
    max_retries: int = 3
) -> Optional[int]:
    """
    Enqueue a task with deduplication check

    Args:
        conn: Database connection
        task_type: Type of task
        task_payload: Task payload
        priority: Task priority
        max_retries: Maximum retry attempts

    Returns:
        Task ID if enqueued, None if duplicate exists
    """
    # Check if duplicate exists
    if await is_task_pending(conn, task_type, task_payload):
        logger.info("Duplicate task detected: %s with payload %s - skipping", task_type, task_payload)
        return None

    # Enqueue task
    task_id = await conn.fetchval("""
        INSERT INTO task_queue (task_type, task_payload, priority, max_retries)
        VALUES ($1, $2, $3, $4)
        RETURNING id
    """, task_type, task_payload, priority, max_retries)

    logger.info("Task enqueued: %s (ID: %s)", task_type, task_id)
    return task_id


async def remove_duplicate_tasks(conn: asyncpg.Connection) -> int:
    """
    Remove duplicate pending tasks, keeping the oldest one

    Args:
        conn: Database connection

    Returns:
        Number of duplicate tasks removed
    """
    # Find and delete duplicates
    removed = await conn.execute("""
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
    """)

    # Parse result: "DELETE N"
    count = int(removed.split()[-1]) if removed else 0
    logger.info("Removed %s duplicate pending tasks", count)
    return count


async def get_duplicate_tasks(conn: asyncpg.Connection) -> list:
    """
    Get list of duplicate pending tasks

    Args:
        conn: Database connection

    Returns:
        List of duplicate task groups
    """
    duplicates = await conn.fetch("""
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
    """)

    return [dict(row) for row in duplicates]
