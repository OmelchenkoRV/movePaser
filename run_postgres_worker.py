"""
PostgreSQL Worker - Main Entry Point

Run this script to start a PostgreSQL-based worker that replaces Celery + Redis.
Worker listens on PostgreSQL channels and processes tasks from task_queue table.

Features:
- Task queue worker (LISTEN/NOTIFY)
- Scheduler (cron-like scheduled tasks)
- Task chains (sequential execution)

Usage:
    python run_postgres_worker.py
    python run_postgres_worker.py --no-scheduler  # Worker only, no scheduler

Multiple workers can run in parallel (only one should run scheduler):
    python run_postgres_worker.py &               # Worker 1 with scheduler
    python run_postgres_worker.py --no-scheduler & # Worker 2
    python run_postgres_worker.py --no-scheduler & # Worker 3
"""
import asyncio
import logging
import os
import sys
from workers.postgres_worker import PostgresWorker, run_worker_with_shutdown
from workers.task_handlers import TASK_HANDLERS
from workers.scheduler import TaskScheduler, run_scheduler_until


logger = logging.getLogger(__name__)


async def main():
    """Main entry point for PostgreSQL worker and scheduler"""

    # Setup logging FIRST so every event below (including the startup
    # event) lands in Loki via the python-json-logger pipeline.
    from utils.logging_config import setup_logging
    setup_logging()

    # NumPy and SciPy, loaded here before any task thread can race to load
    # them (workers/preload.py).
    from workers.preload import preload
    preload()

    # Generate unique worker ID
    worker_id = f"postgres_worker_{os.getpid()}"

    # Check if scheduler should be enabled
    enable_scheduler = '--no-scheduler' not in sys.argv

    # The old banner ("=" * 80 + 5 separate prints) collapses into a
    # single structured event. Grafana / LogQL queries can filter on
    # any of the extra fields (worker_id, scheduler, handlers) without
    # parsing the message text.
    logger.info(
        "PostgreSQL worker starting",
        extra={
            "worker_id": worker_id,
            "scheduler_enabled": enable_scheduler,
            "task_handlers": list(TASK_HANDLERS.keys()),
        },
    )

    # Create worker instance
    worker = PostgresWorker(
        worker_id=worker_id,
        task_handlers=TASK_HANDLERS
    )

    # Create scheduler instance (if enabled)
    scheduler = None
    if enable_scheduler:
        scheduler = TaskScheduler(check_interval=60)  # Check every 60 seconds
        logger.info(
            "Scheduler will check for tasks every 60 seconds",
            extra={"worker_id": worker_id, "check_interval_seconds": 60},
        )

    # Run worker with graceful shutdown support
    try:
        if enable_scheduler:
            # Run both worker and scheduler in parallel; the worker's
            # shutdown stops the scheduler too, so the process exits.
            await asyncio.gather(
                run_worker_with_shutdown(worker),
                run_scheduler_until(scheduler, worker.shutdown_event),
            )
        else:
            # Run worker only
            await run_worker_with_shutdown(worker)
    except KeyboardInterrupt:
        logger.info("Interrupted by user", extra={"worker_id": worker_id})
        if scheduler:
            await scheduler.stop()
    except Exception:
        # logger.exception captures the traceback automatically. We
        # intentionally do not re-raise: this is the top-level entry
        # point, the finally block handles the exit message, and the
        # process is about to terminate anyway.
        logger.exception(
            "Fatal worker error", extra={"worker_id": worker_id},
        )
        if scheduler:
            await scheduler.stop()
    finally:
        logger.info("Exiting", extra={"worker_id": worker_id})


if __name__ == '__main__':
    # Run the async main function
    asyncio.run(main())
