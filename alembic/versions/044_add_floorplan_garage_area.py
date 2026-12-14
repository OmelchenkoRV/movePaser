"""listing_floorplans.area_garage_sqft: the garage's own area, when the plan prints one

Revision ID: 044
Revises: 043
Create Date: 2026-12-14

FR-7.19: some plans print each part's area under the total ("Approximate
Gross Internal Area 1181 sq ft (Including Garage) / Ground Floor Area 499
/ First Floor Area 481 / Garage Area 201 sq ft"). The garage's printed
area counts its walls and any store in it, so it is a truer figure to
take off for the living area than the garage's inside dimensions (5.00 x
2.70 m, 145 sq ft, on that plan): 980 sq ft rather than 1,036.

area_garage_sqft: the garage's own area as printed, read with the floor
area (utils/floorplan_area.py); NULL when the plan prints none, and with
no floor area.

living_area_sqft now takes off the printed garage area when there is one
and the floor area counts the garage, else the garage rooms' dimensions
as before; living_area_exact counts a printed garage area as exact.

Revision 043's reader took "(Including Garage)" followed by a floor's
area for a total printed without its garage, and so left the garage in
the living area. The plans whose rooms name a garage have
area_excludes_garage cleared here, so `manage_photos.py floorplan-areas
--garage-unknown` reads them again with the corrected reader, which also
stores their garage areas.
"""
from alembic import op


# revision identifiers, used by Alembic.
revision = '044'
down_revision = '043'
branch_labels = None
depends_on = None

_SQ_FT = "10.7639"


def _living_sqft_sql(signature: str, garage_off: str, has_garage: str) -> str:
    return f"""
        CREATE FUNCTION floorplan_living_sqft({signature})
        RETURNS integer LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
            SELECT CASE
                WHEN area_sqft IS NULL OR rooms IS NULL OR jsonb_typeof(rooms) <> 'array' THEN NULL
                WHEN excludes_garage IS NULL AND ({has_garage}) THEN NULL
                ELSE (SELECT CASE WHEN left_over >= 100 THEN left_over END FROM (
                        SELECT area_sqft - round(({garage_off}) + coalesce((
                                   SELECT sum((r->'size_m'->>0)::numeric * (r->'size_m'->>1)::numeric * {_SQ_FT})
                                   FROM jsonb_array_elements(rooms) r
                                   WHERE r->>'kind' = 'porch'
                                     AND jsonb_typeof(r->'size_m') = 'array' AND jsonb_array_length(r->'size_m') = 2),
                               0))::integer AS left_over
                     ) t)
            END
        $$
    """


def _garage_rooms_sqft() -> str:
    return f"""coalesce((
                   SELECT sum((r->'size_m'->>0)::numeric * (r->'size_m'->>1)::numeric * {_SQ_FT})
                   FROM jsonb_array_elements(rooms) r
                   WHERE r->>'kind' = 'garage'
                     AND jsonb_typeof(r->'size_m') = 'array' AND jsonb_array_length(r->'size_m') = 2), 0)"""


_UNSIZED = "(jsonb_typeof(r->'size_m') IS DISTINCT FROM 'array' OR jsonb_array_length(r->'size_m') <> 2)"
_HAS_GARAGE_ROOM = "EXISTS (SELECT 1 FROM jsonb_array_elements(rooms) r WHERE r->>'kind' = 'garage')"


def _drop_living() -> None:
    op.execute("""ALTER TABLE listing_floorplans
                  DROP COLUMN living_area_exact,
                  DROP COLUMN living_area_sqft""")


def _add_living(args: str) -> None:
    op.execute(f"""ALTER TABLE listing_floorplans
                  ADD COLUMN living_area_sqft integer
                      GENERATED ALWAYS AS (floorplan_living_sqft({args})) STORED,
                  ADD COLUMN living_area_exact boolean
                      GENERATED ALWAYS AS (floorplan_living_exact({args})) STORED""")
    op.execute("""COMMENT ON COLUMN listing_floorplans.living_area_sqft IS
                  'area_sqft less the garage and porch the plan names (FR-7.19, FR-7.21); NULL when not known'""")
    op.execute("""COMMENT ON COLUMN listing_floorplans.living_area_exact IS
                  'false when a garage or porch to take off had no dimensions, so living_area_sqft is too high'""")


