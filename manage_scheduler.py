"""
Scheduler Management CLI

Manage scheduled tasks in the PostgreSQL queue system.

Usage:
    python manage_scheduler.py list                    # List all scheduled tasks
    python manage_scheduler.py show <name>              # Show details of a schedule
    python manage_scheduler.py enable <name>            # Enable a schedule
    python manage_scheduler.py disable <name>           # Disable a schedule
    python manage_scheduler.py delete <name>            # Delete a schedule
    python manage_scheduler.py create-daily <name> <hour> <minute> <task_type> [--next-task <type>] [--priority <n>]
    python manage_scheduler.py create-interval <name> <seconds> <task_type>
"""
import asyncio
import asyncpg
import sys
import json
from typing import Optional
from db.config import DB_CONFIG


async def list_schedules():
    """List all scheduled tasks"""
    conn = await asyncpg.connect(**DB_CONFIG)

    try:
        schedules = await conn.fetch("""
            SELECT id, name, task_type, schedule_type,
                   cron_minute, cron_hour, cron_day, cron_month, cron_weekday,
                   interval_seconds,
                   next_task_type, priority, enabled,
                   last_run_at, next_run_at, run_count
            FROM scheduled_tasks
            ORDER BY id
        """)

        if not schedules:
            print("No scheduled tasks found.")
            return

        print("\n" + "=" * 120)
        print(f"{'ID':<5} {'Name':<30} {'Type':<12} {'Schedule':<20} {'Next Task':<15} {'Enabled':<8} {'Next Run':<20}")
        print("=" * 120)

        for s in schedules:
            schedule_str = ""
            if s['schedule_type'] == 'cron':
                schedule_str = f"{s['cron_minute']} {s['cron_hour']} {s['cron_day']} {s['cron_month']} {s['cron_weekday']}"
            elif s['schedule_type'] == 'interval':
                schedule_str = f"Every {s['interval_seconds']}s"

            next_task = s['next_task_type'] or '-'
            enabled = 'Yes' if s['enabled'] else 'No'
            next_run = s['next_run_at'].strftime('%Y-%m-%d %H:%M') if s['next_run_at'] else '-'

            print(f"{s['id']:<5} {s['name']:<30} {s['task_type']:<12} {schedule_str:<20} {next_task:<15} {enabled:<8} {next_run:<20}")

        print("=" * 120)
        print(f"\nTotal: {len(schedules)} scheduled task(s)\n")

    finally:
        await conn.close()


async def show_schedule(name: str):
    """Show details of a specific schedule"""
    conn = await asyncpg.connect(**DB_CONFIG)

    try:
        schedule = await conn.fetchrow("""
            SELECT * FROM scheduled_tasks WHERE name = $1
        """, name)

        if not schedule:
            print(f"Schedule not found: {name}")
            return

        print("\n" + "=" * 80)
        print(f"Schedule: {schedule['name']}")
        print("=" * 80)
        print(f"ID:              {schedule['id']}")
        print(f"Description:     {schedule['description'] or '(none)'}")
        print(f"Task Type:       {schedule['task_type']}")
        print(f"Task Payload:    {json.dumps(schedule['task_payload'], indent=2)}")
        print(f"Schedule Type:   {schedule['schedule_type']}")

        if schedule['schedule_type'] == 'cron':
            print(f"Cron Schedule:   {schedule['cron_minute']} {schedule['cron_hour']} {schedule['cron_day']} {schedule['cron_month']} {schedule['cron_weekday']}")
            print(f"                 (minute hour day month weekday)")
        elif schedule['schedule_type'] == 'interval':
            print(f"Interval:        Every {schedule['interval_seconds']} seconds")

        print(f"Next Task:       {schedule['next_task_type'] or '(none)'}")
        print(f"Next Payload:    {json.dumps(schedule['next_task_payload'], indent=2) if schedule['next_task_payload'] else '(none)'}")
        print(f"Priority:        {schedule['priority']}")
        print(f"Max Retries:     {schedule['max_retries']}")
        print(f"Enabled:         {schedule['enabled']}")
        print(f"Last Run:        {schedule['last_run_at'] or '(never)'}")
        print(f"Next Run:        {schedule['next_run_at'] or '(not scheduled)'}")
        print(f"Run Count:       {schedule['run_count']}")
        print(f"Created At:      {schedule['created_at']}")
        print(f"Updated At:      {schedule['updated_at']}")
        print("=" * 80 + "\n")

    finally:
        await conn.close()


async def enable_schedule(name: str):
    """Enable a schedule"""
    conn = await asyncpg.connect(**DB_CONFIG)

    try:
        result = await conn.execute("""
            UPDATE scheduled_tasks
            SET enabled = true
            WHERE name = $1
        """, name)

        if result == 'UPDATE 0':
            print(f"Schedule not found: {name}")
        else:
            # Recalculate next_run_at
            await conn.execute("SELECT update_next_run_time((SELECT id FROM scheduled_tasks WHERE name = $1))", name)
            print(f"[OK] Enabled schedule: {name}")

    finally:
        await conn.close()


async def disable_schedule(name: str):
    """Disable a schedule"""
    conn = await asyncpg.connect(**DB_CONFIG)

    try:
        result = await conn.execute("""
            UPDATE scheduled_tasks
            SET enabled = false
            WHERE name = $1
        """, name)

        if result == 'UPDATE 0':
            print(f"Schedule not found: {name}")
        else:
            print(f"[OK] Disabled schedule: {name}")

    finally:
        await conn.close()


