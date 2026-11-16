-- Database queries for rightmove_scraper (Snapshot Approach)

-- ========================================
-- LATEST SNAPSHOTS (Current State)
-- ========================================

-- View latest snapshot for all properties
SELECT DISTINCT ON (listing_id)
    id, listing_id, address, price, status, bedrooms, property_type,
    scraped_at, created_at
FROM listing_snapshots
ORDER BY listing_id, created_at DESC;

-- Count unique properties
SELECT COUNT(DISTINCT listing_id) as unique_properties FROM listing_snapshots;

-- Get latest snapshot for a specific property
SELECT * FROM listing_snapshots
WHERE listing_id = '169356884'
ORDER BY created_at DESC
LIMIT 1;

-- ========================================
-- PRICE TRACKING
-- ========================================

-- View full price history for a specific property
SELECT listing_id, price, status, scraped_at, created_at
FROM listing_snapshots
WHERE listing_id = '169356884'
ORDER BY created_at DESC;

-- Find properties with price changes
SELECT listing_id, COUNT(DISTINCT price) as price_count,
       MIN(price) as lowest_price, MAX(price) as highest_price
FROM listing_snapshots
WHERE price IS NOT NULL
GROUP BY listing_id
HAVING COUNT(DISTINCT price) > 1
ORDER BY price_count DESC;

-- Show price change timeline for a property
SELECT listing_id, price, status,
       scraped_at,
       LAG(price) OVER (PARTITION BY listing_id ORDER BY created_at) as previous_price,
       created_at
FROM listing_snapshots
WHERE listing_id = '169356884'
ORDER BY created_at DESC;

-- ========================================
-- STATUS TRACKING
-- ========================================

-- Find properties that changed to SOLD STC
SELECT DISTINCT ON (listing_id)
    listing_id, address, price, status, created_at
FROM listing_snapshots
WHERE status LIKE '%SOLD%'
ORDER BY listing_id, created_at DESC;

-- View status change history for a property
SELECT listing_id, status, price, created_at
FROM listing_snapshots
WHERE listing_id = '169356884'
ORDER BY created_at DESC;

-- ========================================
-- STATISTICS
-- ========================================

-- Get average price from latest snapshots
WITH latest AS (
    SELECT DISTINCT ON (listing_id) price
    FROM listing_snapshots
    ORDER BY listing_id, created_at DESC
)
SELECT AVG(CAST(REPLACE(REPLACE(price, '£', ''), ',', '') AS NUMERIC)) as avg_price
FROM latest
WHERE price IS NOT NULL;

-- Count snapshots per property
SELECT listing_id, COUNT(*) as snapshot_count
FROM listing_snapshots
GROUP BY listing_id
ORDER BY snapshot_count DESC;

-- Properties scraped most recently
SELECT DISTINCT ON (listing_id)
    listing_id, address, price, scraped_at
FROM listing_snapshots
ORDER BY listing_id, scraped_at DESC;

-- ========================================
-- FILTERING (Latest Snapshots Only)
-- ========================================

-- Get properties by bedroom count (latest snapshot)
WITH latest AS (
    SELECT DISTINCT ON (listing_id) *
    FROM listing_snapshots
    ORDER BY listing_id, created_at DESC
)
SELECT listing_id, address, bedrooms, price
FROM latest
WHERE bedrooms = '3'
ORDER BY price;

-- Find properties by property type (latest snapshot)
WITH latest AS (
    SELECT DISTINCT ON (listing_id) *
    FROM listing_snapshots
    ORDER BY listing_id, created_at DESC
)
SELECT listing_id, address, property_type, price
FROM latest
WHERE property_type LIKE '%Terrace%'
ORDER BY price;

-- Properties with most images (latest snapshot)
WITH latest AS (
    SELECT DISTINCT ON (listing_id) *
    FROM listing_snapshots
    ORDER BY listing_id, created_at DESC
)
SELECT listing_id, address, images_count
FROM latest
ORDER BY images_count DESC
LIMIT 10;

-- ========================================
-- CLEANUP
-- ========================================

-- Delete all snapshots for a specific property
-- DELETE FROM listing_snapshots WHERE listing_id = '169356884';

-- Delete all properties (use with caution!)
-- DELETE FROM listing_snapshots;

-- Drop the table (use with caution!)
-- DROP TABLE listing_snapshots;
