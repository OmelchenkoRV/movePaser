# PostgreSQL Task Scheduler - User Guide

**Date**: February 15, 2026
**Status**: Production Ready

---

## Overview

The PostgreSQL Task Scheduler provides **cron-like scheduling** for background tasks using PostgreSQL's native features. No external scheduler (like cron or Windows Task Scheduler) needed!

### Features

- Cron-style scheduling (minute, hour, day, month, weekday)
- Interval-based scheduling (every N seconds)
- **Task chains** (sequential execution: scraper → geocoding → email)
- Enable/disable schedules
- Priority queue support
- Complete audit trail
- CLI management tool

---

## Quick Start

### 1. Apply Migration

```bash
# Apply the scheduler migration
python -c "
import asyncio, asyncpg
from db.config import DB_CONFIG

async def apply():
    with open('db/migrate_add_scheduler.sql', 'r', encoding='utf-8') as f:
        sql = f.read()
    conn = await asyncpg.connect(**DB_CONFIG)
    try:
        await conn.execute(sql)
        print('[OK] Scheduler migration applied')
    finally:
        await conn.close()

asyncio.run(apply())
"
```

### 2. Start Worker with Scheduler

```bash
# Start worker + scheduler (default)
python run_postgres_worker.py

# Start worker only (no scheduler)
python run_postgres_worker.py --no-scheduler
```

**Recommendation**: Run ONE worker with scheduler, others without:
```bash
# Terminal 1: Worker with scheduler
python run_postgres_worker.py

# Terminal 2: Additional worker (no scheduler)
python run_postgres_worker.py --no-scheduler

# Terminal 3: Additional worker (no scheduler)
python run_postgres_worker.py --no-scheduler
```

### 3. List Scheduled Tasks

```bash
python manage_scheduler.py list
```

Output:
```
========================================================================================================================
ID    Name                           Type         Schedule             Next Task       Enabled  Next Run
========================================================================================================================
1     daily_scraper_14:00            scraper      0 14 * * *           geocoding       Yes      2026-02-16 14:00
========================================================================================================================
```

---

## Default Schedule

The migration creates a **default daily schedule**:

**Name**: `daily_scraper_14:00`
**Task**: Scraper
**Schedule**: Daily at 14:00 (2 PM)
**Task Chain**: scraper → geocoding → email

### How It Works

1. **14:00 Daily**: Scheduler enqueues scraper task
2. **Scraper Completes**: Automatically triggers geocoding
3. **Geocoding Completes**: Automatically triggers email notification
4. **Email Sent**: Process complete

All automated, no manual intervention needed!

---

## Managing Schedules

### List All Schedules

```bash
python manage_scheduler.py list
```

### Show Schedule Details

```bash
python manage_scheduler.py show daily_scraper_14:00
```

Output:
```
================================================================================
Schedule: daily_scraper_14:00
================================================================================
ID:              1
Description:     Run scraper daily at 14:00, then geocoding, then email notification
Task Type:       scraper
Schedule Type:   cron
Cron Schedule:   0 14 * * *
                 (minute hour day month weekday)
Next Task:       geocoding
Priority:        5
Enabled:         True
Next Run:        2026-02-16 14:00:00+00:00
================================================================================
```

### Enable/Disable Schedules

```bash
# Disable a schedule
python manage_scheduler.py disable daily_scraper_14:00

# Enable a schedule
python manage_scheduler.py enable daily_scraper_14:00
```

### Delete a Schedule

```bash
python manage_scheduler.py delete daily_scraper_14:00
```

**Warning**: This is permanent. Consider disabling instead.

---

## Creating Custom Schedules

### Daily Schedule

```bash
# Create daily schedule at specific time
python manage_scheduler.py create-daily <name> <hour> <minute> <task_type> [--next-task <type>] [--priority <n>]
```

**Examples**:

```bash
# Run scraper daily at 9:00 AM
python manage_scheduler.py create-daily morning_scraper 9 0 scraper --next-task geocoding --priority 5

# Run geocoding daily at 3:00 AM
python manage_scheduler.py create-daily night_geocoding 3 0 geocoding --priority 3

# Run email daily at 8:00 AM
python manage_scheduler.py create-daily morning_email 8 0 email --priority 5
```

### Interval Schedule

```bash
# Create interval-based schedule
python manage_scheduler.py create-interval <name> <seconds> <task_type>
```

**Examples**:

