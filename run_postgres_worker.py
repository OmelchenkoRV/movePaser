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
import os
import sys
from workers.postgres_worker import PostgresWorker, run_worker_with_shutdown
from workers.task_handlers import TASK_HANDLERS
from workers.scheduler import TaskScheduler


async def main():
    """Main entry point for PostgreSQL worker and scheduler"""

    # Setup logging
    from utils.logging_config import setup_logging
    setup_logging()

    # Generate unique worker ID
    worker_id = f"postgres_worker_{os.getpid()}"

    # Check if scheduler should be enabled
    enable_scheduler = '--no-scheduler' not in sys.argv

    print("=" * 80)
    print("PostgreSQL Worker & Scheduler - Starting")
    print("=" * 80)
    print(f"Worker ID: {worker_id}")
    print(f"Task handlers: {list(TASK_HANDLERS.keys())}")
    print(f"Scheduler enabled: {enable_scheduler}")
    print("=" * 80)

    # Create worker instance
    worker = PostgresWorker(
        worker_id=worker_id,
        task_handlers=TASK_HANDLERS
    )

    # Create scheduler instance (if enabled)
    scheduler = None
    if enable_scheduler:
        scheduler = TaskScheduler(check_interval=60)  # Check every 60 seconds
        print("[SCHEDULER] Scheduler will check for tasks every 60 seconds")

    # Run worker with graceful shutdown support
    try:
        if enable_scheduler:
            # Run both worker and scheduler in parallel
            await asyncio.gather(
                run_worker_with_shutdown(worker),
                scheduler.start()
            )
        else:
            # Run worker only
            await run_worker_with_shutdown(worker)
    except KeyboardInterrupt:
        print(f"\n[{worker_id}] Interrupted by user")
        if scheduler:
            await scheduler.stop()
    except Exception as e:
        print(f"\n[{worker_id}] Error: {e}")
        import traceback
        traceback.print_exc()
        if scheduler:
            await scheduler.stop()
    finally:
        print(f"[{worker_id}] Exiting")


if __name__ == '__main__':
    # Run the async main function
    asyncio.run(main())
