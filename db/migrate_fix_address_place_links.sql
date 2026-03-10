-- Migration: Fix Address Place Links
--
-- Purpose: Link addresses to places table via place_id
-- Addresses have coordinates but place_id is NULL
--
-- Steps:
--   1. Create missing postcodes in places table
--   2. Link addresses to postcodes via place_id
--   3. Later: Geocoding fills in parent_id for hierarchy
--
-- Run: psql -U postgres -d rightmove_scraper -f db/migrate_fix_address_place_links.sql

BEGIN;

-- Check current status
DO $$
DECLARE
    total_addr INT;
    linked_addr INT;
    missing_links INT;
BEGIN
    SELECT COUNT(*), COUNT(place_id), COUNT(*) - COUNT(place_id)
    INTO total_addr, linked_addr, missing_links
    FROM addresses;

    RAISE NOTICE 'Current status:';
    RAISE NOTICE '  Total addresses: %', total_addr;
    RAISE NOTICE '  Linked to places: %', linked_addr;
    RAISE NOTICE '  Missing place_id: %', missing_links;
END $$;

-- Step 1: Create missing postcodes in places table
RAISE NOTICE 'Step 1: Creating missing postcodes in places table...';

INSERT INTO places (name, place_type, parent_id, created_at)
SELECT DISTINCT
    a.postcode,
    'postcode',
    NULL,  -- Will be filled by geocoding worker
    NOW()
FROM addresses a
WHERE a.postcode IS NOT NULL
  AND a.postcode != ''
  AND NOT EXISTS (
    SELECT 1 FROM places p
    WHERE p.name = a.postcode
      AND p.place_type = 'postcode'
  )
ON CONFLICT (name, place_type) DO NOTHING;

-- Show how many postcodes exist
DO $$
DECLARE
    postcode_count INT;
BEGIN
    SELECT COUNT(*) INTO postcode_count FROM places WHERE place_type = 'postcode';
    RAISE NOTICE 'Total postcodes in places table: %', postcode_count;
END $$;

-- Step 2: Link addresses to postcodes
RAISE NOTICE 'Step 2: Linking addresses to postcodes via place_id...';

UPDATE addresses a
SET
    place_id = p.id,
    updated_at = NOW()
FROM places p
WHERE a.postcode = p.name
  AND p.place_type = 'postcode'
  AND a.place_id IS NULL;

-- Show results
DO $$
DECLARE
    total_addr INT;
    linked_addr INT;
    still_missing INT;
    link_pct DECIMAL;
BEGIN
    SELECT
        COUNT(*),
        COUNT(place_id),
        COUNT(*) - COUNT(place_id),
        ROUND(100.0 * COUNT(place_id) / COUNT(*), 2)
    INTO total_addr, linked_addr, still_missing, link_pct
    FROM addresses;

    RAISE NOTICE 'Results after linking:';
    RAISE NOTICE '  Total addresses: %', total_addr;
    RAISE NOTICE '  Linked to places: %', linked_addr;
    RAISE NOTICE '  Still missing place_id: %', still_missing;
    RAISE NOTICE '  Link percentage: %%', link_pct;
END $$;

-- Verify places hierarchy
RAISE NOTICE 'Places hierarchy status:';

SELECT
    place_type,
    COUNT(*) as total,
    COUNT(parent_id) as with_parent,
    COUNT(*) - COUNT(parent_id) as orphaned
FROM places
GROUP BY place_type
ORDER BY
    CASE place_type
        WHEN 'county' THEN 1
        WHEN 'town' THEN 2
        WHEN 'locality' THEN 3
        WHEN 'postcode' THEN 4
    END;

-- Sample linked addresses
RAISE NOTICE 'Sample linked addresses (first 10):';

SELECT
    a.id,
    a.full_address,
    a.postcode,
    p.name as place_name,
    p.place_type,
    p.parent_id IS NOT NULL as has_parent
FROM addresses a
JOIN places p ON a.place_id = p.id
LIMIT 10;

COMMIT;

-- Add comment
COMMENT ON COLUMN addresses.place_id IS
'Foreign key to places table. Links address to postcode in places hierarchy.
Filled by geocoding worker or this migration script.';

-- Success message
DO $$
BEGIN
    RAISE NOTICE '';
    RAISE NOTICE '========================================';
    RAISE NOTICE ' ✓ Migration Complete';
    RAISE NOTICE '========================================';
    RAISE NOTICE '';
    RAISE NOTICE 'Next steps:';
    RAISE NOTICE '  1. Queue geocoding task to build place hierarchy:';
    RAISE NOTICE '     INSERT INTO task_queue (channel, payload, status, created_at)';
    RAISE NOTICE '     VALUES (''task_geocoding'', ''{"action": "build_hierarchy"}'', ''pending'', NOW());';
    RAISE NOTICE '     NOTIFY task_geocoding;';
    RAISE NOTICE '';
    RAISE NOTICE '  2. This will fill parent_id for postcodes (linking to locality/town/county)';
    RAISE NOTICE '';
END $$;