def upgrade() -> None:
    op.execute("""ALTER TABLE listing_floorplans
                  ADD COLUMN area_garage_sqft integer
                      CONSTRAINT listing_floorplans_garage_sqft_check
                      CHECK (area_garage_sqft IS NULL OR (area_sqft IS NOT NULL AND area_garage_sqft BETWEEN 1 AND 99999))""")
    op.execute("""COMMENT ON COLUMN listing_floorplans.area_garage_sqft IS
                  'The garage''s own area as the plan prints it (FR-7.19); NULL when it prints none'""")
    _drop_living()
    op.execute("DROP FUNCTION floorplan_living_exact(integer, boolean, jsonb)")
    op.execute("DROP FUNCTION floorplan_living_sqft(integer, boolean, jsonb)")

    has_garage = f"garage_sqft IS NOT NULL OR {_HAS_GARAGE_ROOM}"
    garage_off = (f"CASE WHEN coalesce(excludes_garage, false) THEN 0 "
                  f"ELSE coalesce(garage_sqft, {_garage_rooms_sqft()}) END")
    op.execute(_living_sqft_sql("area_sqft integer, excludes_garage boolean, garage_sqft integer, rooms jsonb",
                                garage_off, has_garage))
    op.execute(f"""
        CREATE FUNCTION floorplan_living_exact(area_sqft integer, excludes_garage boolean, garage_sqft integer,
                                               rooms jsonb)
        RETURNS boolean LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
            SELECT CASE
                WHEN floorplan_living_sqft(area_sqft, excludes_garage, garage_sqft, rooms) IS NULL THEN NULL
                ELSE NOT EXISTS (
                    SELECT 1 FROM jsonb_array_elements(rooms) r
                    WHERE {_UNSIZED}
                      AND (r->>'kind' = 'porch'
                           OR (r->>'kind' = 'garage' AND NOT coalesce(excludes_garage, false)
                               AND garage_sqft IS NULL)))
            END
        $$
    """)
    _add_living("area_sqft, area_excludes_garage, area_garage_sqft, rooms")
    op.execute("""UPDATE listing_floorplans SET area_excludes_garage = NULL
                  WHERE area_source = 'TOTAL' AND rooms @> '[{"kind": "garage"}]'""")


def downgrade() -> None:
    _drop_living()
    op.execute("DROP FUNCTION floorplan_living_exact(integer, boolean, integer, jsonb)")
    op.execute("DROP FUNCTION floorplan_living_sqft(integer, boolean, integer, jsonb)")
    op.execute("ALTER TABLE listing_floorplans DROP COLUMN area_garage_sqft")
    # Revision 043's functions, as it made them.
    garage_off = f"CASE WHEN coalesce(excludes_garage, false) THEN 0 ELSE {_garage_rooms_sqft()} END"
    op.execute(_living_sqft_sql("area_sqft integer, excludes_garage boolean, rooms jsonb", garage_off,
                                _HAS_GARAGE_ROOM))
    op.execute(f"""
        CREATE FUNCTION floorplan_living_exact(area_sqft integer, excludes_garage boolean, rooms jsonb)
        RETURNS boolean LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
            SELECT CASE
                WHEN floorplan_living_sqft(area_sqft, excludes_garage, rooms) IS NULL THEN NULL
                ELSE NOT EXISTS (
                    SELECT 1 FROM jsonb_array_elements(rooms) r
                    WHERE {_UNSIZED}
                      AND (r->>'kind' = 'porch' OR (r->>'kind' = 'garage' AND NOT coalesce(excludes_garage, false))))
            END
        $$
    """)
    _add_living("area_sqft, area_excludes_garage, rooms")
