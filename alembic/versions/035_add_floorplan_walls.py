"""listing_floorplans.walls: each plan's wall-line map

Revision ID: 035
Revises: 034
Create Date: 2026-11-25

FR-7.16: plans are compared by their drawing, not their colours or their
file. The floorplan task now stores, with each plan, the map of its wall
lines that utils/floorplan_walls.py makes: 128 x 128 pixels, one bit a
pixel, 2,048 bytes. NULL until it is made, and for a file that cannot be
read as an image. Plans stored before this revision get theirs from
`manage_photos.py floorplan-walls`.
"""
from alembic import op


# revision identifiers, used by Alembic.
revision = '035'
down_revision = '034'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""ALTER TABLE listing_floorplans ADD COLUMN walls bytea
                  CONSTRAINT listing_floorplans_walls_size CHECK (walls IS NULL OR octet_length(walls) = 2048)""")


def downgrade() -> None:
    op.execute("ALTER TABLE listing_floorplans DROP COLUMN walls")
