"""
Task Queue Management for PostgreSQL-based worker system

Functions to enqueue tasks, check status, and manage the task queue.
Replaces Celery .delay() and .apply_async() methods.
"""
import asyncpg
import json
import logging
from typing import Dict, Any, Optional, List
from datetime import datetime
from db.config import DB_CONFIG
from utils.task_deduplication import is_task_pending

logger = logging.getLogger(__name__)


async def enqueue_task(
    task_type: str,
    task_payload: Dict[str, Any],
    priority: int = 0,
    scheduled_for: Optional[datetime] = None,
    max_retries: int = 3,
    expires_at: Optional[datetime] = None,
    check_duplicate: bool = True
) -> Optional[int]:
    """
    Enqueue a task and notify workers via LISTEN/NOTIFY

    Replaces: Celery's task.delay() and task.apply_async()

    Args:
        task_type: Type of task ('scraper', 'geocoding', 'email', 'image')
        task_payload: Task parameters as dict
        priority: Task priority (higher = more urgent), default 0
        scheduled_for: Delayed execution time (None = execute now)
        max_retries: Maximum retry attempts, default 3
        expires_at: Task expiration time (TTL)
        check_duplicate: Check for duplicate pending/processing tasks (default True)

    Returns:
        Task ID (integer) if enqueued, None if duplicate exists

    Example:
        # Immediate execution
        task_id = await enqueue_task('scraper', {})

        # Delayed execution
        task_id = await enqueue_task(
            'geocoding',
            {},
            scheduled_for=datetime.utcnow() + timedelta(minutes=10)
        )

        # High priority
        task_id = await enqueue_task('email', {'minutes': 60}, priority=10)

        # Allow duplicates (skip deduplication)
        task_id = await enqueue_task('scraper', {}, check_duplicate=False)
    """
    conn = await asyncpg.connect(**DB_CONFIG)

    try:
        # Dedup goes through utils.task_deduplication.is_task_pending
        # so the EXISTS SQL contract (which statuses count as "in
        # flight") lives in one place. Prior to consolidation this
        # site had its own copy of the EXISTS query, and a status
        # rename ('processing' -> 'claimed') left it filtering on a
        # value that the schema CHECK constraint no longer allows -
        # so dedup silently never matched in-flight claimed tasks.
        if check_duplicate and await is_task_pending(conn, task_type, task_payload):
            logger.warning(
                "Duplicate task detected - skipping",
                extra={"task_type": task_type, "task_payload": task_payload},
            )
            return None

        # Insert task into queue
        # The trigger will automatically send NOTIFY when inserted
        task_id = await conn.fetchval(
            """
            INSERT INTO task_queue (
                task_type, task_payload, priority,
                scheduled_for, max_retries, expires_at
            )
            VALUES ($1, $2, $3, COALESCE($4, now()), $5, $6)
            RETURNING id
            """,
            task_type,
            json.dumps(task_payload),
            priority,
            scheduled_for,
            max_retries,
            expires_at
        )

        logger.info(f"Enqueued task: {task_type} (ID: {task_id})")
        print(f"[TASK QUEUE] [OK] Enqueued task #{task_id}: {task_type} (priority={priority})")

        return task_id

    finally:
        await conn.close()


async def get_task_status(task_id: int) -> Optional[Dict[str, Any]]:
    """
    Get task status and details

    Args:
        task_id: Task ID

    Returns:
        Dict with task details or None if not found
    """
    conn = await asyncpg.connect(**DB_CONFIG)

    try:
        task = await conn.fetchrow("""
            SELECT
                id, task_type, status, priority,
                retry_count, max_retries,
                claimed_by, claimed_at,
                created_at, scheduled_for,
                error_message
            FROM task_queue
            WHERE id = $1
        """, task_id)

        if not task:
            return None

        return dict(task)

    finally:
        await conn.close()


