"""listing_floorplans.living_area_sqft: the floor area less the garage and porch

Revision ID: 043
Revises: 042
Create Date: 2026-12-14

FR-7.19: the total a plan prints counts everything it draws, as a rule an
integral garage and a porch too ("Total floor area 109.5 sq.m. (1,179
sq.ft.)" with a 12.5 m² garage). An EPC, a surveyor and most buyers count
the living space only, so a listing's size against theirs needs both.

area_excludes_garage: whether the floor area already leaves the garage
out. The floor-area reader (utils/floorplan_area.py) sets it: a total
printed with the garage's own area after it ("Approximate total area
1,018 ft² ... Garage 152 ft²") or "excluding garage" does, and a sum of
rooms always does. NULL with no floor area, and on plans read before this
revision until `manage_photos.py floorplan-areas --garage-unknown` reads
them again; rooms' sums are set here, since they never count a garage.

living_area_sqft: the floor area less the rooms the plan names as a
garage (when the area counts it) or a porch, each by the dimensions read
with it (FR-7.21). Worked out by PostgreSQL from area_sqft,
area_excludes_garage and rooms, so reading the area or the rooms again
updates it. NULL until both are read, when the plan has a garage and
area_excludes_garage is not known, and when less than 100 sq ft is left
(a misread).

living_area_exact: false when a garage or porch it should take off has no
dimensions read, so living_area_sqft is too high by that room; NULL with
no living area.
"""
from alembic import op


# revision identifiers, used by Alembic.
revision = '043'
down_revision = '042'
branch_labels = None
depends_on = None

# Kinds of room (utils/floorplan_rooms.py, ROOM_WORDS) that are no living space.
# A garage's kind also covers a carport.
_TAKEN_OFF = """(r->>'kind' = 'porch' OR (r->>'kind' = 'garage' AND NOT coalesce(excludes_garage, false)))"""


def upgrade() -> None:
    op.execute(f"""
        CREATE FUNCTION floorplan_living_sqft(area_sqft integer, excludes_garage boolean, rooms jsonb)
        RETURNS integer LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
            SELECT CASE
                WHEN area_sqft IS NULL OR rooms IS NULL OR jsonb_typeof(rooms) <> 'array' THEN NULL
                WHEN excludes_garage IS NULL
                     AND EXISTS (SELECT 1 FROM jsonb_array_elements(rooms) r WHERE r->>'kind' = 'garage') THEN NULL
                ELSE (SELECT CASE WHEN left_over >= 100 THEN left_over END FROM (
                        SELECT area_sqft - round(coalesce(sum(
                                   (r->'size_m'->>0)::numeric * (r->'size_m'->>1)::numeric * 10.7639), 0))::integer
                               AS left_over
                        FROM jsonb_array_elements(rooms) r
                        WHERE {_TAKEN_OFF}
                          AND jsonb_typeof(r->'size_m') = 'array' AND jsonb_array_length(r->'size_m') = 2
                     ) t)
            END
        $$
    """)
    op.execute(f"""
        CREATE FUNCTION floorplan_living_exact(area_sqft integer, excludes_garage boolean, rooms jsonb)
        RETURNS boolean LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
            SELECT CASE
                WHEN floorplan_living_sqft(area_sqft, excludes_garage, rooms) IS NULL THEN NULL
                ELSE NOT EXISTS (
                    SELECT 1 FROM jsonb_array_elements(rooms) r
                    WHERE {_TAKEN_OFF}
                      AND (jsonb_typeof(r->'size_m') IS DISTINCT FROM 'array'
                           OR jsonb_array_length(r->'size_m') <> 2))
            END
        $$
    """)
    op.execute("""ALTER TABLE listing_floorplans
                  ADD COLUMN area_excludes_garage boolean
                      CONSTRAINT listing_floorplans_excludes_garage_with_area
                      CHECK (area_excludes_garage IS NULL OR area_sqft IS NOT NULL)""")
    op.execute("UPDATE listing_floorplans SET area_excludes_garage = true WHERE area_source = 'ROOMS'")
    op.execute("""ALTER TABLE listing_floorplans
                  ADD COLUMN living_area_sqft integer
                      GENERATED ALWAYS AS (floorplan_living_sqft(area_sqft, area_excludes_garage, rooms)) STORED,
                  ADD COLUMN living_area_exact boolean
                      GENERATED ALWAYS AS (floorplan_living_exact(area_sqft, area_excludes_garage, rooms)) STORED""")
    op.execute("""COMMENT ON COLUMN listing_floorplans.area_excludes_garage IS
                  'Whether area_sqft already leaves the garage out (FR-7.19); NULL with no area, or not read yet'""")
    op.execute("""COMMENT ON COLUMN listing_floorplans.living_area_sqft IS
                  'area_sqft less the garage and porch the plan names (FR-7.19, FR-7.21); NULL when not known'""")
    op.execute("""COMMENT ON COLUMN listing_floorplans.living_area_exact IS
                  'false when a garage or porch to take off had no dimensions, so living_area_sqft is too high'""")


def downgrade() -> None:
    op.execute("""ALTER TABLE listing_floorplans
                  DROP COLUMN living_area_exact,
                  DROP COLUMN living_area_sqft,
                  DROP COLUMN area_excludes_garage""")
    op.execute("DROP FUNCTION floorplan_living_exact(integer, boolean, jsonb)")
    op.execute("DROP FUNCTION floorplan_living_sqft(integer, boolean, jsonb)")
