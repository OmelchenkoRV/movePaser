-- Migration: Fix Postcode Parent IDs (CORRECT VERSION)
--
-- Purpose: Update postcodes from town parent → locality parent
-- Source of truth: postcodes.io API (via coordinates)
-- Strategy: Leverage existing geocoding worker to fetch fresh data
--
-- Run: psql -U postgres -d rightmove_scraper -f db/migrate_postcode_parents_CORRECT.sql

BEGIN;

-- Show current state
DO $$
DECLARE
    town_parent_count INT;
    locality_parent_count INT;
    addresses_affected INT;
BEGIN
    SELECT COUNT(*) INTO town_parent_count
    FROM places pc
    JOIN places parent ON pc.parent_id = parent.id
    WHERE pc.place_type = 'postcode' AND parent.place_type = 'town';

    SELECT COUNT(*) INTO locality_parent_count
    FROM places pc
    JOIN places parent ON pc.parent_id = parent.id
    WHERE pc.place_type = 'postcode' AND parent.place_type = 'locality';

    SELECT COUNT(DISTINCT a.id) INTO addresses_affected
    FROM addresses a
    JOIN places pc ON a.place_id = pc.id
    JOIN places parent ON pc.parent_id = parent.id
    WHERE pc.place_type = 'postcode' AND parent.place_type = 'town';

    RAISE NOTICE '========================================';
    RAISE NOTICE ' Postcode Parent Migration';
    RAISE NOTICE ' (Using postcodes.io as source of truth)';
    RAISE NOTICE '========================================';
    RAISE NOTICE '';
    RAISE NOTICE 'Current state:';
    RAISE NOTICE '  Postcodes with town parent: %', town_parent_count;
    RAISE NOTICE '  Postcodes with locality parent: %', locality_parent_count;
    RAISE NOTICE '  Addresses affected: %', addresses_affected;
    RAISE NOTICE '';
    RAISE NOTICE 'Migration strategy:';
    RAISE NOTICE '  1. Keep existing postcodes (preserve IDs)';
    RAISE NOTICE '  2. Temporarily unlink addresses';
    RAISE NOTICE '  3. Geocoding worker fetches fresh data from postcodes.io';
    RAISE NOTICE '  4. Worker creates localities from admin_ward';
    RAISE NOTICE '  5. Worker updates postcode parent_id to locality';
    RAISE NOTICE '  6. Worker re-links addresses';
    RAISE NOTICE '';
END $$;

-- Create a temporary tracking table for this session
CREATE TEMP TABLE postcode_migration_log (
    postcode_id INTEGER,
    postcode_name TEXT,
    old_parent_id INTEGER,
    old_parent_name TEXT,
    migration_started_at TIMESTAMPTZ DEFAULT NOW()
);

-- Log postcodes that will be migrated
INSERT INTO postcode_migration_log (postcode_id, postcode_name, old_parent_id, old_parent_name)
SELECT
    pc.id,
    pc.name,
    pc.parent_id,
    parent.name
FROM places pc
JOIN places parent ON pc.parent_id = parent.id
WHERE pc.place_type = 'postcode'
  AND parent.place_type = 'town';

DO $$
DECLARE
    logged_count INT;
BEGIN
    SELECT COUNT(*) INTO logged_count FROM postcode_migration_log;
    RAISE NOTICE 'Logged % postcodes for migration tracking', logged_count;
    RAISE NOTICE '';
END $$;

-- Show sample of postcodes to be migrated
RAISE NOTICE 'Sample postcodes to migrate:';
SELECT
    postcode_name as postcode,
    old_parent_name as current_parent
FROM postcode_migration_log
ORDER BY postcode_name
LIMIT 10;

RAISE NOTICE '';

-- Step 1: Unlink addresses from postcodes with town parent
-- This forces geocoding worker to re-process them
RAISE NOTICE 'Step 1: Unlinking addresses from town-parent postcodes...';

UPDATE addresses a
SET place_id = NULL
FROM places pc
JOIN places parent ON pc.parent_id = parent.id
WHERE a.place_id = pc.id
  AND pc.place_type = 'postcode'
  AND parent.place_type = 'town';

DO $$
DECLARE
    unlinked_count INT;
BEGIN
    SELECT COUNT(*) INTO unlinked_count
    FROM addresses
    WHERE place_id IS NULL;

    RAISE NOTICE '  Unlinked % addresses', unlinked_count;
    RAISE NOTICE '';
END $$;

-- Step 2: Queue geocoding task
-- Worker will:
--   1. Find addresses with NULL place_id
--   2. Fetch coordinates from properties table
--   3. Call postcodes.io API
--   4. Extract admin_ward (locality), admin_district (town), admin_county
--   5. Create missing localities
--   6. Check if postcode already exists (our postcodes still exist!)
--   7. If postcode exists, reuse it (thanks to our fix in get_or_create_place!)
--   8. Link address to postcode (postcode parent_id now points to locality)

RAISE NOTICE 'Step 2: Queuing geocoding task...';

INSERT INTO task_queue (task_type, task_payload, status, created_at)
VALUES (
    'geocoding',
    '{"action": "reverse_geocode", "migration": true}'::jsonb,
    'pending',
    NOW()
);

-- Notify worker
NOTIFY task_geocoding;

RAISE NOTICE '  ✓ Geocoding task queued';
RAISE NOTICE '';

COMMIT;

-- Instructions for monitoring
DO $$
BEGIN
    RAISE NOTICE '========================================';
    RAISE NOTICE ' ✓ Migration Started';
    RAISE NOTICE '========================================';
    RAISE NOTICE '';
    RAISE NOTICE 'What happens next:';
    RAISE NOTICE '  1. Geocoding worker processes unlinked addresses';
    RAISE NOTICE '  2. Fetches admin_ward from postcodes.io API';
    RAISE NOTICE '  3. Creates missing localities';
    RAISE NOTICE '  4. Existing postcodes found and reused';
    RAISE NOTICE '  5. Postcode parent_id updated to locality';
    RAISE NOTICE '  6. Addresses re-linked to postcodes';
    RAISE NOTICE '';
    RAISE NOTICE 'Monitor progress:';
    RAISE NOTICE '  docker compose logs -f postgres_worker | grep -i geocod';
    RAISE NOTICE '';
    RAISE NOTICE 'Check completion:';
    RAISE NOTICE '  SELECT COUNT(*) FROM addresses WHERE place_id IS NULL;';
    RAISE NOTICE '  (Should reach 0 when complete)';
    RAISE NOTICE '';
    RAISE NOTICE 'Verify postcodes updated:';
    RAISE NOTICE '  SELECT parent.place_type, COUNT(*)';
    RAISE NOTICE '  FROM places pc';
    RAISE NOTICE '  JOIN places parent ON pc.parent_id = parent.id';
    RAISE NOTICE '  WHERE pc.place_type = ''postcode''';
    RAISE NOTICE '  GROUP BY parent.place_type;';
    RAISE NOTICE '';
END $$;
