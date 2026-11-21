"""
PostgreSQL-Based Task Scheduler

Provides cron-like scheduling for background tasks using PostgreSQL.
Supports task chains (sequential execution).
"""
import asyncio
import asyncpg
import json
import logging
from typing import Optional
from db.config import DB_CONFIG
from utils.task_deduplication import is_task_pending

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


class TaskScheduler:
    """
    PostgreSQL-based task scheduler

    Features:
    - Cron-like scheduling (minute, hour, day, month, weekday)
    - Interval-based scheduling (every N seconds)
    - Task chains (sequential execution)
    - Enable/disable schedules
    """

    def __init__(self, check_interval: int = 60):
        """
        Initialize scheduler

        Args:
            check_interval: How often to check for scheduled tasks (seconds)
        """
        self.check_interval = check_interval
        self.pool: Optional[asyncpg.Pool] = None
        self.running = False
        self._stopped = asyncio.Event()     # set by stop(): ends the wait between checks

    async def start(self):
        """Start the scheduler"""
        logger.info("Starting task scheduler...")

        # Create connection pool
        self.pool = await asyncpg.create_pool(**DB_CONFIG, min_size=2, max_size=5)

        # Ensure scheduled_tasks table exists
        async with self.pool.acquire() as conn:
            exists = await conn.fetchval("""
                SELECT EXISTS (
                    SELECT FROM information_schema.tables
                    WHERE table_name = 'scheduled_tasks'
                )
            """)

            if not exists:
                logger.error("scheduled_tasks table does not exist! Run migrations first.")
                logger.error("Execute: alembic upgrade head")
                return

        self.running = True
        logger.info(f"Scheduler started. Checking every {self.check_interval} seconds.")

        # Main scheduler loop
        while self.running:
            try:
                await self._check_and_enqueue_tasks()
            except Exception as e:
                logger.error(f"Scheduler error: {e}", exc_info=True)

            # Wait before next check; stop() ends the wait at once
            try:
                await asyncio.wait_for(self._stopped.wait(), self.check_interval)
            except asyncio.TimeoutError:
                pass

    async def _check_and_enqueue_tasks(self):
        """Check for tasks due to run and enqueue them"""
        async with self.pool.acquire() as conn:
            # Find all scheduled tasks that are due
            tasks = await conn.fetch("""
                SELECT id, name, task_type, task_payload,
                       next_task_type, next_task_payload,
                       priority, max_retries, next_run_at,
                       schedule_type
                FROM scheduled_tasks
                WHERE enabled = true
                  AND next_run_at IS NOT NULL
                  AND next_run_at <= now()
                ORDER BY next_run_at ASC
            """)

            if not tasks:
                logger.debug("No scheduled tasks due")
                return

            logger.info(f"Found {len(tasks)} scheduled task(s) due to run")

            # Process each scheduled task
            for task in tasks:
                try:
                    await self._enqueue_scheduled_task(conn, task)
                except Exception as e:
                    logger.error(f"Failed to enqueue scheduled task {task['name']}: {e}")

    async def _enqueue_scheduled_task(self, conn: asyncpg.Connection, schedule: dict):
        """
        Enqueue a scheduled task to the task queue

        Args:
            conn: Database connection
            schedule: Scheduled task record
        """
        schedule_id = schedule['id']
        schedule_name = schedule['name']
        task_type = schedule['task_type']
        task_payload = schedule['task_payload']
        priority = schedule['priority']
        max_retries = schedule['max_retries']
        next_task_type = schedule.get('next_task_type')
        next_task_payload = schedule.get('next_task_payload')

        # An interval schedule is not enqueued again while its previous
        # task is still pending or claimed (FR-2.12): a watchlist check
        # can run longer than its 15-minute interval, and the worker would
        # otherwise start a second one beside it. The skipped run counts
        # as no run; the schedule moves on by one interval. Cron schedules
        # are unchanged.
        if schedule.get('schedule_type') == 'interval':
            payload = json.loads(task_payload) if isinstance(task_payload, str) else (task_payload or {})
            if await is_task_pending(conn, task_type, payload):
                logger.info(
                    "[SCHEDULER] Skipping %s: its previous task is still pending or claimed",
                    schedule_name,
                )
                await conn.execute("""
                    UPDATE scheduled_tasks
                    SET next_run_at = now() + make_interval(secs => interval_seconds)
                    WHERE id = $1
                """, schedule_id)
                return

        logger.info(f"[SCHEDULER] Enqueueing task: {schedule_name} (type: {task_type})")

        # Insert task into task_queue
        task_id = await conn.fetchval("""
            INSERT INTO task_queue (
                task_type, task_payload, priority, max_retries
            )
            VALUES ($1, $2, $3, $4)
            RETURNING id
        """, task_type, task_payload, priority, max_retries)

        logger.info(f"[SCHEDULER] Enqueued task #{task_id}: {schedule_name}")

        # If this task has a next task (task chain), record it
        if next_task_type:
            await conn.execute("""
                INSERT INTO task_chains (
                    parent_task_id, next_task_type, next_task_payload,
                    priority, max_retries
                )
                VALUES ($1, $2, $3, $4, $5)
            """, task_id, next_task_type, next_task_payload or {}, priority, max_retries)

            logger.info(f"[SCHEDULER] Task chain: {task_type} -> {next_task_type}")

            # Special case: If next task is geocoding, add email as the final step
            if next_task_type == 'geocoding':
                # Create a placeholder task chain entry for geocoding -> email
                # This will be resolved when geocoding task is enqueued
                logger.info("[SCHEDULER] Note: Geocoding will trigger email notification upon completion")

        # Send NOTIFY to wake up workers
        await conn.execute(f"NOTIFY task_{task_type}, '{task_id}'")

        # Update schedule: set last_run_at and calculate next_run_at
        await conn.execute("SELECT update_next_run_time($1)", schedule_id)

        # Log the next scheduled run
        next_run = await conn.fetchval(
            "SELECT next_run_at FROM scheduled_tasks WHERE id = $1",
            schedule_id
        )
        logger.info(f"[SCHEDULER] Next run for '{schedule_name}': {next_run}")

    async def stop(self):
        """Stop the scheduler. A check in progress ends first: the pool
        closes once its connection is released, and the loop then ends."""
        logger.info("Stopping scheduler...")
        self.running = False
        self._stopped.set()

        if self.pool:
            await self.pool.close()

        logger.info("Scheduler stopped")


