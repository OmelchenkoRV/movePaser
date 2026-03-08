-- Migration: Add task_queue table for PostgreSQL-based task queue
--
-- Purpose: Replace Redis + Celery with PostgreSQL LISTEN/NOTIFY
-- This table holds pending tasks and their execution state

-- Create task_queue table
CREATE TABLE IF NOT EXISTS task_queue (
    -- Primary key
    id BIGSERIAL PRIMARY KEY,

    -- Task identification
    task_type TEXT NOT NULL,  -- 'scraper', 'geocoding', 'email', 'image'
    task_payload JSONB NOT NULL,  -- Task parameters as JSON

    -- Task state
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'claimed', 'completed', 'failed')),

    -- Priority and scheduling
    priority INTEGER DEFAULT 0,  -- Higher = more urgent
    scheduled_for TIMESTAMPTZ DEFAULT now(),  -- Support delayed execution
    expires_at TIMESTAMPTZ,  -- Optional TTL for tasks

    -- Retry logic
    retry_count INTEGER DEFAULT 0,
    max_retries INTEGER DEFAULT 3,

    -- Worker tracking
    claimed_by TEXT,  -- Worker ID that claimed this task
    claimed_at TIMESTAMPTZ,

    -- Timestamps
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),

    -- Error tracking
    error_message TEXT
);

-- ═══════════════════════════════════════════════════════════════
-- INDEXES
-- ═══════════════════════════════════════════════════════════════

-- Partial index for pending tasks (most important query)
-- Only indexes tasks that are pending (scheduled_for filter in query)
CREATE INDEX IF NOT EXISTS idx_task_queue_pending
    ON task_queue(task_type, priority DESC, created_at ASC)
    WHERE status = 'pending';

-- Index for status queries
CREATE INDEX IF NOT EXISTS idx_task_queue_status
    ON task_queue(status, created_at DESC);

-- Index for finding tasks by worker (monitoring)
CREATE INDEX IF NOT EXISTS idx_task_queue_claimed
    ON task_queue(claimed_by, claimed_at DESC)
    WHERE status = 'claimed';

-- Index for scheduled tasks
CREATE INDEX IF NOT EXISTS idx_task_queue_scheduled
    ON task_queue(scheduled_for)
    WHERE status = 'pending';

-- Index for expired tasks cleanup
CREATE INDEX IF NOT EXISTS idx_task_queue_expired
    ON task_queue(expires_at)
    WHERE expires_at IS NOT NULL AND status IN ('pending', 'claimed');

-- ═══════════════════════════════════════════════════════════════
-- NOTIFICATION TRIGGER
-- ═══════════════════════════════════════════════════════════════

-- Function to notify workers when new tasks are inserted
CREATE OR REPLACE FUNCTION notify_task_inserted()
RETURNS TRIGGER AS $$
BEGIN
    -- Send notification on channel 'task_{task_type}'
    -- Payload is the task ID
    PERFORM pg_notify('task_' || NEW.task_type, NEW.id::text);
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- Trigger on INSERT to task_queue
CREATE TRIGGER trigger_notify_task
    AFTER INSERT ON task_queue
    FOR EACH ROW
    WHEN (NEW.status = 'pending' AND NEW.scheduled_for <= now())
    EXECUTE FUNCTION notify_task_inserted();

-- ═══════════════════════════════════════════════════════════════
-- COMMENTS
-- ═══════════════════════════════════════════════════════════════

COMMENT ON TABLE task_queue IS 'Task queue for PostgreSQL-based worker system (replaces Redis)';
COMMENT ON COLUMN task_queue.id IS 'Unique task identifier';
COMMENT ON COLUMN task_queue.task_type IS 'Type of task: scraper, geocoding, email, image';
COMMENT ON COLUMN task_queue.task_payload IS 'JSONB payload with task parameters';
COMMENT ON COLUMN task_queue.status IS 'Task status: pending, claimed, completed, failed';
COMMENT ON COLUMN task_queue.priority IS 'Task priority (higher = more urgent)';
COMMENT ON COLUMN task_queue.scheduled_for IS 'When task should be executed (supports delayed tasks)';
COMMENT ON COLUMN task_queue.expires_at IS 'Task expiration time (TTL)';
COMMENT ON COLUMN task_queue.retry_count IS 'Number of retry attempts';
COMMENT ON COLUMN task_queue.max_retries IS 'Maximum retry attempts before marking as failed';
COMMENT ON COLUMN task_queue.claimed_by IS 'Worker ID that claimed this task';
COMMENT ON COLUMN task_queue.claimed_at IS 'When task was claimed by worker';
COMMENT ON COLUMN task_queue.created_at IS 'When task was created';
COMMENT ON COLUMN task_queue.error_message IS 'Error message if task failed';

-- ═══════════════════════════════════════════════════════════════
-- EXAMPLE QUERIES
-- ═══════════════════════════════════════════════════════════════

-- Enqueue a task
-- INSERT INTO task_queue (task_type, task_payload, priority)
-- VALUES ('scraper', '{}', 0);

-- Claim a task (atomic, race-free)
-- UPDATE task_queue
-- SET status = 'claimed',
--     claimed_by = 'worker_12345',
--     claimed_at = now()
-- WHERE id = (
--     SELECT id FROM task_queue
--     WHERE task_type = 'scraper'
--       AND status = 'pending'
--       AND scheduled_for <= now()
--     ORDER BY priority DESC, created_at ASC
--     LIMIT 1
--     FOR UPDATE SKIP LOCKED
-- )
-- RETURNING id, task_type, task_payload, retry_count, max_retries;

-- Mark task completed
-- UPDATE task_queue
-- SET status = 'completed'
-- WHERE id = $1;

-- Mark task failed (with retry)
-- UPDATE task_queue
-- SET status = 'pending',
--     retry_count = retry_count + 1,
--     claimed_by = NULL,
--     claimed_at = NULL,
--     scheduled_for = now() + interval '5 minutes'
-- WHERE id = $1
--   AND retry_count < max_retries;

-- Mark task permanently failed
-- UPDATE task_queue
-- SET status = 'failed',
--     retry_count = retry_count + 1,
--     error_message = $2
-- WHERE id = $1;

-- Get pending tasks count by type
-- SELECT task_type, COUNT(*) as pending
-- FROM task_queue
-- WHERE status = 'pending'
-- GROUP BY task_type;

-- Get worker activity
-- SELECT claimed_by, COUNT(*) as active_tasks
-- FROM task_queue
-- WHERE status = 'claimed'
-- GROUP BY claimed_by;

-- Clean up old completed tasks
-- DELETE FROM task_queue
-- WHERE status = 'completed'
--   AND created_at < now() - interval '7 days';

-- Clean up expired tasks
-- UPDATE task_queue
-- SET status = 'failed',
--     error_message = 'Task expired'
-- WHERE status IN ('pending', 'claimed')
--   AND expires_at IS NOT NULL
--   AND expires_at < now();
