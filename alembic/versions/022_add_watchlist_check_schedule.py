"""Schedule the watchlist check every 15 minutes

Revision ID: 022
Revises: 021
Create Date: 2026-11-18

Adds the `scheduled_tasks` row that enqueues the `watchlist_check` task
type every 900 seconds (FR-2.1). The handler
(workers/task_handlers.py::watchlist_check_handler, workers/watchlist.py)
checks the due listings of watched houses over plain HTTP and enqueues
one targeted scrape for what changed. It decides for itself when to do
nothing: outside 07:00 to 21:00 London time, around the daily scrape,
while a scraper task is in flight, and once the day's request cap is
spent. So the schedule itself runs around the clock.

This is an interval schedule, so the scheduler does not enqueue a new
run while the previous one is still pending or claimed (FR-2.12).
max_retries is 1: a failed run is not retried, because the next one is
at most 15 minutes away.

The payload is empty, so the handler uses its defaults; any of the keys
in CheckSettings.from_payload() can be set in it later.

Idempotent: the INSERT uses ON CONFLICT (name) DO NOTHING.
"""
from alembic import op
from sqlalchemy import text


# revision identifiers, used by Alembic.
revision = '022'
down_revision = '021'
branch_labels = None
depends_on = None


SCHEDULE_NAME = 'watchlist_check_15m'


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
            'Watchlist check every 15 minutes: a light HTTP check of each '
            'due listing of every watched house, and one targeted scrape '
            'for what changed. Does nothing outside 07:00 to 21:00 London '
            'time, around the daily scrape or while a scraper task runs.',
            'watchlist_check',
            '{}'::jsonb,
            'interval',
            900,
            0,      -- low priority, like the other housekeeping schedules
            1,      -- no retries: the next run is at most 15 minutes away
            true,
            now()
        )
        ON CONFLICT (name) DO NOTHING
    """), {"name": SCHEDULE_NAME})

    if result.rowcount:
        print(f"[022] Inserted scheduled_tasks row '{SCHEDULE_NAME}'")
    else:
        print(f"[022] scheduled_tasks row '{SCHEDULE_NAME}' already exists - skipping")


def downgrade() -> None:
    conn = op.get_bind()
    result = conn.execute(text("""
        DELETE FROM scheduled_tasks WHERE name = :name
    """), {"name": SCHEDULE_NAME})
    if result.rowcount:
        print(f"[022] Removed scheduled_tasks row '{SCHEDULE_NAME}'")
    else:
        print(f"[022] No scheduled_tasks row '{SCHEDULE_NAME}' to remove")