async def run_scheduler_until(scheduler: TaskScheduler, stop_event: asyncio.Event):
    """Run the scheduler until stop_event is set (the worker's shutdown),
    then stop it, so the process can exit when the worker has stopped.

    A crash of the scheduler is raised, which ends the process as before.
    A scheduler that returns on its own (no scheduled_tasks table) leaves
    the worker running."""
    run = asyncio.create_task(scheduler.start())
    stopping = asyncio.create_task(stop_event.wait())
    done, _ = await asyncio.wait({run, stopping}, return_when=asyncio.FIRST_COMPLETED)
    if run in done:
        stopping.cancel()
        run.result()
        return
    await scheduler.stop()
    try:
        await asyncio.wait_for(run, timeout=10)
    except asyncio.TimeoutError:
        logger.warning("Scheduler did not stop within 10 s; cancelled")


async def handle_task_completion(task_id: int):
    """
    Handle task completion and trigger next task in chain if exists

    This should be called by task handlers after successful completion.

    Args:
        task_id: ID of the completed task
    """
    conn = await asyncpg.connect(**DB_CONFIG)

    try:
        # Check if this task has a next task in the chain
        chains = await conn.fetch("""
            SELECT next_task_type, next_task_payload, priority, max_retries
            FROM task_chains
            WHERE parent_task_id = $1
        """, task_id)

        if not chains:
            return

        logger.info(f"[CHAIN] Task #{task_id} completed. Triggering {len(chains)} chained task(s).")

        # Enqueue all chained tasks
        for chain in chains:
            next_task_type = chain['next_task_type']
            next_task_payload = chain['next_task_payload']
            priority = chain['priority']
            max_retries = chain['max_retries']

            # Parse JSON payload if it's a string
            import json
            if isinstance(next_task_payload, str):
                next_task_payload_dict = json.loads(next_task_payload)
            else:
                next_task_payload_dict = next_task_payload

            # Insert next task
            next_task_id = await conn.fetchval("""
                INSERT INTO task_queue (
                    task_type, task_payload, priority, max_retries
                )
                VALUES ($1, $2, $3, $4)
                RETURNING id
            """, next_task_type, next_task_payload, priority, max_retries)

            logger.info(f"[CHAIN] Enqueued chained task #{next_task_id}: {next_task_type}")

            # Send NOTIFY
            await conn.execute(f"NOTIFY task_{next_task_type}, '{next_task_id}'")

            # Special handling for email task - add default payload if needed
            if next_task_type == 'email' and not next_task_payload_dict.get('minutes'):
                logger.info("[CHAIN] Adding default 'minutes' parameter to email task")
                await conn.execute("""
                    UPDATE task_queue
                    SET task_payload = jsonb_set(task_payload, '{minutes}', '1440')
                    WHERE id = $1
                """, next_task_id)

            # Special chain extension: If next task is geocoding (from scraper), add email as next step
            if next_task_type == 'geocoding':
                logger.info("[CHAIN] Extending chain: geocoding -> email")
                await conn.execute("""
                    INSERT INTO task_chains (
                        parent_task_id, next_task_type, next_task_payload,
                        priority, max_retries
                    )
                    VALUES ($1, 'email', '{"minutes": 1440}', $2, $3)
                """, next_task_id, priority, max_retries)
                logger.info("[CHAIN] Full chain: scraper -> geocoding -> email")

        # Delete the chain records (they've been processed)
        await conn.execute("DELETE FROM task_chains WHERE parent_task_id = $1", task_id)

    finally:
        await conn.close()


# For backward compatibility and easy imports
__all__ = ['TaskScheduler', 'handle_task_completion']
