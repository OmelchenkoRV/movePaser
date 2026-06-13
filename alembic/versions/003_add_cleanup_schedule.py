"""Schedule nightly database housekeeping (cleanup task)

Revision ID: 003
Revises: 002
Create Date: 2026-06-13

Inserts a `scheduled_tasks` row that fires nightly at 03:00 against the
`cleanup` task type. The handler lives in workers/task_handlers.py
(`cleanup_handler`) and walks task_queue, property_scrapes, processed_events,
sent_notifications, user_notifications and email_batches according to the
RETENTION dict defined alongside it. Policy lives in code, not in the
JSONB payload, so changes are PR-reviewed and unit-tested.

03:00 was chosen so the run doesn't overlap the 14:00 scraper / geocoding /
email chain — by 03:00 the last cycle has long since finished and the
nightly purge can take a row-lock on each table without contention.

Idempotent: the INSERT uses ON CONFLICT (name) DO NOTHING. Re-applying the
upgrade is a no-op once the row exists.
"""
from alembic import op
from sqlalchemy import text


# revision identifiers, used by Alembic.
revision = '003'
down_revision = '002'
branch_labels = None
depends_on = None


SCHEDULE_NAME = 'nightly_cleanup_03:00'


def upgrade() -> None:
    conn = op.get_bind()

    result = conn.execute(text("""
        INSERT INTO scheduled_tasks (
            name, description, task_type, task_payload,
            schedule_type,
            cron_minute, cron_hour, cron_day, cron_month, cron_weekday,
            priority, enabled
        )
        VALUES (
            :name,
            'Nightly housekeeping: purge old task_queue, property_scrapes, '
            'processed_events, sent_notifications, user_notifications and '
            'email_batches rows per workers/task_handlers.py RETENTION policy.',
            'cleanup',
            '{}'::jsonb,
            'cron',
            '0',    -- minute: 0
            '3',    -- hour: 03 (after the 14:00 scraper chain has finished)
            '*', '*', '*',
            0,      -- low priority (housekeeping)
            true
        )
        ON CONFLICT (name) DO NOTHING
    """), {"name": SCHEDULE_NAME})

    if result.rowcount:
        print(f"[003] Inserted scheduled_tasks row '{SCHEDULE_NAME}'")
    else:
        print(f"[003] scheduled_tasks row '{SCHEDULE_NAME}' already exists - skipping")

    # Initialise next_run_at via the helper installed by migrate_add_scheduler.sql.
    conn.execute(text("""
        UPDATE scheduled_tasks
        SET next_run_at = calculate_next_cron_run(
            cron_minute, cron_hour, cron_day, cron_month, cron_weekday, now()
        )
        WHERE name = :name
          AND next_run_at IS NULL
    """), {"name": SCHEDULE_NAME})


def downgrade() -> None:
    conn = op.get_bind()

    result = conn.execute(text("""
        DELETE FROM scheduled_tasks WHERE name = :name
    """), {"name": SCHEDULE_NAME})

    if result.rowcount:
        print(f"[003] Removed scheduled_tasks row '{SCHEDULE_NAME}'")
    else:
        print(f"[003] No scheduled_tasks row '{SCHEDULE_NAME}' to remove")
