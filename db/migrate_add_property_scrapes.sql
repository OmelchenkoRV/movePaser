-- Migration: Add property_scrapes table for tracking scrape history and deduplication
--
-- Purpose: Track every scrape attempt with content hash for change detection
-- Best practices: Uses PostgreSQL-specific features following pg-aiguide recommendations

-- Create property_scrapes table
CREATE TABLE IF NOT EXISTS property_scrapes (
    -- Auto-incrementing primary key (BIGSERIAL = BIGINT with auto-increment)
    id BIGSERIAL PRIMARY KEY,

    -- Rightmove property ID (TEXT following pg-aiguide, not VARCHAR)
    -- Note: This is NOT a foreign key to allow tracking scrapes even after property deletion
    property_id TEXT NOT NULL,

    -- Hash of scraped content (for detecting changes)
    -- Use SHA-256 or similar: allows deduplication without storing full content
    scrape_hash TEXT,

    -- When this scrape occurred
    scraped_at TIMESTAMPTZ NOT NULL DEFAULT now(),

    -- Optional: Store scrape result/status
    scrape_status TEXT DEFAULT 'success'
        CHECK (scrape_status IN ('success', 'partial', 'failed')),

    -- Optional: Store error message if scrape failed
    error_message TEXT
);

-- Create indexes for common query patterns

-- Index for finding scrapes by property_id (most common query)
CREATE INDEX IF NOT EXISTS idx_property_scrapes_property_id
    ON property_scrapes(property_id);

-- Composite index for property scrapes ordered by time
CREATE INDEX IF NOT EXISTS idx_property_scrapes_property_time
    ON property_scrapes(property_id, scraped_at DESC);

-- Index for finding scrapes by hash (deduplication queries)
CREATE INDEX IF NOT EXISTS idx_property_scrapes_hash
    ON property_scrapes(scrape_hash)
    WHERE scrape_hash IS NOT NULL;

-- Index for time-based queries (find recent scrapes)
CREATE INDEX IF NOT EXISTS idx_property_scrapes_scraped_at
    ON property_scrapes(scraped_at DESC);

-- Partial index for failed scrapes only (monitoring)
CREATE INDEX IF NOT EXISTS idx_property_scrapes_failed
    ON property_scrapes(scraped_at DESC)
    WHERE scrape_status = 'failed';

-- Add comments for documentation
COMMENT ON TABLE property_scrapes IS 'Tracks every scrape attempt with content hash for change detection and deduplication';
COMMENT ON COLUMN property_scrapes.id IS 'Auto-incrementing scrape ID';
COMMENT ON COLUMN property_scrapes.property_id IS 'Rightmove property identifier (matches properties.property_id)';
COMMENT ON COLUMN property_scrapes.scrape_hash IS 'SHA-256 hash of scraped content for change detection';
COMMENT ON COLUMN property_scrapes.scraped_at IS 'When this scrape occurred';
COMMENT ON COLUMN property_scrapes.scrape_status IS 'Scrape result: success, partial, or failed';
COMMENT ON COLUMN property_scrapes.error_message IS 'Error message if scrape failed';

-- Example queries for using this table:

-- Find all scrapes for a property
-- SELECT * FROM property_scrapes
-- WHERE property_id = '12345'
-- ORDER BY scraped_at DESC;

-- Find latest scrape for a property
-- SELECT * FROM property_scrapes
-- WHERE property_id = '12345'
-- ORDER BY scraped_at DESC
-- LIMIT 1;

-- Detect if content changed (compare hashes)
-- SELECT
--     ps1.scraped_at as current_scrape,
--     ps2.scraped_at as previous_scrape,
--     ps1.scrape_hash = ps2.scrape_hash as content_unchanged
-- FROM property_scrapes ps1
-- LEFT JOIN LATERAL (
--     SELECT * FROM property_scrapes
--     WHERE property_id = ps1.property_id
--     AND scraped_at < ps1.scraped_at
--     ORDER BY scraped_at DESC
--     LIMIT 1
-- ) ps2 ON true
-- WHERE ps1.property_id = '12345'
-- ORDER BY ps1.scraped_at DESC;

-- Find properties with content changes
-- WITH latest_scrapes AS (
--     SELECT DISTINCT ON (property_id)
--         property_id,
--         scrape_hash,
--         scraped_at
--     FROM property_scrapes
--     WHERE scrape_status = 'success'
--     ORDER BY property_id, scraped_at DESC
-- ),
-- previous_scrapes AS (
--     SELECT DISTINCT ON (ps.property_id)
--         ps.property_id,
--         ps.scrape_hash,
--         ps.scraped_at
--     FROM property_scrapes ps
--     INNER JOIN latest_scrapes ls ON ps.property_id = ls.property_id
--     WHERE ps.scraped_at < ls.scraped_at
--     AND ps.scrape_status = 'success'
--     ORDER BY ps.property_id, ps.scraped_at DESC
-- )
-- SELECT
--     ls.property_id,
--     ls.scraped_at as latest_scrape,
--     ps.scraped_at as previous_scrape,
--     ls.scrape_hash != ps.scrape_hash as content_changed
-- FROM latest_scrapes ls
-- LEFT JOIN previous_scrapes ps ON ls.property_id = ps.property_id
-- WHERE ls.scrape_hash != ps.scrape_hash OR ps.scrape_hash IS NULL;

-- Get scrape statistics
-- SELECT
--     COUNT(*) as total_scrapes,
--     COUNT(DISTINCT property_id) as unique_properties,
--     COUNT(*) FILTER (WHERE scrape_status = 'success') as successful_scrapes,
--     COUNT(*) FILTER (WHERE scrape_status = 'failed') as failed_scrapes,
--     COUNT(DISTINCT scrape_hash) as unique_content_hashes,
--     MIN(scraped_at) as first_scrape,
--     MAX(scraped_at) as latest_scrape
-- FROM property_scrapes;

-- Find duplicate content (same hash, different properties)
-- SELECT scrape_hash, array_agg(DISTINCT property_id) as property_ids, COUNT(*) as count
-- FROM property_scrapes
-- WHERE scrape_hash IS NOT NULL
-- GROUP BY scrape_hash
-- HAVING COUNT(DISTINCT property_id) > 1
-- ORDER BY count DESC;

-- Record a new scrape
-- INSERT INTO property_scrapes (property_id, scrape_hash, scrape_status)
-- VALUES ($1, $2, 'success');

-- Record a failed scrape
-- INSERT INTO property_scrapes (property_id, scrape_status, error_message)
-- VALUES ($1, 'failed', $2);
