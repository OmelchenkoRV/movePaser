-- Migration: Remove postcode parent constraint
--
-- Reason: Scraper creates postcodes first, then geocoding fills in parent_id later
-- The strict constraint prevents the normal scraping workflow
--
-- This migration allows:
--   - Postcodes to be created with parent_id = NULL initially
--   - Geocoding worker fills in parent_id asynchronously
--   - No data loss or errors during scraping

-- Drop the constraint
ALTER TABLE places DROP CONSTRAINT IF EXISTS postcodes_must_have_parent;

-- Add comment explaining the change
COMMENT ON TABLE places IS
'Hierarchical geography: county → town → locality → postcode.
Postcodes may have NULL parent_id initially (filled by geocoding worker).';

-- Verification query (optional - run to check orphan postcodes)
-- SELECT COUNT(*) as orphan_postcodes FROM places WHERE place_type = 'postcode' AND parent_id IS NULL;
