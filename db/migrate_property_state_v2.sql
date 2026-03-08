-- Migration: Update property_state for new scraping strategy
--
-- Purpose: Add URL tracking, simplify status field, add crash recovery support
-- Strategy: Phase 1 (URL discovery) → Phase 2 (fast recheck with hash comparison)

-- Add new columns
ALTER TABLE property_state ADD COLUMN IF NOT EXISTS url TEXT;
ALTER TABLE property_state ADD COLUMN IF NOT EXISTS last_checked_at TIMESTAMPTZ;
ALTER TABLE property_state ADD COLUMN IF NOT EXISTS scrape_hash TEXT;

-- Rename status to scrape_status for clarity (if not already done)
DO $$
BEGIN
    IF EXISTS(SELECT 1 FROM information_schema.columns
              WHERE table_name='property_state' AND column_name='status') THEN
        ALTER TABLE property_state RENAME COLUMN status TO scrape_status;
    END IF;
END $$;

-- Update scrape_status constraint to new values
ALTER TABLE property_state DROP CONSTRAINT IF EXISTS property_state_status_check;
ALTER TABLE property_state DROP CONSTRAINT IF EXISTS property_state_scrape_status_check;
ALTER TABLE property_state ADD CONSTRAINT property_state_scrape_status_check
    CHECK (scrape_status IN ('idle', 'pending', 'completed', 'failed'));

-- Set default value for scrape_status
ALTER TABLE property_state ALTER COLUMN scrape_status SET DEFAULT 'idle';

-- Migrate old status values to new ones
UPDATE property_state SET scrape_status = 'idle' WHERE scrape_status = 'pending';
UPDATE property_state SET scrape_status = 'completed' WHERE scrape_status = 'success';
UPDATE property_state SET scrape_status = 'idle' WHERE scrape_status = 'retrying';
UPDATE property_state SET scrape_status = 'idle' WHERE scrape_status = 'stale';

-- Drop columns we don't need anymore
ALTER TABLE property_state DROP COLUMN IF EXISTS next_retry_at;
ALTER TABLE property_state DROP COLUMN IF EXISTS last_success_at;
ALTER TABLE property_state DROP COLUMN IF EXISTS last_scraped_at;

-- Update indexes for new query patterns

-- Drop old indexes
DROP INDEX IF EXISTS idx_property_state_status;
DROP INDEX IF EXISTS idx_property_state_needs_scraping;
DROP INDEX IF EXISTS idx_property_state_next_retry;
DROP INDEX IF EXISTS idx_property_state_last_scraped;
DROP INDEX IF EXISTS idx_property_state_failures;

-- Create new indexes for crash-safe scraping

-- Index for finding properties to recheck (idle + failed with retry limit)
CREATE INDEX IF NOT EXISTS idx_property_state_recheck
    ON property_state(last_checked_at NULLS FIRST, retry_count)
    WHERE scrape_status IN ('idle', 'failed') AND retry_count < 5;

-- Index for scrape_status queries
CREATE INDEX IF NOT EXISTS idx_property_state_scrape_status
    ON property_state(scrape_status);

-- Index for crash recovery (find stuck pending scrapes)
CREATE INDEX IF NOT EXISTS idx_property_state_crash_recovery
    ON property_state(last_checked_at)
    WHERE scrape_status = 'pending';

-- Index for failed properties monitoring
CREATE INDEX IF NOT EXISTS idx_property_state_failed
    ON property_state(retry_count, last_checked_at)
    WHERE scrape_status = 'failed';

-- Index for URL lookups (if needed)
CREATE INDEX IF NOT EXISTS idx_property_state_url
    ON property_state(url)
    WHERE url IS NOT NULL;

-- Index for hash-based change detection
CREATE INDEX IF NOT EXISTS idx_property_state_hash
    ON property_state(scrape_hash)
    WHERE scrape_hash IS NOT NULL;

-- Update table comments
COMMENT ON TABLE property_state IS 'Tracks scraping state with crash-safe lifecycle and fast recheck support';
COMMENT ON COLUMN property_state.scrape_status IS 'Scrape status: idle, pending, completed, failed';
COMMENT ON COLUMN property_state.url IS 'Property URL for scraping';
COMMENT ON COLUMN property_state.last_checked_at IS 'When property was last checked (fast or full)';
COMMENT ON COLUMN property_state.scrape_hash IS 'Hash of minimal signals (price, status) for change detection';
COMMENT ON COLUMN property_state.retry_count IS 'Number of consecutive failures (reset on success)';
COMMENT ON COLUMN property_state.last_error IS 'Error message from last failure';

-- Example queries for new scraping strategy:

-- Phase 1: Insert discovered URLs (ON CONFLICT DO NOTHING)
-- INSERT INTO property_state (property_id, url, scrape_status)
-- VALUES ($1, $2, 'idle')
-- ON CONFLICT (property_id) DO NOTHING;

-- Phase 2: Claim property for scraping (atomic)
-- UPDATE property_state
-- SET scrape_status = 'pending',
--     last_checked_at = now()
-- WHERE property_id = $1
--   AND scrape_status IN ('idle', 'failed')
-- RETURNING *;

-- Mark as completed (after successful scrape)
-- UPDATE property_state
-- SET scrape_status = 'completed',
--     retry_count = 0,
--     last_error = NULL,
--     scrape_hash = $2
-- WHERE property_id = $1;

-- Mark as failed (after failed scrape)
-- UPDATE property_state
-- SET scrape_status = 'failed',
--     retry_count = retry_count + 1,
--     last_error = $2
-- WHERE property_id = $1;

-- Crash recovery: Reset stuck pending scrapes
-- UPDATE property_state
-- SET scrape_status = 'failed',
--     last_error = 'Scrape timeout or crash'
-- WHERE scrape_status = 'pending'
--   AND last_checked_at < now() - interval '30 minutes';

-- Get properties to recheck
-- SELECT property_id, url
-- FROM property_state
-- WHERE scrape_status IN ('idle', 'failed')
--   AND retry_count < 5
-- ORDER BY last_checked_at NULLS FIRST
-- LIMIT 50;
