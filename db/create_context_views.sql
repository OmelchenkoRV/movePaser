-- Create context-aware views for properties
-- This adds market_search context support using place_transitions

-- Step 1: Rename existing properties_summary to properties_summary_canonical
-- (Preserves the original canonical view)
DROP VIEW IF EXISTS properties_summary CASCADE;
CREATE OR REPLACE VIEW properties_summary_canonical AS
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

-- Step 2: Create properties_summary_market with transitions applied
-- This view applies market_search context transformations
CREATE OR REPLACE VIEW properties_summary_market AS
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
        -- Extract postcode (canonical)
        COALESCE(
            CASE WHEN place.place_type = 'postcode' THEN place.name END,
            postcode_parent.name,
            postcode_child.name
        ) as postcode,
        -- Extract locality (canonical)
        COALESCE(
            CASE WHEN place.place_type = 'locality' THEN place.name END,
            locality_parent.name,
            locality_grandparent.name
        ) as locality,
        -- Extract town ID for transition lookup
        COALESCE(
            CASE WHEN place.place_type = 'town' THEN place.id END,
            town_parent.id,
            town_grandparent.id,
            town_greatgrandparent.id
        ) as town_id,
        -- Extract county ID for transition lookup
        COALESCE(
            county_parent.id,
            county_grandparent.id,
            county_greatgrandparent.id,
            county_greatgreatgrandparent.id
        ) as county_id,
        -- Property type, offer type, status, tenure names
        pt.name as property_type,
        ot.name as offer_type,
        s.name as status,
        tt.name as tenure,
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
),
property_with_transitions AS (
    SELECT
        pl.*,
        -- Apply transition to town
        town_resolved.resolved_name as town,
        -- Apply transition to county
        county_resolved.resolved_name as county
    FROM property_locations pl
    -- Apply market_search transition to town
    CROSS JOIN LATERAL apply_place_transition(
        pl.town_id,
        'market_search'
    ) AS town_resolved
    -- Apply market_search transition to county
    CROSS JOIN LATERAL apply_place_transition(
        pl.county_id,
        'market_search'
    ) AS county_resolved
)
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
    created_at,
    -- FR-8.11, at the end so CREATE OR REPLACE VIEW keeps the old columns
    dwelling_id,
    live_listings,
    first_added_on,
    -- FR-8.13
    verdict
FROM property_with_transitions
ORDER BY created_at DESC;

-- Step 3: Make properties_summary point to market view (default behavior)
-- This ensures existing queries use market context by default
CREATE OR REPLACE VIEW properties_summary AS
SELECT * FROM properties_summary_market;

-- Step 4: Update get_properties_by_town function to use market view
DROP FUNCTION IF EXISTS get_properties_by_town(TEXT);
CREATE OR REPLACE FUNCTION get_properties_by_town(town_name TEXT)
RETURNS TABLE (
    listing_id VARCHAR,
    url VARCHAR,
    price INTEGER,
    bedrooms INTEGER,
    bathrooms INTEGER,
    display_address TEXT,
    postcode TEXT,
    locality TEXT,
    town TEXT,
    county TEXT,
    property_type VARCHAR,
    offer_type VARCHAR,
    status VARCHAR,
    tenure VARCHAR,
    size FLOAT,
    council_tax_band VARCHAR,
    added_on DATE,
    reduced_on DATE,
    latitude DECIMAL,
    longitude DECIMAL,
    created_at TIMESTAMP
) AS $$
BEGIN
    RETURN QUERY
    SELECT
        psm.listing_id,
        psm.url,
        psm.price,
        psm.bedrooms,
        psm.bathrooms,
        psm.display_address,
        psm.postcode,
        psm.locality,
        psm.town,
        psm.county,
        psm.property_type,
        psm.offer_type,
        psm.status,
        psm.tenure,
        psm.size,
        psm.council_tax_band,
        psm.added_on,
        psm.reduced_on,
        psm.latitude,
        psm.longitude,
        psm.created_at
    FROM properties_summary_market psm
    WHERE LOWER(psm.town) = LOWER(town_name);
END;
$$ LANGUAGE plpgsql;

-- Comments for documentation
COMMENT ON VIEW properties_summary_canonical IS 'Canonical view showing postcode.io administrative truth without any transformations';
COMMENT ON VIEW properties_summary_market IS 'Market-search view with place_transitions applied for market_search context';
COMMENT ON VIEW properties_summary IS 'Default view (points to market view for Rightmove-like behavior)';
