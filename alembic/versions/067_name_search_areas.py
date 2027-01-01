"""Several searches for an area, quiet ones, and searches for Reading's 2-bed houses

Revision ID: 067
Revises: 066
Create Date: 2027-01-01

FR-10.8: search_areas held one search for each area, 3 bedrooms or more.
A search now has a name, unique whatever its case, and an area may have
several; max_bedrooms is its upper limit, NULL for none. The searches
there are keep their area as their name, so the API finds them as before.

search_listings says which searches found a listing. With notify off a
search is quiet: a listing only quiet searches found is stored like any
other and left out of the daily email, unless its house is watched. A
search with listings cannot be deleted, as they would come back into the
email; pause it instead.

Reading gets two more searches, both quiet, for houses of 2 bedrooms in
the region and under the price cap of its own: Reading-2-bed-semis and
Reading-2-bed-terraces. Without a search of its own it gets neither.

Downgrade deletes the searches not named after their area, as the table
then has room for one of each.
"""
from alembic import op


# revision identifiers, used by Alembic.
revision = '067'
down_revision = '066'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""ALTER TABLE search_areas
                  ADD COLUMN name text,
                  ADD COLUMN max_bedrooms smallint,
                  ADD COLUMN notify boolean NOT NULL DEFAULT true,
                  ADD CONSTRAINT search_areas_name_check CHECK (name ~ '^[A-Za-z][A-Za-z0-9-]*$'),
                  ADD CONSTRAINT search_areas_max_bedrooms_check
                      CHECK (max_bedrooms BETWEEN min_bedrooms AND 10)""")
    op.execute("UPDATE search_areas SET name = area")
    op.execute("ALTER TABLE search_areas ALTER COLUMN name SET NOT NULL")
    op.execute("DROP INDEX search_areas_area_key")
    op.execute("CREATE UNIQUE INDEX search_areas_name_key ON search_areas (lower(name))")
    op.execute("""INSERT INTO search_areas
                      (name, area, region_id, max_price, min_bedrooms, max_bedrooms, property_types, notify)
                  SELECT new.name, r.area, r.region_id, r.max_price, 2, 2, ARRAY[new.type], false
                  FROM search_areas r
                  CROSS JOIN (VALUES (1, 'Reading-2-bed-semis', 'semi-detached'),
                                     (2, 'Reading-2-bed-terraces', 'terraced')) AS new(n, name, type)
                  WHERE lower(r.name) = 'reading'
                  ORDER BY new.n""")

    op.execute("""CREATE TABLE search_listings (
                      search_id  integer NOT NULL REFERENCES search_areas (id),
                      listing_id text NOT NULL,
                      found_at   timestamptz NOT NULL DEFAULT now(),
                      PRIMARY KEY (listing_id, search_id)
                  )""")
    op.execute("COMMENT ON TABLE search_listings IS 'FR-10.8: which searches of the daily scrape found a "
               "listing, and when each first did. Empty before Alembic 067.'")


def downgrade() -> None:
    op.execute("DROP TABLE search_listings")
    op.execute("DELETE FROM search_areas WHERE lower(name) <> lower(area)")
    op.execute("DROP INDEX search_areas_name_key")
    op.execute("ALTER TABLE search_areas DROP COLUMN name, DROP COLUMN max_bedrooms, DROP COLUMN notify")
    op.execute("CREATE UNIQUE INDEX search_areas_area_key ON search_areas (lower(area))")
