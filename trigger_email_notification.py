"""
Trigger Email Notification Task - PostgreSQL Queue Version

Replaces: trigger_email_notification.py (Celery version)

Usage:
    python trigger_email_pg.py [--minutes MINUTES]
"""
import asyncio
import argparse
from workers.task_queue import trigger_email, get_task_status


async def main():
    # Parse arguments
    parser = argparse.ArgumentParser(description='Trigger email notification task')
    parser.add_argument(
        '--minutes',
        type=int,
        default=1440,
        help='Time window in minutes for new properties (default: 1440 = 24 hours)'
    )
    args = parser.parse_args()

    print("=" * 80)
    print("Triggering Email Notification Task (PostgreSQL Queue)")
    print("=" * 80)
    print(f"Time window: {args.minutes} minutes")

    # Enqueue email task
    task_id = await trigger_email(minutes=args.minutes, priority=5)

    print(f"\n[OK] Email task enqueued!")
    print(f"  Task ID: {task_id}")

    # Get task status
    status = await get_task_status(task_id)

    if status:
        print(f"  Status: {status['status']}")
        print(f"  Priority: {status['priority']}")
        print(f"  Scheduled: {status['scheduled_for']}")
        print(f"  Max retries: {status['max_retries']}")

    print("\nTask will be processed by next available worker.")
    print("Monitor progress: Check task_queue and processed_events tables")
    print("=" * 80)


if __name__ == '__main__':
    asyncio.run(main())