async def cancel_task(task_id: int) -> bool:
    """
    Cancel a pending task

    Args:
        task_id: Task ID

    Returns:
        True if task was cancelled, False if not found or already completed/failed
    """
    conn = await asyncpg.connect(**DB_CONFIG)

    try:
        result = await conn.execute("""
            UPDATE task_queue
            SET status = 'failed',
                error_message = 'Task cancelled by user'
            WHERE id = $1
              AND status IN ('pending', 'claimed')
        """, task_id)

        # Parse result like "UPDATE 1" or "UPDATE 0"
        updated = int(result.split()[-1]) if result else 0

        if updated > 0:
            print(f"[TASK QUEUE] [OK] Cancelled task #{task_id}")
            return True
        else:
            print(f"[TASK QUEUE] Task #{task_id} not found or already completed")
            return False

    finally:
        await conn.close()


async def get_pending_tasks(
    task_type: Optional[str] = None,
    limit: int = 100
) -> List[Dict[str, Any]]:
    """
    Get pending tasks

    Args:
        task_type: Filter by task type (None = all types)
        limit: Maximum number of tasks to return

    Returns:
        List of pending task dicts
    """
    conn = await asyncpg.connect(**DB_CONFIG)

    try:
        if task_type:
            tasks = await conn.fetch("""
                SELECT
                    id, task_type, task_payload, priority,
                    retry_count, created_at, scheduled_for
                FROM task_queue
                WHERE status = 'pending'
                  AND task_type = $1
                  AND scheduled_for <= now()
                ORDER BY priority DESC, created_at ASC
                LIMIT $2
            """, task_type, limit)
        else:
            tasks = await conn.fetch("""
                SELECT
                    id, task_type, task_payload, priority,
                    retry_count, created_at, scheduled_for
                FROM task_queue
                WHERE status = 'pending'
                  AND scheduled_for <= now()
                ORDER BY priority DESC, created_at ASC
                LIMIT $1
            """, limit)

        return [dict(task) for task in tasks]

    finally:
        await conn.close()


async def get_queue_stats() -> Dict[str, Any]:
    """
    Get task queue statistics

    Returns:
        Dict with queue statistics
    """
    conn = await asyncpg.connect(**DB_CONFIG)

    try:
        stats = await conn.fetchrow("""
            SELECT
                COUNT(*) as total_tasks,
                COUNT(*) FILTER (WHERE status = 'pending') as pending,
                COUNT(*) FILTER (WHERE status = 'claimed') as claimed,
                COUNT(*) FILTER (WHERE status = 'completed') as completed,
                COUNT(*) FILTER (WHERE status = 'failed') as failed,
                COUNT(DISTINCT task_type) as task_types,
                COUNT(DISTINCT claimed_by) FILTER (WHERE status = 'claimed') as active_workers
            FROM task_queue
        """)

        return dict(stats)

    finally:
        await conn.close()


async def get_stats_by_type() -> List[Dict[str, Any]]:
    """
    Get task statistics grouped by task type

    Returns:
        List of dicts with per-type statistics
    """
    conn = await asyncpg.connect(**DB_CONFIG)

    try:
        stats = await conn.fetch("""
            SELECT
                task_type,
                COUNT(*) as total,
                COUNT(*) FILTER (WHERE status = 'pending') as pending,
                COUNT(*) FILTER (WHERE status = 'claimed') as claimed,
                COUNT(*) FILTER (WHERE status = 'completed') as completed,
                COUNT(*) FILTER (WHERE status = 'failed') as failed
            FROM task_queue
            GROUP BY task_type
            ORDER BY total DESC
        """)

        return [dict(row) for row in stats]

    finally:
        await conn.close()


async def cleanup_old_tasks(older_than_days: int = 7) -> int:
    """
    Clean up old completed/failed tasks

    Args:
        older_than_days: Delete tasks older than this many days

    Returns:
        Number of tasks deleted
    """
    conn = await asyncpg.connect(**DB_CONFIG)

    try:
        result = await conn.execute(f"""
            DELETE FROM task_queue
            WHERE status IN ('completed', 'failed')
              AND created_at < now() - interval '{older_than_days} days'
        """)

        # Parse result like "DELETE 42"
        deleted_count = int(result.split()[-1]) if result else 0

        print(f"[TASK QUEUE] [OK] Cleaned up {deleted_count} old tasks")

        return deleted_count

    finally:
        await conn.close()


