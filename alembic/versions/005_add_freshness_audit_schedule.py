"""Schedule daily freshness audit worker

Revision ID: 005
Revises: 004
Create Date: 2026-06-17

Adds a `scheduled_tasks` row that fires the `freshness_audit` task type
every morning at 08:00. The handler (workers/task_handlers.py::
freshness_audit_handler) walks the 100 oldest 'completed' properties
and re-queues any that show a removal banner or price/status drift vs
the latest stored snapshot.

Closes the data-quality gap surfaced by query results showing 666
'ON SALE' properties that hadn't been re-scraped in >7 days because
Phase 1's card-hash check stops seeing them once they leave the
searchable result pages.

08:00 was chosen to land before the 14:00 scraper run so any re-queued
properties are processed in the same day's cycle. Priority 0 (low) so
this can be pre-empted by manually triggered scraper tasks if they're
running.
"""
from alembic import op
from sqlalchemy import text


# revision identifiers, used by Alembic.
revision = '005'
down_revision = '004'
branch_labels = None
depends_on = None


SCHEDULE_NAME = 'freshness_audit_08:00'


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
            'Daily lightweight HTTP-only freshness check on the 100 oldest '
            'completed properties. Re-queues any showing a removal banner '
            'or price/status drift so Phase 2 confirms with Playwright.',
            'freshness_audit',
            '{"batch_size": 100, "concurrency": 10}'::jsonb,
            'cron',
            '0',    -- minute: 0
            '8',    -- hour: 08 (before the 14:00 scraper run)
            '*', '*', '*',
            0,      -- low priority
            true
        )
        ON CONFLICT (name) DO NOTHING
    """), {"name": SCHEDULE_NAME})

    if result.rowcount:
        print(f"[005] Inserted scheduled_tasks row '{SCHEDULE_NAME}'")
    else:
        print(f"[005] scheduled_tasks row '{SCHEDULE_NAME}' already exists - skipping")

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
        print(f"[005] Removed scheduled_tasks row '{SCHEDULE_NAME}'")
    else:
        print(f"[005] No scheduled_tasks row '{SCHEDULE_NAME}' to remove")
