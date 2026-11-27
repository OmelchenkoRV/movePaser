"""listing_floorplans.rooms: the rooms read from each plan

Revision ID: 040
Revises: 039
Create Date: 2026-11-27

FR-7.21: the floorplan task reads each plan's rooms with OCR
(utils/floorplan_rooms.py): each room's name, its kind, its number, its
two dimensions in metres when the plan prints them, where its name lies
on the drawing (0 to 1 across the drawing's box) and its floor. They are
stored as a JSON array of objects, one per room:

    {"name": "Bedroom 2", "kind": "bedroom", "number": 2,
     "size_m": [3.81, 3.0], "x": 0.72, "y": 0.18, "floor": "first"}

NULL until the plan is read; an empty array when it gives no room. Plans
stored before this revision get theirs from `manage_photos.py
floorplan-rooms`. Comparing plans by their rooms comes next (FR-7.22).
"""
from alembic import op


# revision identifiers, used by Alembic.
revision = '040'
down_revision = '039'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""ALTER TABLE listing_floorplans
                  ADD COLUMN rooms jsonb CONSTRAINT listing_floorplans_rooms_array
                      CHECK (rooms IS NULL OR jsonb_typeof(rooms) = 'array')""")
    op.execute("""COMMENT ON COLUMN listing_floorplans.rooms IS
                  'The rooms read from the plan (FR-7.21): name, kind, number, size_m, x, y, floor; '
                  'NULL until read, [] when it gives none'""")


def downgrade() -> None:
    op.execute("ALTER TABLE listing_floorplans DROP COLUMN rooms")
