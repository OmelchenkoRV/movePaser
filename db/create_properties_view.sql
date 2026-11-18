-- Create view for latest unique properties with location data
-- Uses hierarchical places system to extract town, county, and postcode
--
-- One row per house (dwelling), not per listing: requires v_dwelling_latest
-- (Alembic 021) and its verdict column (Alembic 023). Re-run this file, then
-- db/create_context_views.sql, after changing either.

-- First, create a view for all latest properties with their location hierarchy
CREATE OR REPLACE VIEW latest_properties_with_full_location AS
WITH latest_props AS (
    -- One row per house (FR-8.10): the latest snapshot of the dwelling's
    -- representative listing in v_dwelling_latest (a live listing before
    -- one off the market, an agreed sale before one still available, then
    -- the lowest price). A house advertised by two agents, or relisted,
    -- counts once, and is off the market only when all its listings are.
    -- FR-8.11: the house's live listings, and the earliest added_on across
    -- its listings, so that time on the market does not restart with a
    -- relist. added_on is stored as DD/MM/YYYY text (ISO in test data).
    -- FR-8.13: the house's verdict (Alembic 023).
    SELECT p.*,
           dl.dwelling_id,
           dl.live_listings,
           fa.first_added_on,
           dl.verdict
    FROM v_dwelling_latest dl
    JOIN listing_snapshots p ON p.id = dl.listing_snapshot_id
    LEFT JOIN LATERAL (
        SELECT min(CASE
                       WHEN s.added_on ~ '^\d{2}/\d{2}/\d{4}$' THEN to_date(s.added_on, 'DD/MM/YYYY')
                       WHEN s.added_on ~ '^\d{4}-\d{2}-\d{2}$' THEN s.added_on::date
                   END) AS first_added_on
        FROM listings l
        JOIN listing_snapshots s ON s.listing_id = l.listing_id
        WHERE l.dwelling_id = dl.dwelling_id
    ) fa ON true
),
property_locations AS (
    -- Get location data by traversing the places hierarchy
    SELECT
        lp.id,
        lp.listing_id,
        ps.url,
        lp.price,
        lp.bedrooms,
        lp.bathrooms,
        lp.latitude,
        lp.longitude,
        lp.description,
        lp.added_on,
        lp.reduced_on,
        lp.size,
        lp.council_tax_band,
        lp.minio_images,
        lp.created_at,
        lp.offer_type_id,
        lp.property_type_id,
        lp.status_id,
        lp.tenure_id,
        lp.address_id,
        a.place_id,
        a.building,
        a.display_address,
        -- Extract postcode (the place itself if it's a postcode, parent postcode, or child postcode of locality)
        COALESCE(
            CASE WHEN place.place_type = 'postcode' THEN place.name END,
            postcode_parent.name,
            postcode_child.name
        ) as postcode,
        -- Extract locality (the place itself if it's a locality, or find parent locality)
        COALESCE(
            CASE WHEN place.place_type = 'locality' THEN place.name END,
            locality_parent.name,
            locality_grandparent.name
        ) as locality,
        -- Extract town (traverse up to find town)
        COALESCE(
            CASE WHEN place.place_type = 'town' THEN place.name END,
            town_parent.name,
            town_grandparent.name,
            town_greatgrandparent.name
        ) as town,
        -- Extract county (traverse up to find county)
        COALESCE(
            county_parent.name,
            county_grandparent.name,
            county_greatgrandparent.name,
            county_greatgreatgrandparent.name
        ) as county,
        -- Property type, offer type, status, tenure names
        pt.name as property_type,
        ot.name as offer_type,
        s.name as status,
        tt.name as tenure,
        -- FR-8.11, at the end so CREATE OR REPLACE VIEW keeps the old columns
        lp.dwelling_id,
        lp.live_listings,
        lp.first_added_on,
        -- FR-8.13, after them for the same reason
        lp.verdict
    FROM latest_props lp
    LEFT JOIN listing_state ps ON lp.listing_id = ps.listing_id
    LEFT JOIN addresses a ON lp.address_id = a.id
    LEFT JOIN places place ON a.place_id = place.id
    -- Traverse hierarchy to find parent places
    LEFT JOIN places postcode_parent ON place.parent_id = postcode_parent.id AND postcode_parent.place_type = 'postcode'
    -- Also look for postcodes as children of the locality (new hierarchy: Locality → Postcode)
    -- ORDER BY makes the pick deterministic when a locality has several postcodes
    LEFT JOIN LATERAL (
        SELECT name FROM places
        WHERE parent_id = place.id AND place_type = 'postcode'
        ORDER BY places.name
        LIMIT 1
    ) postcode_child ON true
    LEFT JOIN places locality_parent ON place.parent_id = locality_parent.id AND locality_parent.place_type = 'locality'
    LEFT JOIN places locality_grandparent ON postcode_parent.parent_id = locality_grandparent.id AND locality_grandparent.place_type = 'locality'
    LEFT JOIN places town_parent ON place.parent_id = town_parent.id AND town_parent.place_type = 'town'
    LEFT JOIN places town_grandparent ON locality_parent.parent_id = town_grandparent.id AND town_grandparent.place_type = 'town'
    LEFT JOIN places town_greatgrandparent ON postcode_parent.parent_id = town_greatgrandparent.id AND town_greatgrandparent.place_type = 'town'
    LEFT JOIN places county_parent ON town_parent.parent_id = county_parent.id AND county_parent.place_type = 'county'
    LEFT JOIN places county_grandparent ON town_grandparent.parent_id = county_grandparent.id AND county_grandparent.place_type = 'county'
    LEFT JOIN places county_greatgrandparent ON town_greatgrandparent.parent_id = county_greatgrandparent.id AND county_greatgrandparent.place_type = 'county'
    LEFT JOIN places county_greatgreatgrandparent ON place.parent_id = county_greatgreatgrandparent.id AND county_greatgreatgrandparent.place_type = 'county'
    -- Join reference tables
    LEFT JOIN property_types pt ON lp.property_type_id = pt.id
    LEFT JOIN offer_types ot ON lp.offer_type_id = ot.id
    LEFT JOIN statuses s ON lp.status_id = s.id
    LEFT JOIN tenure_types tt ON lp.tenure_id = tt.id
)
SELECT * FROM property_locations;

-- Drop existing function if it exists (needed when changing return type)
DROP FUNCTION IF EXISTS get_properties_by_town(TEXT);

-- Create a function to filter properties by town (parameterized view)
-- Simplified version: returns the same type as the view, avoiding type mismatches
CREATE OR REPLACE FUNCTION get_properties_by_town(town_name TEXT)
RETURNS SETOF latest_properties_with_full_location AS $$
BEGIN
    RETURN QUERY
    SELECT *
    FROM latest_properties_with_full_location
    WHERE LOWER(latest_properties_with_full_location.town) = LOWER(town_name);
END;
$$ LANGUAGE plpgsql;

-- Create a simplified view with just the most important columns
CREATE OR REPLACE VIEW properties_summary AS
SELECT
    listing_id,
    url,
    price,
    bedrooms,
    bathrooms,
    display_address,
    postcode,
    locality,
    town,
    county,
    property_type,
    offer_type,
    status,
    tenure,
    size,
    council_tax_band,
    added_on,
    reduced_on,
    latitude,
    longitude,
    created_at
FROM latest_properties_with_full_location
ORDER BY created_at DESC;

-- Example usage:
-- Get all unique properties:
-- SELECT * FROM properties_summary;
--
-- Get properties in a specific town:
-- SELECT * FROM get_properties_by_town('Guildford');
-- SELECT * FROM get_properties_by_town('Epsom');
--
-- Get full details for all properties:
-- SELECT * FROM latest_properties_with_full_location;
--
-- Get properties in a specific town with full details:
-- SELECT * FROM get_properties_by_town('Guildford') ORDER BY price;
