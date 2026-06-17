"""Widen properties.property_id from VARCHAR(15) to VARCHAR(50)

Revision ID: 006
Revises: 005
Create Date: 2026-06-17

`db/database.py` has declared `property_id VARCHAR(50)` for a long time,
but production was found to be `VARCHAR(15)` - a drift introduced by an
earlier untracked migration. The documented schema is the source of truth
for new test fixtures and future code; bringing prod into line removes
a footgun (an Alembic test inserting a `VARCHAR(15)`-overflowing fixture
silently rolls back on prod but passes locally).

Complication: the views `latest_properties_with_full_location` and
`properties_summary`, and the function `get_properties_by_town(TEXT)`,
all depend on `properties.property_id`. Postgres refuses to alter a
column type while a view rule references it, so the migration:

  1. drops `properties_summary` (depends on the main view),
  2. drops `get_properties_by_town` (returns the main view's row type),
  3. drops `latest_properties_with_full_location`,
  4. alters `properties.property_id` to VARCHAR(50),
  5. recreates all three from the canonical bodies in
     `db/create_properties_view.sql` (inlined here so the migration is
     self-contained and reproducible).

The view bodies inlined below are a snapshot of
`db/create_properties_view.sql` at this revision. If those views are
edited later, a follow-up migration should re-snapshot them; the
canonical SQL file is the source of truth in between.

Downgrade: re-narrowing to VARCHAR(15) requires that every existing
value fits. The downgrade refuses if any row violates that.
"""
from alembic import op
from sqlalchemy import text


# revision identifiers, used by Alembic.
revision = '006'
down_revision = '005'
branch_labels = None
depends_on = None


_RECREATE_MAIN_VIEW = """
CREATE OR REPLACE VIEW latest_properties_with_full_location AS
WITH latest_props AS (
    SELECT DISTINCT ON (property_id)
        p.*
    FROM properties p
    ORDER BY p.property_id, p.created_at DESC
),
property_locations AS (
    SELECT
        lp.id,
        lp.property_id,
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
        COALESCE(
            CASE WHEN place.place_type = 'postcode' THEN place.name END,
            postcode_parent.name,
            postcode_child.name
        ) as postcode,
        COALESCE(
            CASE WHEN place.place_type = 'locality' THEN place.name END,
            locality_parent.name,
            locality_grandparent.name
        ) as locality,
        COALESCE(
            CASE WHEN place.place_type = 'town' THEN place.name END,
            town_parent.name,
            town_grandparent.name,
            town_greatgrandparent.name
        ) as town,
        COALESCE(
            county_parent.name,
            county_grandparent.name,
            county_greatgrandparent.name,
            county_greatgreatgrandparent.name
        ) as county,
        pt.name as property_type,
        ot.name as offer_type,
        s.name as status,
        tt.name as tenure
    FROM latest_props lp
    LEFT JOIN property_state ps ON lp.property_id = ps.property_id
    LEFT JOIN addresses a ON lp.address_id = a.id
    LEFT JOIN places place ON a.place_id = place.id
    LEFT JOIN places postcode_parent ON place.parent_id = postcode_parent.id AND postcode_parent.place_type = 'postcode'
    LEFT JOIN LATERAL (
        SELECT name FROM places
        WHERE parent_id = place.id AND place_type = 'postcode'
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
    LEFT JOIN property_types pt ON lp.property_type_id = pt.id
    LEFT JOIN offer_types ot ON lp.offer_type_id = ot.id
    LEFT JOIN statuses s ON lp.status_id = s.id
    LEFT JOIN tenure_types tt ON lp.tenure_id = tt.id
)
SELECT * FROM property_locations;
"""

_RECREATE_FUNCTION = """
CREATE OR REPLACE FUNCTION get_properties_by_town(town_name TEXT)
RETURNS SETOF latest_properties_with_full_location AS $$
BEGIN
    RETURN QUERY
    SELECT *
    FROM latest_properties_with_full_location
    WHERE LOWER(latest_properties_with_full_location.town) = LOWER(town_name);
END;
$$ LANGUAGE plpgsql;
"""

_RECREATE_SUMMARY_VIEW = """
CREATE OR REPLACE VIEW properties_summary AS
SELECT
    property_id,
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
"""


def upgrade() -> None:
    # 1. Drop dependents. CASCADE on the main view also drops any other
    #    objects we may not have enumerated; the function depends on the
    #    main view's row type and must be dropped explicitly.
    op.execute(text("DROP VIEW IF EXISTS properties_summary CASCADE"))
    op.execute(text("DROP FUNCTION IF EXISTS get_properties_by_town(TEXT) CASCADE"))
    op.execute(text("DROP VIEW IF EXISTS latest_properties_with_full_location CASCADE"))

    # 2. The column widening itself.
    op.execute(text("ALTER TABLE properties ALTER COLUMN property_id TYPE VARCHAR(50)"))
    print("[006] properties.property_id widened to VARCHAR(50)")

    # 3. Recreate dependents in their original shape.
    op.execute(text(_RECREATE_MAIN_VIEW))
    op.execute(text(_RECREATE_FUNCTION))
    op.execute(text(_RECREATE_SUMMARY_VIEW))
    print("[006] views/function recreated against the widened column")


def downgrade() -> None:
    conn = op.get_bind()

    offender = conn.execute(text("""
        SELECT property_id
        FROM properties
        WHERE LENGTH(property_id) > 15
        LIMIT 1
    """)).scalar()

    if offender is not None:
        raise RuntimeError(
            f"Cannot downgrade properties.property_id to VARCHAR(15): "
            f"existing value '{offender}' is longer than 15 characters. "
            "Either delete the offending row(s) or skip the downgrade."
        )

    # Same dance in reverse: drop dependents, narrow the column, recreate.
    op.execute(text("DROP VIEW IF EXISTS properties_summary CASCADE"))
    op.execute(text("DROP FUNCTION IF EXISTS get_properties_by_town(TEXT) CASCADE"))
    op.execute(text("DROP VIEW IF EXISTS latest_properties_with_full_location CASCADE"))

    op.execute(text("ALTER TABLE properties ALTER COLUMN property_id TYPE VARCHAR(15)"))

    op.execute(text(_RECREATE_MAIN_VIEW))
    op.execute(text(_RECREATE_FUNCTION))
    op.execute(text(_RECREATE_SUMMARY_VIEW))
    print("[006] properties.property_id narrowed back to VARCHAR(15)")
