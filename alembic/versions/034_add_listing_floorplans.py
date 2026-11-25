"""listing_floorplans: the floorplans stored for each listing

Revision ID: 034
Revises: 033
Create Date: 2026-11-25

FR-7.15: Rightmove lists a listing's floorplans in its page data apart
from the gallery. The floorplan task stores each one in MinIO under
floorplans/<listing_id>/<file name> and records it here, with the URL it
came from: the scraper and the light checks compare a page's floorplan
URLs with these to fetch only new ones. A floorplan that leaves the page
keeps its row and its object, as photos of an earlier gallery do.

The wall-line map that compares two plans (FR-7.16) and the floor area
read from a plan (FR-7.19) are added to this table by their own
revisions.
"""
from alembic import op


# revision identifiers, used by Alembic.
revision = '034'
down_revision = '033'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE listing_floorplans (
            listing_id  text        NOT NULL,
            image_key   text        NOT NULL,     -- MinIO object key, floorplans/<listing_id>/<file name>
            source_url  text        NOT NULL,     -- where Rightmove serves it
            created_at  timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (listing_id, image_key)
        )
    """)
    op.execute("COMMENT ON TABLE listing_floorplans IS "
               "'FR-7.15: one row per floorplan stored in MinIO, with the URL it came from.'")


def downgrade() -> None:
    op.execute("DROP TABLE listing_floorplans")