async def delete_schedule(name: str):
    """Delete a schedule"""
    conn = await asyncpg.connect(**DB_CONFIG)

    try:
        result = await conn.execute("""
            DELETE FROM scheduled_tasks WHERE name = $1
        """, name)

        if result == 'DELETE 0':
            print(f"Schedule not found: {name}")
        else:
            print(f"[OK] Deleted schedule: {name}")

    finally:
        await conn.close()


async def create_daily_schedule(
    name: str,
    hour: int,
    minute: int,
    task_type: str,
    next_task: Optional[str] = None,
    priority: int = 0,
    description: str = ""
):
    """Create a daily scheduled task"""
    conn = await asyncpg.connect(**DB_CONFIG)

    try:
        # Insert schedule
        await conn.execute("""
            INSERT INTO scheduled_tasks (
                name, description, task_type, task_payload,
                schedule_type, cron_minute, cron_hour, cron_day, cron_month, cron_weekday,
                next_task_type, next_task_payload, priority, enabled
            )
            VALUES ($1, $2, $3, $4, 'cron', $5, $6, '*', '*', '*', $7, $8, $9, true)
        """, name, description, task_type, {}, str(minute), str(hour), next_task, {}, priority)

        # Calculate initial next_run_at
        await conn.execute("""
            UPDATE scheduled_tasks
            SET next_run_at = calculate_next_cron_run(
                cron_minute, cron_hour, cron_day, cron_month, cron_weekday, now()
            )
            WHERE name = $1
        """, name)

        next_run = await conn.fetchval("SELECT next_run_at FROM scheduled_tasks WHERE name = $1", name)

        print(f"[OK] Created daily schedule: {name}")
        print(f"     Task: {task_type}")
        print(f"     Time: {hour:02d}:{minute:02d} daily")
        if next_task:
            print(f"     Next Task: {next_task}")
        print(f"     Next Run: {next_run}")

    finally:
        await conn.close()


async def create_interval_schedule(
    name: str,
    seconds: int,
    task_type: str,
    priority: int = 0,
    description: str = ""
):
    """Create an interval-based scheduled task"""
    conn = await asyncpg.connect(**DB_CONFIG)

    try:
        # Insert schedule
        await conn.execute("""
            INSERT INTO scheduled_tasks (
                name, description, task_type, task_payload,
                schedule_type, interval_seconds, priority, enabled
            )
            VALUES ($1, $2, $3, $4, 'interval', $5, $6, true)
        """, name, description, task_type, {}, seconds, priority)

        # Calculate initial next_run_at
        await conn.execute("""
            UPDATE scheduled_tasks
            SET next_run_at = now() + ($1 || ' seconds')::INTERVAL
            WHERE name = $2
        """, seconds, name)

        next_run = await conn.fetchval("SELECT next_run_at FROM scheduled_tasks WHERE name = $1", name)

        print(f"[OK] Created interval schedule: {name}")
        print(f"     Task: {task_type}")
        print(f"     Interval: Every {seconds} seconds")
        print(f"     Next Run: {next_run}")

    finally:
        await conn.close()


def main():
    """Main CLI entry point"""
    # Setup logging
    from utils.logging_config import setup_logging
    setup_logging()

    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)

    command = sys.argv[1]

    if command == 'list':
        asyncio.run(list_schedules())

    elif command == 'show':
        if len(sys.argv) < 3:
            print("Usage: python manage_scheduler.py show <name>")
            sys.exit(1)
        name = sys.argv[2]
        asyncio.run(show_schedule(name))

    elif command == 'enable':
        if len(sys.argv) < 3:
            print("Usage: python manage_scheduler.py enable <name>")
            sys.exit(1)
        name = sys.argv[2]
        asyncio.run(enable_schedule(name))

    elif command == 'disable':
        if len(sys.argv) < 3:
            print("Usage: python manage_scheduler.py disable <name>")
            sys.exit(1)
        name = sys.argv[2]
        asyncio.run(disable_schedule(name))

    elif command == 'delete':
        if len(sys.argv) < 3:
            print("Usage: python manage_scheduler.py delete <name>")
            sys.exit(1)
        name = sys.argv[2]
        asyncio.run(delete_schedule(name))

    elif command == 'create-daily':
        if len(sys.argv) < 6:
            print("Usage: python manage_scheduler.py create-daily <name> <hour> <minute> <task_type> [--next-task <type>] [--priority <n>]")
            sys.exit(1)

        name = sys.argv[2]
        hour = int(sys.argv[3])
        minute = int(sys.argv[4])
        task_type = sys.argv[5]

        next_task = None
        priority = 0

        # Parse optional arguments
        i = 6
        while i < len(sys.argv):
            if sys.argv[i] == '--next-task' and i + 1 < len(sys.argv):
                next_task = sys.argv[i + 1]
                i += 2
            elif sys.argv[i] == '--priority' and i + 1 < len(sys.argv):
                priority = int(sys.argv[i + 1])
                i += 2
            else:
                i += 1

        asyncio.run(create_daily_schedule(name, hour, minute, task_type, next_task, priority))

    elif command == 'create-interval':
        if len(sys.argv) < 5:
            print("Usage: python manage_scheduler.py create-interval <name> <seconds> <task_type>")
            sys.exit(1)

        name = sys.argv[2]
        seconds = int(sys.argv[3])
        task_type = sys.argv[4]

        asyncio.run(create_interval_schedule(name, seconds, task_type))

    else:
        print(f"Unknown command: {command}")
        print(__doc__)
        sys.exit(1)


if __name__ == '__main__':
    main()
