"""
PostgreSQL-based Worker using LISTEN/NOTIFY

Replaces Celery + Redis with PostgreSQL's built-in pub/sub system.
Workers listen on PostgreSQL channels and process tasks from task_queue table.
"""
import asyncpg
import asyncio
import uuid
import json
import signal
from datetime import datetime
from typing import Dict, Callable, Optional
from db.config import DB_CONFIG


class PostgresWorker:
    """Worker that processes tasks using PostgreSQL LISTEN/NOTIFY"""

    def __init__(self, worker_id: str, task_handlers: Dict[str, Callable]):
        """
        Initialize PostgreSQL worker

        Args:
            worker_id: Unique identifier for this worker instance
            task_handlers: Dict mapping task_type to async handler function
                          Example: {'scraper': scraper_handler, 'geocoding': geocoding_handler}
        """
        self.worker_id = worker_id
        self.task_handlers = task_handlers
        self.pool: Optional[asyncpg.Pool] = None
        self.listener_conn: Optional[asyncpg.Connection] = None
        self.running = False
        self.shutdown_event = asyncio.Event()

    async def start(self):
        """Start worker - connects to PostgreSQL and listens for tasks"""
        print(f"[{self.worker_id}] Starting PostgreSQL worker...")

        # Create connection pool for task processing
        self.pool = await asyncpg.create_pool(**DB_CONFIG, min_size=2, max_size=10)
        print(f"[{self.worker_id}] Created connection pool")

        # Dedicated connection for LISTEN (must not be used for other queries)
        self.listener_conn = await asyncpg.connect(**DB_CONFIG)
        print(f"[{self.worker_id}] Created listener connection")

        # Listen on multiple channels (one per task type)
        for task_type in self.task_handlers.keys():
            channel = f'task_{task_type}'
            await self.listener_conn.add_listener(channel, self._on_notification)
            print(f"[{self.worker_id}] Listening on channel: {channel}")

        self.running = True

        # Poll for tasks on startup (recover missed notifications)
        print(f"[{self.worker_id}] Polling for pending tasks...")
        await self._poll_all_pending_tasks()

        print(f"[{self.worker_id}] [OK] Worker ready")

        # Keep listener connection alive and poll periodically
        try:
            while self.running:
                await asyncio.sleep(60)  # Periodic health check
                await self._recover_stuck_claimed_tasks()  # Reset tasks claimed too long ago
                await self._poll_all_pending_tasks()  # Backup polling for missed notifications
        except asyncio.CancelledError:
            print(f"[{self.worker_id}] Worker cancelled")

    async def _on_notification(self, connection, pid, channel, payload):
        """
        Called when NOTIFY is received

        Args:
            connection: PostgreSQL connection
            pid: Process ID that sent notification
            channel: Channel name (e.g., 'task_scraper')
            payload: Task ID as string
        """
        task_type = channel.replace('task_', '')
        task_id = payload

        print(f"[{self.worker_id}] [NOTIFY] Notification: {task_type} task #{task_id}")

        # Process the task (async, don't block listener)
        asyncio.create_task(self._claim_and_process_task(task_type))

    async def _claim_and_process_task(self, task_type: str):
        """
        Atomically claim and process a task

        Args:
            task_type: Type of task to claim ('scraper', 'geocoding', etc.)
        """
        async with self.pool.acquire() as conn:
            # Atomic claim: UPDATE + RETURNING with FOR UPDATE SKIP LOCKED
            # This prevents race conditions when multiple workers try to claim the same task
            task = await conn.fetchrow("""
                UPDATE task_queue
                SET status = 'claimed',
                    claimed_by = $1,
                    claimed_at = now()
                WHERE id = (
                    SELECT id FROM task_queue
                    WHERE task_type = $2
                      AND status = 'pending'
                      AND scheduled_for <= now()
                    ORDER BY priority DESC, created_at ASC
                    LIMIT 1
                    FOR UPDATE SKIP LOCKED
                )
                RETURNING id, task_type, task_payload, retry_count, max_retries
            """, self.worker_id, task_type)

            if not task:
                # No pending tasks (another worker claimed it first)
                return

            task_id = task['id']
            task_payload = json.loads(task['task_payload']) if task['task_payload'] else {}

            print(f"[{self.worker_id}] [CLAIM] Claimed task #{task_id}: {task_type}")

            # Process the task
            start_time = datetime.utcnow()
            event_id = uuid.uuid4()

            try:
                # Call task handler (pass task_id for chain support)
                handler = self.task_handlers[task_type]
                result = await handler(task_payload, task_id=task_id)

                # Calculate duration
                duration_ms = int((datetime.utcnow() - start_time).total_seconds() * 1000)

                # Mark as completed
                await conn.execute("""
                    UPDATE task_queue
                    SET status = 'completed'
                    WHERE id = $1
                """, task_id)

                # Record in processed_events for audit trail
                await conn.execute(
                    """
                    INSERT INTO processed_events (
                        event_id, event_type, worker_name, event_payload,
                        processing_status, duration_ms
                    )
                    VALUES ($1, $2, $3, $4, $5, $6)
                    """,
                    event_id, task_type, self.worker_id,
                    json.dumps({'task_id': task_id, 'result': result}),
                    'success', duration_ms
                )

                print(f"[{self.worker_id}] [OK] Completed task #{task_id} in {duration_ms}ms")

            except Exception as e:
                error_msg = str(e)
                duration_ms = int((datetime.utcnow() - start_time).total_seconds() * 1000)

                # Increment retry count
                new_retry_count = task['retry_count'] + 1

                if new_retry_count >= task['max_retries']:
                    # Max retries exceeded - mark as permanently failed
                    await conn.execute("""
                        UPDATE task_queue
                        SET status = 'failed',
                            retry_count = $1,
                            error_message = $2
                        WHERE id = $3
                    """, new_retry_count, error_msg, task_id)

                    status = 'failed'
                    print(
                        f"[{self.worker_id}] [FAIL] Task #{task_id} failed permanently "
                        f"({new_retry_count}/{task['max_retries']}): {error_msg}"
                    )
                else:
                    # Retry - reset to pending with exponential backoff
                    backoff_minutes = 5 * (2 ** (new_retry_count - 1))  # 5, 10, 20 minutes
                    await conn.execute(f"""
                        UPDATE task_queue
                        SET status = 'pending',
                            retry_count = $1,
                            claimed_by = NULL,
                            claimed_at = NULL,
                            scheduled_for = now() + interval '{backoff_minutes} minutes'
                        WHERE id = $2
                    """, new_retry_count, task_id)

                    status = 'partial'
                    print(
                        f"[{self.worker_id}] [RETRY] Task #{task_id} will retry in "
                        f"{backoff_minutes}min ({new_retry_count}/{task['max_retries']})"
                    )

                # Record failure in processed_events
                await conn.execute(
                    """
                    INSERT INTO processed_events (
                        event_id, event_type, worker_name, event_payload,
                        processing_status, duration_ms, error_message
                    )
                    VALUES ($1, $2, $3, $4, $5, $6, $7)
                    """,
                    event_id, task_type, self.worker_id,
                    json.dumps({'task_id': task_id}),
                    status, duration_ms, error_msg
                )

    async def _recover_stuck_claimed_tasks(self, timeout_minutes: int = 120):
        """
        Reset tasks that have been claimed but not completed within timeout.

        A scraper run should never take more than 2 hours. If a task is still
        claimed after that, the worker process that claimed it has died silently
        (OOM kill, container restart, etc.) and the task must be returned to
        pending so it can be retried.
        """
        async with self.pool.acquire() as conn:
            result = await conn.execute(f"""
                UPDATE task_queue
                SET status        = 'pending',
                    claimed_by    = NULL,
                    claimed_at    = NULL,
                    scheduled_for = now()
                WHERE status = 'claimed'
                  AND claimed_at < now() - interval '{timeout_minutes} minutes'
            """)
            recovered = int(result.split()[-1]) if result else 0
            if recovered:
                print(f"[{self.worker_id}] [WATCHDOG] Reset {recovered} stuck claimed task(s) (>{timeout_minutes}min)")

    async def _poll_all_pending_tasks(self):
        """Poll for pending tasks of all types (backup for missed notifications)"""
        for task_type in self.task_handlers.keys():
            # Check if there are pending tasks and process one
            await self._claim_and_process_task(task_type)

    async def stop(self):
        """Graceful shutdown"""
        print(f"[{self.worker_id}] Shutting down...")
        self.running = False

        # Close listener connection
        if self.listener_conn:
            await self.listener_conn.close()
            print(f"[{self.worker_id}] Closed listener connection")

        # Close connection pool
        if self.pool:
            await self.pool.close()
            print(f"[{self.worker_id}] Closed connection pool")

        print(f"[{self.worker_id}] [OK] Shutdown complete")

    def setup_signal_handlers(self):
        """Setup graceful shutdown on SIGINT/SIGTERM"""
        def signal_handler(sig, frame):
            print(f"\n[{self.worker_id}] Received signal {sig}")
            self.shutdown_event.set()

        signal.signal(signal.SIGINT, signal_handler)
        signal.signal(signal.SIGTERM, signal_handler)


async def run_worker_with_shutdown(worker: PostgresWorker):
    """
    Run worker with graceful shutdown support

    Args:
        worker: PostgresWorker instance
    """
    # Setup signal handlers
    worker.setup_signal_handlers()

    # Start worker in background
    worker_task = asyncio.create_task(worker.start())

    # Wait for shutdown signal
    await worker.shutdown_event.wait()

    # Stop worker
    await worker.stop()

    # Cancel worker task
    worker_task.cancel()
    try:
        await worker_task
    except asyncio.CancelledError:
        pass
