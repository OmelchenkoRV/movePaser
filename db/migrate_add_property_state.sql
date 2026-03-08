-- Migration: Add property_state table for tracking scraping state
--
-- Purpose: Track scraping status, retry logic, and error handling for properties
-- Best practices: Uses PostgreSQL-specific features following pg-aiguide recommendations

-- Create property_state table
CREATE TABLE IF NOT EXISTS property_state (
    -- Primary key: property_id (TEXT following pg-aiguide, not VARCHAR)
    property_id TEXT PRIMARY KEY,

    -- Scraping status with CHECK constraint (flexible, no ENUM)
    -- Common values: 'pending', 'success', 'failed', 'retrying', 'stale'
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'success', 'failed', 'retrying', 'stale')),

    -- Timestamps (TIMESTAMPTZ not TIMESTAMP - pg-aiguide recommendation)
    last_scraped_at TIMESTAMPTZ,
    last_success_at TIMESTAMPTZ,

    -- Retry logic
    retry_count INTEGER NOT NULL DEFAULT 0 CHECK (retry_count >= 0),
    next_retry_at TIMESTAMPTZ,

    -- Error tracking
    last_error TEXT,

    -- Metadata
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Create indexes for common query patterns

-- Index for finding properties to scrape (status-based queries)
CREATE INDEX IF NOT EXISTS idx_property_state_status
    ON property_state(status);

-- Partial index for active scraping (pending + failed + retrying)
-- This is more efficient than full index when most properties are 'success'
CREATE INDEX IF NOT EXISTS idx_property_state_needs_scraping
    ON property_state(next_retry_at)
    WHERE status IN ('pending', 'failed', 'retrying');

-- Index for scheduling retry jobs
CREATE INDEX IF NOT EXISTS idx_property_state_next_retry
    ON property_state(next_retry_at)
    WHERE next_retry_at IS NOT NULL;

-- Index for finding stale properties (composite index for time-based queries)
CREATE INDEX IF NOT EXISTS idx_property_state_last_scraped
    ON property_state(last_scraped_at DESC, status);

-- Index for monitoring failed properties
CREATE INDEX IF NOT EXISTS idx_property_state_failures
    ON property_state(retry_count)
    WHERE status = 'failed';

-- Function to automatically update updated_at timestamp
CREATE OR REPLACE FUNCTION update_property_state_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- Trigger to auto-update updated_at on every UPDATE
CREATE TRIGGER trigger_property_state_updated_at
    BEFORE UPDATE ON property_state
    FOR EACH ROW
    EXECUTE FUNCTION update_property_state_updated_at();

-- Add comments for documentation
COMMENT ON TABLE property_state IS 'Tracks scraping state and retry logic for Rightmove properties';
COMMENT ON COLUMN property_state.property_id IS 'Rightmove property identifier (matches properties.property_id)';
COMMENT ON COLUMN property_state.status IS 'Current scraping status: pending, success, failed, retrying, stale';
COMMENT ON COLUMN property_state.last_scraped_at IS 'When property was last attempted to be scraped';
COMMENT ON COLUMN property_state.last_success_at IS 'When property was last successfully scraped';
COMMENT ON COLUMN property_state.retry_count IS 'Number of consecutive retry attempts';
COMMENT ON COLUMN property_state.next_retry_at IS 'When to retry scraping (NULL if not scheduled)';
COMMENT ON COLUMN property_state.last_error IS 'Error message from last failed scrape attempt';

-- Example queries for using this table:

-- Find properties that need scraping right now
-- SELECT property_id FROM property_state
-- WHERE status IN ('pending', 'failed', 'retrying')
-- AND (next_retry_at IS NULL OR next_retry_at <= now())
-- ORDER BY retry_count ASC, last_scraped_at ASC NULLS FIRST
-- LIMIT 100;

-- Find stale properties (not scraped in 7 days)
-- SELECT property_id FROM property_state
-- WHERE status = 'success'
-- AND last_scraped_at < now() - interval '7 days'
-- ORDER BY last_scraped_at ASC
-- LIMIT 100;

-- Update state after successful scrape
-- UPDATE property_state
-- SET status = 'success',
--     last_scraped_at = now(),
--     last_success_at = now(),
--     retry_count = 0,
--     next_retry_at = NULL,
--     last_error = NULL
-- WHERE property_id = $1;

-- Update state after failed scrape (exponential backoff)
-- UPDATE property_state
-- SET status = 'retrying',
--     last_scraped_at = now(),
--     retry_count = retry_count + 1,
--     next_retry_at = now() + (interval '5 minutes' * power(2, retry_count)),
--     last_error = $2
-- WHERE property_id = $1;
