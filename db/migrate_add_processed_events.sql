-- Migration: Add processed_events table for event deduplication and idempotency
--
-- Purpose: Track processed events to prevent duplicate processing in distributed systems
-- Best practices: Uses PostgreSQL-specific features following pg-aiguide recommendations

-- Create processed_events table
CREATE TABLE IF NOT EXISTS processed_events (
    -- Event ID as primary key (UUID for global uniqueness)
    -- Use gen_random_uuid() or uuidv7() (PG18+) for generation
    event_id UUID PRIMARY KEY,

    -- Type of event (e.g., 'property_scraped', 'price_updated', 'image_downloaded')
    event_type TEXT NOT NULL,

    -- Worker/service that processed this event (for debugging and monitoring)
    worker_name TEXT NOT NULL,

    -- When this event was processed
    processed_at TIMESTAMPTZ NOT NULL DEFAULT now(),

    -- Optional: Store event payload or metadata
    event_payload JSONB,

    -- Optional: Processing result/status
    processing_status TEXT DEFAULT 'success'
        CHECK (processing_status IN ('success', 'failed', 'partial')),

    -- Optional: Processing duration in milliseconds
    duration_ms INTEGER CHECK (duration_ms >= 0),

    -- Optional: Error message if processing failed
    error_message TEXT
);

-- Create indexes for common query patterns

-- Index for finding events by type
CREATE INDEX IF NOT EXISTS idx_processed_events_type
    ON processed_events(event_type);

-- Index for finding events by worker
CREATE INDEX IF NOT EXISTS idx_processed_events_worker
    ON processed_events(worker_name);

-- Index for time-based queries (find recent events)
CREATE INDEX IF NOT EXISTS idx_processed_events_processed_at
    ON processed_events(processed_at DESC);

-- Composite index for type + time queries
CREATE INDEX IF NOT EXISTS idx_processed_events_type_time
    ON processed_events(event_type, processed_at DESC);

-- Partial index for failed events only (monitoring)
CREATE INDEX IF NOT EXISTS idx_processed_events_failed
    ON processed_events(processed_at DESC)
    WHERE processing_status = 'failed';

-- Add comments for documentation
COMMENT ON TABLE processed_events IS 'Tracks processed events for deduplication and idempotent processing in distributed systems';
COMMENT ON COLUMN processed_events.event_id IS 'Unique event identifier (UUID)';
COMMENT ON COLUMN processed_events.event_type IS 'Type of event (e.g., property_scraped, price_updated)';
COMMENT ON COLUMN processed_events.worker_name IS 'Worker/service that processed this event';
COMMENT ON COLUMN processed_events.processed_at IS 'When this event was processed';
COMMENT ON COLUMN processed_events.event_payload IS 'Optional JSONB payload with event data';
COMMENT ON COLUMN processed_events.processing_status IS 'Processing result: success, failed, or partial';
COMMENT ON COLUMN processed_events.duration_ms IS 'Processing duration in milliseconds';
COMMENT ON COLUMN processed_events.error_message IS 'Error message if processing failed';

-- Example queries for using this table:

-- Check if event was already processed (idempotency)
-- SELECT EXISTS(
--     SELECT 1 FROM processed_events WHERE event_id = $1
-- );

-- Record a processed event
-- INSERT INTO processed_events (event_id, event_type, worker_name)
-- VALUES ($1, $2, $3)
-- ON CONFLICT (event_id) DO NOTHING;

-- Get processing statistics by event type
-- SELECT
--     event_type,
--     COUNT(*) as total_events,
--     COUNT(*) FILTER (WHERE processing_status = 'success') as successful,
--     COUNT(*) FILTER (WHERE processing_status = 'failed') as failed,
--     AVG(duration_ms) as avg_duration_ms
-- FROM processed_events
-- WHERE processed_at >= now() - interval '24 hours'
-- GROUP BY event_type
-- ORDER BY total_events DESC;

-- Find duplicate processing attempts (multiple workers processed same event)
-- SELECT
--     event_id,
--     event_type,
--     array_agg(worker_name) as workers,
--     array_agg(processed_at) as processed_times,
--     COUNT(*) as process_count
-- FROM processed_events
-- GROUP BY event_id, event_type
-- HAVING COUNT(*) > 1
-- ORDER BY process_count DESC;

-- Get recent events by type
-- SELECT event_id, worker_name, processed_at, processing_status
-- FROM processed_events
-- WHERE event_type = $1
-- ORDER BY processed_at DESC
-- LIMIT 100;

-- Get worker activity
-- SELECT
--     worker_name,
--     COUNT(*) as events_processed,
--     COUNT(DISTINCT event_type) as event_types,
--     MIN(processed_at) as first_event,
--     MAX(processed_at) as last_event,
--     AVG(duration_ms) as avg_duration_ms
-- FROM processed_events
-- WHERE processed_at >= now() - interval '1 hour'
-- GROUP BY worker_name
-- ORDER BY events_processed DESC;

-- Clean up old processed events (retention policy)
-- DELETE FROM processed_events
-- WHERE processed_at < now() - interval '90 days'
-- RETURNING COUNT(*);
