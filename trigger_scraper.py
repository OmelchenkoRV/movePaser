"""
Trigger Scraper Task - PostgreSQL Queue Version

Replaces: trigger_scraper.py (Celery version)

Usage:
    python trigger_scraper_pg.py
"""
import asyncio
from workers.task_queue import trigger_scraper, get_task_status



async def main():
    print("=" * 80)
    print("Triggering Scraper Task (PostgreSQL Queue)")
    print("=" * 80)

    # Enqueue scraper task
    task_id = await trigger_scraper(priority=0)

    print(f"\n[OK] Scraper task enqueued!")
    print(f"  Task ID: {task_id}")

    # Get task status
    status = await get_task_status(task_id)

    if status:
        print(f"  Status: {status['status']}")
        print(f"  Scheduled: {status['scheduled_for']}")
        print(f"  Max retries: {status['max_retries']}")

    print("\nTask will be processed by next available worker.")
    print("Monitor progress: Check task_queue and processed_events tables")
    print("=" * 80)


if __name__ == '__main__':
    asyncio.run(main())
