-- Migration: Add constraint to prevent orphan postcodes
--
-- Purpose: Ensure all postcodes have a parent (locality/town/county)
-- Prevents creation of postcodes with parent_id = NULL

-- Add check constraint
ALTER TABLE places
ADD CONSTRAINT postcodes_must_have_parent
CHECK (place_type != 'postcode' OR parent_id IS NOT NULL);

-- Add comment
COMMENT ON CONSTRAINT postcodes_must_have_parent ON places IS
'Ensures all postcodes have a parent. Postcodes must be linked to locality, town, or county.';

-- This constraint allows:
--   ✓ Counties with parent_id=NULL (top level)
--   ✓ Towns with parent_id pointing to county
--   ✓ Localities with parent_id pointing to town/county
--   ✓ Postcodes with parent_id pointing to locality/town/county
--
-- This constraint prevents:
--   ✗ Postcodes with parent_id=NULL (orphan postcodes)

-- Example valid inserts:
--   INSERT INTO places (name, place_type, parent_id) VALUES ('Berkshire', 'county', NULL);  -- OK
--   INSERT INTO places (name, place_type, parent_id) VALUES ('Reading', 'town', 5);         -- OK
--   INSERT INTO places (name, place_type, parent_id) VALUES ('RG1 7PN', 'postcode', 180);   -- OK
--
-- Example invalid insert:
--   INSERT INTO places (name, place_type, parent_id) VALUES ('RG1 7PN', 'postcode', NULL);  -- FAILS!
--   ERROR: new row for relation "places" violates check constraint "postcodes_must_have_parent"
