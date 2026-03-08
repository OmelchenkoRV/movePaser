-- Migration: Add Scheduler System
-- Date: 2026-02-15
-- Purpose: PostgreSQL-based task scheduler with cron-like scheduling

-- Create scheduled_tasks table
CREATE TABLE IF NOT EXISTS scheduled_tasks (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    description TEXT,
    task_type TEXT NOT NULL,  -- 'scraper', 'geocoding', 'email', 'image'
    task_payload JSONB DEFAULT '{}',
    schedule_type TEXT NOT NULL CHECK (schedule_type IN ('cron', 'interval')),

    -- Cron-style scheduling (minute, hour, day, month, weekday)
    cron_minute TEXT,  -- 0-59 or * or */5
    cron_hour TEXT,    -- 0-23 or * or 14
    cron_day TEXT,     -- 1-31 or *
    cron_month TEXT,   -- 1-12 or *
    cron_weekday TEXT, -- 0-6 (0=Sunday) or *

    -- Interval-based scheduling
    interval_seconds INTEGER,  -- Run every N seconds

    -- Task chain (sequential execution)
    next_task_type TEXT,  -- Optional: Task to run after this one completes
    next_task_payload JSONB,

    -- Execution settings
    priority INTEGER DEFAULT 0,
    max_retries INTEGER DEFAULT 3,
    enabled BOOLEAN DEFAULT true,

    -- Tracking
    last_run_at TIMESTAMPTZ,
    next_run_at TIMESTAMPTZ,
    run_count INTEGER DEFAULT 0,

    -- Metadata
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Index for finding tasks due to run
CREATE INDEX idx_scheduled_tasks_next_run
    ON scheduled_tasks(next_run_at)
    WHERE enabled = true AND next_run_at IS NOT NULL;

-- Index for task type lookup
CREATE INDEX idx_scheduled_tasks_type
    ON scheduled_tasks(task_type, enabled);

-- Auto-update updated_at timestamp
CREATE OR REPLACE FUNCTION update_scheduled_tasks_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trigger_update_scheduled_tasks_updated_at
    BEFORE UPDATE ON scheduled_tasks
    FOR EACH ROW
    EXECUTE FUNCTION update_scheduled_tasks_updated_at();

-- Function to calculate next run time based on cron schedule
CREATE OR REPLACE FUNCTION calculate_next_cron_run(
    p_cron_minute TEXT,
    p_cron_hour TEXT,
    p_cron_day TEXT,
    p_cron_month TEXT,
    p_cron_weekday TEXT,
    p_from_time TIMESTAMPTZ DEFAULT now()
)
RETURNS TIMESTAMPTZ AS $$
DECLARE
    v_next_run TIMESTAMPTZ;
    v_minute INTEGER;
    v_hour INTEGER;
    v_attempt INTEGER := 0;
    v_max_attempts INTEGER := 1000;  -- Prevent infinite loops
BEGIN
    -- Start from next minute
    v_next_run := date_trunc('minute', p_from_time) + interval '1 minute';

    WHILE v_attempt < v_max_attempts LOOP
        v_minute := EXTRACT(MINUTE FROM v_next_run)::INTEGER;
        v_hour := EXTRACT(HOUR FROM v_next_run)::INTEGER;

        -- Check if this time matches the cron pattern
        IF (p_cron_minute = '*' OR p_cron_minute::INTEGER = v_minute)
           AND (p_cron_hour = '*' OR p_cron_hour::INTEGER = v_hour)
           AND (p_cron_day = '*' OR p_cron_day::INTEGER = EXTRACT(DAY FROM v_next_run)::INTEGER)
           AND (p_cron_month = '*' OR p_cron_month::INTEGER = EXTRACT(MONTH FROM v_next_run)::INTEGER)
           AND (p_cron_weekday = '*' OR p_cron_weekday::INTEGER = EXTRACT(DOW FROM v_next_run)::INTEGER)
        THEN
            RETURN v_next_run;
        END IF;

        -- Move to next minute
        v_next_run := v_next_run + interval '1 minute';
        v_attempt := v_attempt + 1;
    END LOOP;

    -- Fallback: schedule for tomorrow at the same hour/minute
    RETURN date_trunc('day', p_from_time) + interval '1 day' +
           (p_cron_hour::INTEGER || ' hours')::INTERVAL +
           (p_cron_minute::INTEGER || ' minutes')::INTERVAL;
END;
$$ LANGUAGE plpgsql;

-- Function to update next_run_at after task execution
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

    -- Calculate next run based on schedule type
    IF v_schedule.schedule_type = 'cron' THEN
        v_next_run := calculate_next_cron_run(
            v_schedule.cron_minute,
            v_schedule.cron_hour,
            v_schedule.cron_day,
            v_schedule.cron_month,
            v_schedule.cron_weekday,
            COALESCE(v_schedule.last_run_at, now())
        );
    ELSIF v_schedule.schedule_type = 'interval' THEN
        v_next_run := COALESCE(v_schedule.last_run_at, now()) +
                      (v_schedule.interval_seconds || ' seconds')::INTERVAL;
    END IF;

    -- Update the schedule
    UPDATE scheduled_tasks
    SET next_run_at = v_next_run,
        run_count = run_count + 1,
        last_run_at = now()
    WHERE id = p_schedule_id;
END;
$$ LANGUAGE plpgsql;

-- Insert default scheduled task: Daily scraper at 14:00
INSERT INTO scheduled_tasks (
    name, description, task_type, task_payload,
    schedule_type, cron_minute, cron_hour, cron_day, cron_month, cron_weekday,
    next_task_type, next_task_payload,
    priority, enabled
)
VALUES (
    'daily_scraper_14:00',
    'Run scraper daily at 14:00, then geocoding, then email notification',
    'scraper',
    '{}',
    'cron',
    '0',    -- minute: 0
    '14',   -- hour: 14 (2 PM)
    '*',    -- day: every day
    '*',    -- month: every month
    '*',    -- weekday: every day of week
    'geocoding',  -- Run geocoding after scraper
    '{}',
    5,      -- High priority
    true
) ON CONFLICT (name) DO NOTHING;

-- Calculate initial next_run_at for all enabled schedules
UPDATE scheduled_tasks
SET next_run_at = calculate_next_cron_run(
    cron_minute, cron_hour, cron_day, cron_month, cron_weekday, now()
)
WHERE schedule_type = 'cron'
  AND enabled = true
  AND next_run_at IS NULL;

UPDATE scheduled_tasks
SET next_run_at = now() + (interval_seconds || ' seconds')::INTERVAL
WHERE schedule_type = 'interval'
  AND enabled = true
  AND next_run_at IS NULL;

-- Create table for task chains (to support multi-step workflows)
CREATE TABLE IF NOT EXISTS task_chains (
    id SERIAL PRIMARY KEY,
    parent_task_id BIGINT NOT NULL REFERENCES task_queue(id),
    next_task_type TEXT NOT NULL,
    next_task_payload JSONB DEFAULT '{}',
    priority INTEGER DEFAULT 0,
    max_retries INTEGER DEFAULT 3,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Index for finding chains by parent task
CREATE INDEX idx_task_chains_parent
    ON task_chains(parent_task_id);

COMMENT ON TABLE scheduled_tasks IS 'Cron-like task scheduler using PostgreSQL';
COMMENT ON TABLE task_chains IS 'Task chains for sequential task execution';
