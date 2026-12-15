"""Schedule the sold prices update weekly

Revision ID: 052
Revises: 051
Create Date: 2026-12-15

Adds the `scheduled_tasks` row that enqueues the `sold_prices_update`
task type (workers/task_handlers.py::sold_prices_update_handler,
workers/sold_prices_update.py) every 7 days (FR-12.8): the Land
Registry's monthly Price Paid file applied for the listings' districts,
the new sales' coordinates, local authorities and EPC floor areas, and
the latest UK House Price Index.

The Land Registry publishes both files monthly, so a weekly run applies
each within a week of its coming out, and applying a file again changes
nothing. The first run is at 05:30 the next morning, clear of the 08:00
freshness audit and the 14:00 scrape; an interval schedule then runs 7
days after the last, and the scheduler does not enqueue a run while one
is pending or claimed. max_retries is 1: the next run is a week away and
a failed step is logged, the others still running.

Idempotent: the INSERT uses ON CONFLICT (name) DO NOTHING.
"""
from alembic import op
from sqlalchemy import text


# revision identifiers, used by Alembic.
revision = '052'
down_revision = '051'
branch_labels = None
depends_on = None


SCHEDULE_NAME = 'sold_prices_update_weekly'


def upgrade() -> None:
    conn = op.get_bind()

    result = conn.execute(text("""
        INSERT INTO scheduled_tasks (
            name, description, task_type, task_payload,
            schedule_type, interval_seconds,
            priority, max_retries, enabled, next_run_at
        )
        VALUES (
            :name,
            'Sold prices weekly: the Land Registry''s monthly Price Paid '
            'file for the listings'' districts, the new sales'' coordinates '
            'and EPC floor areas, and the latest UK House Price Index.',
            'sold_prices_update',
            '{}'::jsonb,
            'interval',
            604800,
            0,      -- low priority, like the other housekeeping schedules
            1,      -- no retries: the next run is a week away
            true,
            calculate_next_cron_run('30', '5', '*', '*', '*', now())
        )
        ON CONFLICT (name) DO NOTHING
    """), {"name": SCHEDULE_NAME})

    if result.rowcount:
        print(f"[052] Inserted scheduled_tasks row '{SCHEDULE_NAME}'")
    else:
        print(f"[052] scheduled_tasks row '{SCHEDULE_NAME}' already exists - skipping")


def downgrade() -> None:
    conn = op.get_bind()
    result = conn.execute(text("""
        DELETE FROM scheduled_tasks WHERE name = :name
    """), {"name": SCHEDULE_NAME})
    if result.rowcount:
        print(f"[052] Removed scheduled_tasks row '{SCHEDULE_NAME}'")
    else:
        print(f"[052] No scheduled_tasks row '{SCHEDULE_NAME}' to remove")