```bash
# Run scraper every 6 hours (21600 seconds)
python manage_scheduler.py create-interval hourly_scraper 21600 scraper

# Run geocoding every hour (3600 seconds)
python manage_scheduler.py create-interval hourly_geocoding 3600 geocoding

# Check for updates every 30 minutes (1800 seconds)
python manage_scheduler.py create-interval frequent_check 1800 scraper
```

---

## Cron Schedule Format

### Syntax

```
minute hour day month weekday
```

### Fields

| Field    | Values    | Special |
|----------|-----------|---------|
| minute   | 0-59      | * (any) |
| hour     | 0-23      | * (any) |
| day      | 1-31      | * (any) |
| month    | 1-12      | * (any) |
| weekday  | 0-6       | * (any) |

**Note**: 0 = Sunday, 6 = Saturday

### Examples

| Schedule | Cron | Description |
|----------|------|-------------|
| Daily at 14:00 | `0 14 * * *` | Every day at 2 PM |
| Daily at 09:30 | `30 9 * * *` | Every day at 9:30 AM |
| Every Monday at 08:00 | `0 8 * * 1` | Mondays only |
| First day of month at 00:00 | `0 0 1 * *` | Monthly at midnight |
| Every hour | `0 * * * *` | Top of every hour |
| Twice daily (9 AM & 9 PM) | Create 2 schedules | `0 9 * * *` and `0 21 * * *` |

---

## Task Chains

Task chains allow **sequential execution** of multiple tasks.

### How Chains Work

1. **Schedule defines first task**: e.g., `scraper`
2. **Schedule defines next task**: e.g., `geocoding`
3. **Scheduler adds chain automatically**: scraper → geocoding → email

When scraper completes successfully:
- Scheduler automatically enqueues geocoding task
- Creates chain record: geocoding → email

When geocoding completes successfully:
- Scheduler automatically enqueues email task (with default 24-hour window)

### Default Chain

The default schedule (`daily_scraper_14:00`) creates this chain:

```
scraper (14:00 daily)
  ↓
geocoding (auto-triggered)
  ↓
email (auto-triggered, last 24 hours)
```

### Custom Chains

You can create custom 2-step chains:

```bash
# Create scraper → email chain (skip geocoding)
python manage_scheduler.py create-daily scraper_email 10 0 scraper --next-task email

# Create geocoding → email chain
python manage_scheduler.py create-daily geocode_email 11 0 geocoding --next-task email
```

**Note**: Currently supports 2-step chains (task → next_task). The geocoding extension to email is a special case.

---

## Monitoring

### Check Scheduler Status

```bash
# List schedules
python manage_scheduler.py list

# Show next run time
python manage_scheduler.py show daily_scraper_14:00
```

### Check Task Queue

```sql
-- Pending scheduled tasks
SELECT * FROM task_queue
WHERE status = 'pending'
ORDER BY scheduled_for ASC;

-- Recent scheduled task executions
SELECT * FROM processed_events
WHERE event_type IN ('scraper', 'geocoding', 'email')
ORDER BY processed_at DESC
LIMIT 10;
```

### Check Task Chains

```sql
-- Active task chains
SELECT tc.id, tc.parent_task_id, tc.next_task_type,
       tq.task_type as parent_type, tq.status
FROM task_chains tc
JOIN task_queue tq ON tc.parent_task_id = tq.id
WHERE tq.status IN ('pending', 'claimed')
ORDER BY tc.created_at DESC;
```

---

## Database Schema

### scheduled_tasks Table

```sql
CREATE TABLE scheduled_tasks (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    description TEXT,
    task_type TEXT NOT NULL,
    task_payload JSONB DEFAULT '{}',
    schedule_type TEXT NOT NULL,  -- 'cron' or 'interval'

    -- Cron fields
    cron_minute TEXT,
    cron_hour TEXT,
    cron_day TEXT,
    cron_month TEXT,
    cron_weekday TEXT,

    -- Interval fields
    interval_seconds INTEGER,

    -- Task chain
    next_task_type TEXT,
    next_task_payload JSONB,

    -- Settings
    priority INTEGER DEFAULT 0,
    max_retries INTEGER DEFAULT 3,
    enabled BOOLEAN DEFAULT true,

    -- Tracking
    last_run_at TIMESTAMPTZ,
    next_run_at TIMESTAMPTZ,
    run_count INTEGER DEFAULT 0,

    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
```

### task_chains Table

