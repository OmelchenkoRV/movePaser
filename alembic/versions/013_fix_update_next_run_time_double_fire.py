"""Fix update_next_run_time so cron schedules don't fire twice

Revision ID: 013
Revises: 012
Create Date: 2026-06-26

Symptom: every cron-scheduled task fires twice, one minute apart.
Both nightly_cleanup_03:00 and freshness_audit_08:00 inserted two
rows into task_queue (e.g. 03:01:32 and 03:02:32 on 2026-06-26).

Root cause: `update_next_run_time` (defined in the consolidated
baseline 012, originally from the pre-Alembic
db/migrate_add_scheduler.sql) passed `v_schedule.last_run_at` to
`calculate_next_cron_run`. That's the OLD last_run_at - the row was
fetched at the top of the function, before the UPDATE that sets
last_run_at = now(). When the scheduler tick lands a few seconds
after the cron point (normal - the loop runs every 60s), the walk
starts from yesterday's last_run_at, never matches the cron pattern
within the 1000-attempt cap, and falls through to a formula that
returns TODAY's cron point - which is already in the past. The next
scheduler tick 60s later sees next_run_at <= now() and fires a
duplicate.

Fix: pass now() to `calculate_next_cron_run` instead of last_run_at.
"Next firing AFTER the current moment" is what cron semantics
actually means. For interval-based schedules, use GREATEST so a
delayed tick can't return a next_run_at in the past.

The function is recreated with CREATE OR REPLACE so this is a pure
behavioural fix - no rows or other objects touched.
"""
from alembic import op
from sqlalchemy import text


# revision identifiers, used by Alembic.
revision = '013'
down_revision = '012'
branch_labels = None
depends_on = None


_FIXED_FUNCTION = """
CREATE OR REPLACE FUNCTION update_next_run_time(p_schedule_id INTEGER)
RETURNS VOID AS $$
DECLARE
    v_schedule RECORD;
    v_next_run TIMESTAMPTZ;
BEGIN
    SELECT * INTO v_schedule FROM scheduled_tasks WHERE id = p_schedule_id;
    IF NOT FOUND OR NOT v_schedule.enabled THEN
        RETURN;
    END IF;
    IF v_schedule.schedule_type = 'cron' THEN
        -- Walk forward from NOW, not from last_run_at. Using last_run_at
        -- causes duplicate fires when the scheduler tick lands a few
        -- seconds after the cron point (see 013 for the full story).
        v_next_run := calculate_next_cron_run(
            v_schedule.cron_minute, v_schedule.cron_hour,
            v_schedule.cron_day, v_schedule.cron_month, v_schedule.cron_weekday,
            now()
        );
    ELSIF v_schedule.schedule_type = 'interval' THEN
        -- GREATEST(last_run_at, now()) so a delayed scheduler tick
        -- can't compound an interval offset into a next_run_at that
        -- already passed.
        v_next_run := GREATEST(COALESCE(v_schedule.last_run_at, now()), now()) +
                      (v_schedule.interval_seconds || ' seconds')::INTERVAL;
    END IF;
    UPDATE scheduled_tasks
    SET next_run_at = v_next_run,
        run_count = run_count + 1,
        last_run_at = now()
    WHERE id = p_schedule_id;
END;
$$ LANGUAGE plpgsql;
"""

_ORIGINAL_FUNCTION = """
CREATE OR REPLACE FUNCTION update_next_run_time(p_schedule_id INTEGER)
RETURNS VOID AS $$
DECLARE
    v_schedule RECORD;
    v_next_run TIMESTAMPTZ;
BEGIN
    SELECT * INTO v_schedule FROM scheduled_tasks WHERE id = p_schedule_id;
    IF NOT FOUND OR NOT v_schedule.enabled THEN
        RETURN;
    END IF;
    IF v_schedule.schedule_type = 'cron' THEN
        v_next_run := calculate_next_cron_run(
            v_schedule.cron_minute, v_schedule.cron_hour,
            v_schedule.cron_day, v_schedule.cron_month, v_schedule.cron_weekday,
            COALESCE(v_schedule.last_run_at, now())
        );
    ELSIF v_schedule.schedule_type = 'interval' THEN
        v_next_run := COALESCE(v_schedule.last_run_at, now()) +
                      (v_schedule.interval_seconds || ' seconds')::INTERVAL;
    END IF;
    UPDATE scheduled_tasks
    SET next_run_at = v_next_run,
        run_count = run_count + 1,
        last_run_at = now()
    WHERE id = p_schedule_id;
END;
$$ LANGUAGE plpgsql;
"""


def upgrade() -> None:
    op.execute(text(_FIXED_FUNCTION))
    print("[013] update_next_run_time now uses now() (not last_run_at) for cron")


def downgrade() -> None:
    op.execute(text(_ORIGINAL_FUNCTION))
    print("[013] Reverted update_next_run_time to last_run_at-based body (buggy)")
