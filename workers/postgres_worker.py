"""
PostgreSQL-based Worker using LISTEN/NOTIFY

Replaces Celery + Redis with PostgreSQL's built-in pub/sub system.
Workers listen on PostgreSQL channels and process tasks from task_queue table.

Shutdown (SIGTERM from `docker compose stop` or `down`): the worker stops
claiming tasks at once, waits up to SHUTDOWN_GRACE_SECONDS for the tasks
it is running, then cancels what is left and puts those tasks back to
pending, so the next worker runs them as soon as it starts. Only then are
its connections closed. The grace is under the container's
stop_grace_period (docker-compose.yml), so the process exits before
Docker kills it.
"""
import asyncpg
import asyncio
import uuid
import json
import signal
from datetime import datetime
import logging
from typing import Callable, Dict, Optional, Set
from db.config import DB_CONFIG

logger = logging.getLogger(__name__)

# How often the worker polls for tasks a notification missed.
POLL_INTERVAL_SECONDS = 60
# How long a stopping worker waits for its running tasks before it cancels
# them: under the container's stop_grace_period of 30 s.
SHUTDOWN_GRACE_SECONDS = 20
# How long a cancelled task gets to put itself back to pending.
CANCEL_WAIT_SECONDS = 5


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
        self.stopping = False                     # set by stop(): claim nothing more
        self.shutdown_event = asyncio.Event()
        self._in_flight: Set[asyncio.Task] = set()     # tasks started by a notification
        self.log = logging.LoggerAdapter(logger, extra={"worker_id": worker_id})

    async def start(self):
        """Start worker - connects to PostgreSQL and listens for tasks"""


        # Create connection pool for task processing
        self.pool = await asyncpg.create_pool(**DB_CONFIG, min_size=2, max_size=10)
        self.log.info("Created connection pool")

        # Dedicated connection for LISTEN (must not be used for other queries)
        self.listener_conn = await asyncpg.connect(**DB_CONFIG)
        self.log.info("Created listener connection")

        # Listen on multiple channels (one per task type)
        for task_type in self.task_handlers.keys():
            channel = f'task_{task_type}'
            await self.listener_conn.add_listener(channel, self._on_notification)
            self.log.info("Listening on channel: %s", {channel})

        self.running = True

        # Poll for tasks on startup (recover missed notifications)
        self.log.info("Polling for pending tasks...")
        await self._poll_all_pending_tasks()

        if not self.stopping:
            self.log.info("Worker ready")

        # Keep listener connection alive and poll periodically. The wait
        # ends early when shutdown starts.
        try:
            while self.running and not await self._shutdown_within(POLL_INTERVAL_SECONDS):
                await self._recover_stuck_claimed_tasks()  # Reset tasks claimed too long ago
                await self._poll_all_pending_tasks()  # Backup polling for missed notifications
        except asyncio.CancelledError:
            self.log.info("Worker cancelled")
            raise

    async def _shutdown_within(self, seconds: float) -> bool:
        """Wait up to `seconds`; True when shutdown started meanwhile."""
        try:
            await asyncio.wait_for(self.shutdown_event.wait(), seconds)
            return True
        except asyncio.TimeoutError:
            return self.stopping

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

        if self.stopping:
            return
        self.log.info("Notification: %s, task #%s",task_type, task_id)

        # Process the task (async, don't block listener). Kept until it
        # ends, so stop() can wait for it.
        task = asyncio.create_task(self._claim_and_process_task(task_type))
        self._in_flight.add(task)
        task.add_done_callback(self._in_flight.discard)

    async def _claim_and_process_task(self, task_type: str):
        """
        Atomically claim and process a task

        Args:
            task_type: Type of task to claim ('scraper', 'geocoding', etc.)
        """
        if self.stopping:
            return
        async with self.pool.acquire() as conn:
            # Atomic claim via the claim_next_task PG function (Alembic
            # 015). The contract (FOR UPDATE SKIP LOCKED, priority/
            # created_at ordering, scheduled_for gate) lives in the
            # function definition - this site is just a thin call.
            task = await conn.fetchrow(
                "SELECT * FROM claim_next_task($1, $2)",
                self.worker_id, task_type,
            )

            if not task:
                # No pending tasks (another worker claimed it first)
                return

            task_id = task['id']
            task_payload = json.loads(task['task_payload']) if task['task_payload'] else {}

            self.log.info("Claimed task #%s: %s", task_id, task_type)

            # Process the task
            start_time = datetime.utcnow()
            event_id = uuid.uuid4()

            try:
                # Call task handler (pass task_id for chain support)
                handler = self.task_handlers[task_type]
                try:
                    result = await handler(task_payload, task_id=task_id)
                except asyncio.CancelledError:
                    await self._release(conn, task_id)
                    raise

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

                self.log.info("Completed task #%s in %s ms", task_id, duration_ms)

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
                    self.log.error(
                        "Task failed permanently: %s",
                        error_msg,
                        extra={
                            "task_id": task_id,
                            "retry_count": new_retry_count,
                            "max_retries": task['max_retries'],
                        },
                    )

                else:
                    # Retry - reset to pending with exponential backoff
                    backoff_minutes = 5 * (2 ** (new_retry_count - 1))  # 5, 10, 20 minutes
                    await conn.execute("""
                        UPDATE task_queue
                        SET status = 'pending',
                            retry_count = $1,
                            claimed_by = NULL,
                            claimed_at = NULL,
                            scheduled_for = now() + make_interval(mins => $3)
                        WHERE id = $2
                    """, new_retry_count, task_id, backoff_minutes)

                    status = 'partial'
                    self.log.warning(
                        "Task will retry",
                        extra={
                            "task_id": task_id,
                            "backoff_minutes": backoff_minutes,
                            "retry_count": new_retry_count,
                            "max_retries": task['max_retries'],
                        },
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

    async def _release(self, conn: asyncpg.Connection, task_id: int):
        """Put a task cancelled by shutdown back to pending, unclaimed and
        due now, without counting a retry: it did not fail."""
        try:
            await conn.execute("""
                UPDATE task_queue
                SET status = 'pending', claimed_by = NULL, claimed_at = NULL, scheduled_for = now()
                WHERE id = $1 AND status = 'claimed'
            """, task_id)
            self.log.warning("Shutdown: task #%s put back to pending", task_id, extra={"task_id": task_id})
        except Exception as e:      # the recovery of stuck tasks resets it later
            self.log.error("Shutdown: task #%s left claimed", task_id,
                           extra={"task_id": task_id, "error": type(e).__name__})

    async def _recover_stuck_claimed_tasks(self, timeout_minutes: int = 120):
        """
        Reset tasks that have been claimed but not completed within timeout.

        A scraper run should never take more than 2 hours. If a task is still
        claimed after that, the worker process that claimed it has died silently
        (OOM kill, container restart, etc.) and the task must be returned to
        pending so it can be retried.
        """
        if self.stopping:
            return
        async with self.pool.acquire() as conn:
            result = await conn.execute("""
                UPDATE task_queue
                SET status        = 'pending',
                    claimed_by    = NULL,
                    claimed_at    = NULL,
                    scheduled_for = now()
                WHERE status = 'claimed'
                  AND claimed_at < now() - make_interval(mins => $1)
            """, timeout_minutes)
            recovered = int(result.split()[-1]) if result else 0
            if recovered:
                self.log.info("Reset %s stuck claimed task(s) (%s>min)", recovered, timeout_minutes)

    async def _poll_all_pending_tasks(self):
        """Poll for pending tasks of all types (backup for missed notifications)"""
        for task_type in self.task_handlers.keys():
            if self.stopping:
                return
            # Check if there are pending tasks and process one
            await self._claim_and_process_task(task_type)

    async def stop(self, main: Optional[asyncio.Task] = None):
        """Graceful shutdown: claim nothing more, let the running tasks end
        (main is the start() task, which may be running one), cancel what
        is still running after SHUTDOWN_GRACE_SECONDS, then close the
        connections, so nothing uses the pool after it closes."""
        self.log.info("Shutting down...")
        self.stopping = True
        self.running = False
        self.shutdown_event.set()       # wakes the poll loop

        running = {t for t in (main, *self._in_flight) if t is not None and not t.done()}
        if running:
            _, late = await asyncio.wait(running, timeout=SHUTDOWN_GRACE_SECONDS)
            if late:
                self.log.warning("Shutdown: cancelling %s running task(s) after %s s",
                                 len(late), SHUTDOWN_GRACE_SECONDS)
                for task in late:
                    task.cancel()
                await asyncio.wait(late, timeout=CANCEL_WAIT_SECONDS)

        # Close listener connection
        if self.listener_conn:
            await self.listener_conn.close()
            self.log.info("Closed listener connection")

        # Close connection pool
        if self.pool:
            await self.pool.close()
            self.log.info("Closed connection pool")

        self.log.info("Shutdown complete")

    def setup_signal_handlers(self):
        """Setup graceful shutdown on SIGINT/SIGTERM. Through the event loop,
        so a signal wakes it at once: a handler set with signal.signal()
        runs only when the loop next wakes for something else, up to a
        poll interval later, and Docker kills the process before that."""
        loop = asyncio.get_running_loop()

        def signal_handler(sig: signal.Signals):
            self.log.info("Received signal %s", sig.name)
            self.shutdown_event.set()

        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, signal_handler, sig)
            except NotImplementedError:     # Windows: no loop signal handlers
                signal.signal(sig, lambda number, frame: loop.call_soon_threadsafe(
                    signal_handler, signal.Signals(number)))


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
    signalled = asyncio.create_task(worker.shutdown_event.wait())

    # Wait for a shutdown signal, or for start() to fail: a worker that
    # could not start (the database down at boot) must end the process,
    # so the container restarts, rather than leave it up doing nothing.
    await asyncio.wait({worker_task, signalled}, return_when=asyncio.FIRST_COMPLETED)
    signalled.cancel()
    await worker.stop(worker_task)
    if worker_task.done() and not worker_task.cancelled() and worker_task.exception() is not None:
        raise worker_task.exception()