```sql
CREATE TABLE task_chains (
    id SERIAL PRIMARY KEY,
    parent_task_id BIGINT NOT NULL REFERENCES task_queue(id),
    next_task_type TEXT NOT NULL,
    next_task_payload JSONB DEFAULT '{}',
    priority INTEGER DEFAULT 0,
    max_retries INTEGER DEFAULT 3,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
```

---

## How It Works Internally

### Scheduler Loop

1. **Every 60 seconds**: Check for tasks due to run
2. **Find due tasks**: `WHERE next_run_at <= now() AND enabled = true`
3. **Enqueue task**: Insert into `task_queue`
4. **Create chain**: If `next_task_type` specified, insert into `task_chains`
5. **Send NOTIFY**: Alert workers via PostgreSQL LISTEN/NOTIFY
6. **Update schedule**: Calculate next `next_run_at`

### Task Execution with Chain

1. **Worker claims task**: Atomic `UPDATE ... FOR UPDATE SKIP LOCKED`
2. **Handler processes task**: Calls appropriate handler function
3. **Task completes**: Handler calls `handle_task_completion(task_id)`
4. **Check for chains**: Query `task_chains` table
5. **Enqueue next task**: Insert next task into `task_queue`
6. **Special extension**: If next task is geocoding, add email chain
7. **Clean up**: Delete processed chain records

### Next Run Calculation

**Cron**: Uses `calculate_next_cron_run()` PostgreSQL function
- Iterates from current time
- Finds next minute matching cron pattern
- Returns `TIMESTAMPTZ`

**Interval**: Simple addition
- `next_run_at = last_run_at + interval_seconds`

---

## Troubleshooting

### Scheduler Not Running

**Symptom**: Tasks not being enqueued at scheduled times

**Checks**:
```bash
# 1. Verify scheduler is running
ps aux | grep run_postgres_worker

# 2. Check worker logs
tail -f logs/worker.log

# 3. Verify schedule is enabled
python manage_scheduler.py show daily_scraper_14:00
```

**Solution**:
```bash
# Restart worker with scheduler
pkill -f run_postgres_worker
python run_postgres_worker.py
```

### Task Chain Not Triggering

**Symptom**: Scraper completes but geocoding doesn't start

**Checks**:
```sql
-- Check task_chains table
SELECT * FROM task_chains
WHERE parent_task_id = <task_id>;

-- Check if parent task completed
SELECT * FROM task_queue
WHERE id = <task_id>;
```

**Solution**:
- Ensure task completed successfully (status = 'completed')
- Check worker logs for chain processing messages
- Verify chain record exists in `task_chains` table

### Schedule Not Updating

**Symptom**: `next_run_at` not updating after execution

**Checks**:
```sql
-- Check schedule
SELECT id, name, last_run_at, next_run_at, run_count
FROM scheduled_tasks
WHERE name = 'daily_scraper_14:00';
```

**Solution**:
```bash
# Manually recalculate next run
python -c "
import asyncio, asyncpg
from db.config import DB_CONFIG

async def fix():
    conn = await asyncpg.connect(**DB_CONFIG)
    await conn.execute('SELECT update_next_run_time(1)')  # Schedule ID
    await conn.close()

asyncio.run(fix())
"
```

---

## Advanced Usage

### Multiple Schedules for Same Task

```bash
# Morning scrape at 8 AM
python manage_scheduler.py create-daily morning_scrape 8 0 scraper --next-task geocoding

# Afternoon scrape at 2 PM
python manage_scheduler.py create-daily afternoon_scrape 14 0 scraper --next-task geocoding

# Evening scrape at 8 PM
python manage_scheduler.py create-daily evening_scrape 20 0 scraper --next-task geocoding
```

### High Priority Tasks

```bash
# Create urgent daily task
python manage_scheduler.py create-daily urgent_scraper 12 0 scraper --priority 10
```

**Priority**: Higher number = higher priority (claimed first)

### Manual Trigger vs Scheduled

You can still manually trigger tasks:

```bash
# Manual trigger (immediate)
python trigger_scraper.py

# Scheduled trigger (waits for scheduled time)
# Uses: python manage_scheduler.py create-daily ...
```

---

## Best Practices

### 1. One Scheduler per System

✅ **Do**: Run one worker with scheduler
```bash
python run_postgres_worker.py  # Primary worker with scheduler
```

❌ **Don't**: Run multiple workers with scheduler
```bash
python run_postgres_worker.py &  # Would create duplicate tasks
python run_postgres_worker.py &  # Would create duplicate tasks
```

