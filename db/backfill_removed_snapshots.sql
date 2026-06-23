-- One-shot data backfill for historical removed snapshots that were
-- written BEFORE scraper_service._handle_removed_property started
-- inheriting display fields from the previous snapshot.
--
-- Symptom: email cards for these snapshots rendered as
--   "Price not available - N/A bed Unknown type"
--   "Location not available"
-- Because every field except status / description was NULL.
--
-- Fix: walk each removed snapshot back to its most recent NON-removed
-- predecessor and copy the display fields forward.
--
-- USAGE (run once on the VPS, after deploying the code change that
-- writes inherited snapshots going forward):
--   psql "$DATABASE_URL" -f db/backfill_removed_snapshots.sql
--
-- Idempotent: COALESCE leaves already-populated fields untouched, so
-- re-running is a no-op. The CASE on description also replaces the
-- "Property removed by agent" placeholder, since that's effectively
-- empty content for the email card body.

\echo '======================================================================'
\echo 'Preview: removed snapshots eligible for backfill'
\echo '======================================================================'

WITH removed_status AS (
    SELECT id FROM statuses WHERE LOWER(name) = 'off the market' LIMIT 1
)
SELECT
    p.property_id,
    p.created_at AS removed_at,
    p.price IS NULL                                        AS price_null,
    p.bedrooms IS NULL                                     AS bedrooms_null,
    p.address_id IS NULL                                   AS address_null,
    p.description = 'Property off the market'            AS desc_is_placeholder
FROM properties p
JOIN removed_status rs ON p.status_id = rs.id
WHERE p.price IS NULL
   OR p.bedrooms IS NULL
   OR p.address_id IS NULL
   OR p.description = 'Property off the market'
ORDER BY p.created_at DESC;

\echo ''
\echo '======================================================================'
\echo 'Backfill (inside a transaction; review then COMMIT or ROLLBACK)'
\echo '======================================================================'

BEGIN;

WITH removed_status AS (
    SELECT id AS removed_status_id FROM statuses WHERE LOWER(name) = 'off the market' LIMIT 1
),
needing_backfill AS (
    SELECT
        p.id           AS removed_snapshot_id,
        p.property_id,
        p.created_at,
        p.price, p.bedrooms, p.bathrooms, p.description,
        p.added_on, p.reduced_on, p.size, p.council_tax_band,
        p.latitude, p.longitude,
        p.property_type_id, p.offer_type_id, p.tenure_id,
        p.address_id
    FROM properties p
    JOIN removed_status rs ON p.status_id = rs.removed_status_id
    WHERE p.price IS NULL
       OR p.bedrooms IS NULL
       OR p.address_id IS NULL
       OR p.description = 'Property off the market'
),
predecessor AS (
    SELECT
        nb.removed_snapshot_id,
        prev.price                AS p_price,
        prev.bedrooms             AS p_bedrooms,
        prev.bathrooms            AS p_bathrooms,
        prev.description          AS p_description,
        prev.added_on             AS p_added_on,
        prev.reduced_on           AS p_reduced_on,
        prev.size                 AS p_size,
        prev.council_tax_band     AS p_council_tax_band,
        prev.latitude             AS p_latitude,
        prev.longitude            AS p_longitude,
        prev.property_type_id     AS p_property_type_id,
        prev.offer_type_id        AS p_offer_type_id,
        prev.tenure_id            AS p_tenure_id,
        prev.address_id           AS p_address_id
    FROM needing_backfill nb
    LEFT JOIN LATERAL (
        SELECT *
        FROM properties earlier
        JOIN removed_status rs ON true     -- bring removed_status_id into scope
        WHERE earlier.property_id = nb.property_id
          AND earlier.created_at  < nb.created_at
          AND earlier.status_id  IS DISTINCT FROM rs.removed_status_id
        ORDER BY earlier.created_at DESC
        LIMIT 1
    ) prev ON true
)
UPDATE properties p
SET
    price             = COALESCE(p.price,             pre.p_price),
    bedrooms          = COALESCE(p.bedrooms,          pre.p_bedrooms),
    bathrooms         = COALESCE(p.bathrooms,         pre.p_bathrooms),
    -- Replace the placeholder text with the real description when we have
    -- one; leave any genuine current description alone.
    description       = CASE
        WHEN p.description IS NULL
             OR p.description = 'Property off the market'
            THEN COALESCE(pre.p_description, p.description)
        ELSE p.description
    END,
    added_on          = COALESCE(p.added_on,          pre.p_added_on),
    reduced_on        = COALESCE(p.reduced_on,        pre.p_reduced_on),
    size              = COALESCE(p.size,              pre.p_size),
    council_tax_band  = COALESCE(p.council_tax_band,  pre.p_council_tax_band),
    latitude          = COALESCE(p.latitude,          pre.p_latitude),
    longitude         = COALESCE(p.longitude,         pre.p_longitude),
    property_type_id  = COALESCE(p.property_type_id,  pre.p_property_type_id),
    offer_type_id     = COALESCE(p.offer_type_id,     pre.p_offer_type_id),
    tenure_id         = COALESCE(p.tenure_id,         pre.p_tenure_id),
    address_id        = COALESCE(p.address_id,        pre.p_address_id)
FROM predecessor pre
WHERE pre.removed_snapshot_id = p.id;

\echo ''
\echo '----------------------------------------------------------------------'
\echo 'Verify: same snapshots after backfill (should mostly show false flags)'
\echo '----------------------------------------------------------------------'

WITH removed_status AS (
    SELECT id FROM statuses WHERE LOWER(name) = 'off the market' LIMIT 1
)
SELECT
    p.property_id,
    p.price,
    p.bedrooms,
    p.address_id,
    LEFT(COALESCE(p.description, '(null)'), 60) AS description_preview
FROM properties p
JOIN removed_status rs ON p.status_id = rs.id
ORDER BY p.created_at DESC
LIMIT 30;

\echo ''
\echo '======================================================================'
\echo 'Transaction is OPEN. Run:'
\echo '  COMMIT;    -- persist backfill'
\echo '  ROLLBACK;  -- undo'
\echo '======================================================================'
