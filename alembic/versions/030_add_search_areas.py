"""Add search_areas: the searches of the daily scrape, seeded with today's six

Revision ID: 030
Revises: 029
Create Date: 2026-11-20

FR-10.8: the search definitions of scraper/search_urls.py move into a
table, so the API can list them, add one, switch one on or off and change
its price cap without a deploy. The daily scrape reads the enabled rows
when it starts, and builds each search URL with build_url().

    area            displayLocationIdentifier without ".html": Reading
    region_id       Rightmove's region: locationIdentifier=REGION%5E1114
    max_price       the price cap
    min_bedrooms    0 to 10
    property_types  Rightmove's propertyTypes values
    enabled         false pauses the search

The checks are the rules of SearchDefinition, so a row the scraper could
not build a URL from cannot be stored. An area is unique whatever its
case.

The seed is the six searches as they stood on 20 Nov 2026, written here
rather than imported, so the revision gives the same table however the
code changes later.
"""
from alembic import op
from sqlalchemy import text


# revision identifiers, used by Alembic.
revision = '030'
down_revision = '029'
branch_labels = None
depends_on = None

PROPERTY_TYPES = ("detached", "semi-detached", "terraced", "flat", "bungalow", "land", "park-home")
HOUSE_TYPES = ("detached", "semi-detached", "terraced", "bungalow", "park-home")

# (area, region_id, max_price): 3+ bedrooms, house types, enabled.
SEED = [
    ("Stevenage", 1263, 400_000),
    ("Woking", 1474, 400_000),
    ("Reading", 1114, 400_000),
    ("Epsom", 488, 450_000),
    ("Guildford", 580, 400_000),
    ("Chelmsford", 307, 400_000),
]


def _array(values):
    return "ARRAY[" + ", ".join(f"'{v}'" for v in values) + "]::text[]"


CREATE_SQL = f"""
    CREATE TABLE search_areas (
        id             serial PRIMARY KEY,
        area           text NOT NULL CHECK (area ~ '^[A-Za-z][A-Za-z-]*$'),
        region_id      integer NOT NULL CHECK (region_id > 0),
        max_price      integer NOT NULL CHECK (max_price > 0),
        min_bedrooms   smallint NOT NULL DEFAULT 3 CHECK (min_bedrooms BETWEEN 0 AND 10),
        property_types text[] NOT NULL DEFAULT {_array(HOUSE_TYPES)}
                       CHECK (cardinality(property_types) > 0 AND property_types <@ {_array(PROPERTY_TYPES)}),
        enabled        boolean NOT NULL DEFAULT true,
        created_at     timestamptz NOT NULL DEFAULT now(),
        updated_at     timestamptz NOT NULL DEFAULT now()
    )
"""


def upgrade() -> None:
    op.execute(text(CREATE_SQL))
    op.execute(text("CREATE UNIQUE INDEX search_areas_area_key ON search_areas (lower(area))"))
    op.execute(text(
        "COMMENT ON TABLE search_areas IS "
        "'FR-10.8: the searches of the daily scrape. The scraper builds each URL with "
        "scraper.search_urls.build_url(); the API lists, adds, enables and disables them and changes the cap.'"))
    bind = op.get_bind()
    for area, region_id, max_price in SEED:
        bind.execute(text("INSERT INTO search_areas (area, region_id, max_price) VALUES (:a, :r, :p)"),
                     {"a": area, "r": region_id, "p": max_price})
    print(f"[030] Created search_areas with {len(SEED)} searches: {', '.join(a for a, _, _ in SEED)}.")


def downgrade() -> None:
    op.execute(text("DROP TABLE IF EXISTS search_areas"))
    print("[030] Dropped search_areas; the scraper needs revision 030 to find its searches.")