### 2. Use Descriptive Names

✅ **Do**:
```bash
python manage_scheduler.py create-daily daily_scraper_morning 9 0 scraper
```

❌ **Don't**:
```bash
python manage_scheduler.py create-daily task1 9 0 scraper
```

### 3. Monitor Execution

```sql
-- Check if schedules are running
SELECT name, last_run_at, next_run_at, run_count
FROM scheduled_tasks
WHERE enabled = true
ORDER BY next_run_at;

-- Check for failed tasks
SELECT * FROM task_queue
WHERE status = 'failed'
  AND created_at >= now() - interval '24 hours';
```

### 4. Disable Instead of Delete

```bash
# Prefer disabling
python manage_scheduler.py disable daily_scraper_14:00

# Instead of deleting
# python manage_scheduler.py delete daily_scraper_14:00  # Permanent!
```

---

## API Reference

### CLI Commands

```bash
# List
python manage_scheduler.py list

# Show
python manage_scheduler.py show <name>

# Enable/Disable
python manage_scheduler.py enable <name>
python manage_scheduler.py disable <name>

# Delete
python manage_scheduler.py delete <name>

# Create Daily
python manage_scheduler.py create-daily <name> <hour> <minute> <task_type> [--next-task <type>] [--priority <n>]

# Create Interval
python manage_scheduler.py create-interval <name> <seconds> <task_type>
```

### PostgreSQL Functions

```sql
-- Calculate next cron run time
SELECT calculate_next_cron_run(
    '0',    -- minute
    '14',   -- hour
    '*',    -- day
    '*',    -- month
    '*',    -- weekday
    now()   -- from_time
);

-- Update schedule's next run time
SELECT update_next_run_time(1);  -- schedule_id
```

---

## Examples

### Example 1: Daily Scraper at 2 PM

**Goal**: Run scraper daily at 14:00 (2 PM), then geocoding, then email

**Setup**: ✅ Already created by migration!

```bash
# Check it exists
python manage_scheduler.py show daily_scraper_14:00
```

### Example 2: Twice-Daily Scraper

**Goal**: Run scraper at 9 AM and 9 PM

```bash
# Morning scrape
python manage_scheduler.py create-daily morning_scrape 9 0 scraper --next-task geocoding --priority 5

# Evening scrape
python manage_scheduler.py create-daily evening_scrape 21 0 scraper --next-task geocoding --priority 5
```

### Example 3: Frequent Email Notifications

**Goal**: Send email every 4 hours for new properties

```bash
# Create interval schedule (14400 seconds = 4 hours)
python manage_scheduler.py create-interval frequent_email 14400 email
```

**Note**: Email will use default 24-hour window (1440 minutes)

### Example 4: Weekly Full Refresh

**Goal**: Run complete scrape + geocode every Sunday at midnight

```bash
# Sunday = 0 in cron weekday
python manage_scheduler.py create-daily weekly_refresh 0 0 scraper --next-task geocoding --priority 10
```

**Note**: Requires direct SQL update for weekday:
```sql
UPDATE scheduled_tasks
SET cron_weekday = '0'
WHERE name = 'weekly_refresh';
```

---

## Migration Guide

If you had external cron jobs or Windows Task Scheduler, migrate them to PostgreSQL scheduler:

### Before (External Cron)

```cron
# crontab
0 14 * * * cd /path/to/project && python trigger_scraper.py
```

### After (PostgreSQL Scheduler)

```bash
# One-time setup
python manage_scheduler.py create-daily daily_scraper 14 0 scraper --next-task geocoding

# Then start worker with scheduler
python run_postgres_worker.py
```

**Benefits**:
- No OS-specific cron setup needed
- Works on Windows, Linux, Mac
- Managed via SQL (easy backups)
- Built-in task chaining
- Complete audit trail

---

## Summary

The PostgreSQL Task Scheduler provides:

✅ **Cron-like scheduling** without external dependencies
✅ **Task chains** for multi-step workflows
✅ **Easy management** via CLI tool
✅ **Built-in monitoring** via SQL queries
✅ **Cross-platform** (Windows, Linux, Mac)
✅ **Production-ready** with retry logic and audit trails

**Default Setup**: Daily scraper at 14:00 → geocoding → email

**Next Steps**:
1. Start worker: `python run_postgres_worker.py`
2. Check schedules: `python manage_scheduler.py list`
3. Monitor execution: Check `task_queue` and `processed_events` tables

---

**End of Guide**
