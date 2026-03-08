-- Fix the scheduler bug: prevent same-time re-triggering
-- This updates the calculate_next_cron_run function to ensure
-- the next run is always in the future (at least 2 minutes from now)

CREATE OR REPLACE FUNCTION public.calculate_next_cron_run(
    p_cron_minute TEXT,
    p_cron_hour TEXT,
    p_cron_day TEXT,
    p_cron_month TEXT,
    p_cron_weekday TEXT,
    p_from_time TIMESTAMPTZ DEFAULT now()
)
RETURNS TIMESTAMPTZ
LANGUAGE plpgsql
AS $$
DECLARE
    v_next_run TIMESTAMPTZ;
    v_minute INTEGER;
    v_hour INTEGER;
    v_attempt INTEGER := 0;
    v_max_attempts INTEGER := 1500;  -- Increased to handle edge cases
    v_min_future_time TIMESTAMPTZ;
BEGIN
    -- FIX: Ensure next run is at least 2 minutes in the future
    -- This prevents re-triggering within the same minute window
    v_min_future_time := now() + interval '2 minutes';

    -- Start from the later of: (p_from_time + 1 minute) or (now + 2 minutes)
    v_next_run := GREATEST(
        date_trunc('minute', p_from_time) + interval '1 minute',
        v_min_future_time
    );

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
$$;

-- Test the fix
DO $$
DECLARE
    v_test_result TIMESTAMPTZ;
BEGIN
    -- Test: Running at 14:00, next run should be TOMORROW 14:00 (not today)
    v_test_result := calculate_next_cron_run('0', '14', '*', '*', '*', '2026-02-18 14:00:19'::TIMESTAMPTZ);

    RAISE NOTICE 'Test 1: From 14:00:19, next run should be tomorrow 14:00';
    RAISE NOTICE '  Result: %', v_test_result;
    RAISE NOTICE '  Expected: 2026-02-19 14:00:00';

    IF v_test_result::DATE = '2026-02-19'::DATE THEN
        RAISE NOTICE '  ✓ PASS: Next run is tomorrow';
    ELSE
        RAISE WARNING '  ✗ FAIL: Next run is still today!';
    END IF;
END $$;

-- Verify the scheduled task will behave correctly
SELECT
    name,
    next_run_at AS current_next_run,
    calculate_next_cron_run(cron_minute, cron_hour, cron_day, cron_month, cron_weekday, now()) AS calculated_next_run
FROM scheduled_tasks
WHERE name = 'daily_scraper_14:00';