async def cleanup_expired_tasks() -> int:
    """
    Mark expired tasks as failed

    Returns:
        Number of tasks marked as expired
    """
    conn = await asyncpg.connect(**DB_CONFIG)

    try:
        result = await conn.execute("""
            UPDATE task_queue
            SET status = 'failed',
                error_message = 'Task expired (TTL exceeded)'
            WHERE status IN ('pending', 'claimed')
              AND expires_at IS NOT NULL
              AND expires_at < now()
        """)

        # Parse result like "UPDATE 5"
        expired_count = int(result.split()[-1]) if result else 0

        if expired_count > 0:
            print(f"[TASK QUEUE] [OK] Marked {expired_count} tasks as expired")

        return expired_count

    finally:
        await conn.close()


# ═══════════════════════════════════════════════════════════════
# Convenience functions for triggering specific tasks
# ═══════════════════════════════════════════════════════════════

async def trigger_scraper(priority: int = 0, allow_duplicate: bool = False) -> Optional[int]:
    """
    Trigger scraper task

    Replaces: from workers.scraper_tasks import run_scraper; run_scraper.delay()

    Args:
        priority: Task priority (default 0)
        allow_duplicate: Allow duplicate scraper tasks (default False)

    Returns:
        Task ID if enqueued, None if duplicate exists

    Note:
        Automatically triggers geocoding → email chain when scraper completes
    """
    return await enqueue_task(
        'scraper',
        {'auto_trigger_geocoding': True},  # Enable automatic task chaining
        priority=priority,
        check_duplicate=not allow_duplicate
    )


async def trigger_geocoding(priority: int = 0) -> int:
    """
    Trigger geocoding task

    Replaces: from workers.geocoding_run import reverse_geocode_missing_postcodes;
              reverse_geocode_missing_postcodes.delay()

    Args:
        priority: Task priority (default 0)

    Returns:
        Task ID

    Note:
        Automatically triggers email notification when geocoding completes
    """
    return await enqueue_task(
        'geocoding',
        {'auto_trigger_email': True},  # Enable automatic email notification
        priority=priority
    )


async def trigger_email(minutes: int = 1440, priority: int = 5) -> int:
    """
    Trigger email notification task

    Uses: from workers.email import send_new_snapshots_notification;
          via task queue system

    Args:
        minutes: Time window in minutes for new properties (default 1440 = 24 hours)
        priority: Task priority (default 5, higher than scraper/geocoding)

    Returns:
        Task ID
    """
    return await enqueue_task('email', {'minutes': minutes}, priority=priority)


async def trigger_floorplan_download(listing_id: str, floorplan_urls: List[str], priority: int = 0) -> Optional[int]:
    """FR-7.15: queue a floorplan task for these floorplan URLs of the
    listing. None when the same task is already waiting."""
    return await enqueue_task(
        'floorplans',
        {'listing_id': listing_id, 'floorplan_urls': list(floorplan_urls)},
        priority=priority
    )


async def trigger_embedding(listing_id: str, priority: int = 0) -> Optional[int]:
    """FR-7.8, FR-7.12: queue an embedding task for the listing's stored
    photos. None when the same task is already waiting."""
    return await enqueue_task('embedding', {'listing_id': listing_id}, priority=priority)


async def trigger_image_download(listing_id: str, image_urls: List[str], priority: int = 0) -> int:
    """
    Trigger image download task

    Replaces: from workers.image_tasks import download_property_images;
              download_property_images.delay(listing_id, image_urls)

    Args:
        listing_id: Property ID
        image_urls: List of image URLs to download
        priority: Task priority (default 0)

    Returns:
        Task ID
    """
    return await enqueue_task(
        'image',
        {'listing_id': listing_id, 'image_urls': image_urls},
        priority=priority
    )
