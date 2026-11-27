"""listing_matches.floorplan_rooms and floorplan_rooms_verdict: plans compared by their rooms

Revision ID: 041
Revises: 040
Create Date: 2026-11-27

FR-7.22: floorplan matching compares two listings' plans by their rooms
as well as by their wall lines (utils/room_comparison.py). A floorplan
match records how many rooms agree, of one kind and floor with the same
dimensions, and the verdict:

    same        enough rooms agree, laid out the same way
    mirrored    enough rooms agree, laid out as a mirror image: two
                neighbouring houses built as mirror images, such as a pair
                of semi-detached houses; stored for review as likely
                neighbours, and never merged
    different   more rooms clash than agree
    unknown     too few rooms read to tell

Both NULL until the pair is compared by rooms; `manage_photos.py
floorplan-match --apply` compares the pairs stored before.
"""
from alembic import op


# revision identifiers, used by Alembic.
revision = '041'
down_revision = '040'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""ALTER TABLE listing_matches
                  ADD COLUMN floorplan_rooms integer CONSTRAINT listing_matches_floorplan_rooms_check
                      CHECK (floorplan_rooms >= 0),
                  ADD COLUMN floorplan_rooms_verdict text CONSTRAINT listing_matches_floorplan_rooms_verdict_check
                      CHECK (floorplan_rooms_verdict IN ('same', 'mirrored', 'different', 'unknown'))""")
    op.execute("""COMMENT ON COLUMN listing_matches.floorplan_rooms IS
                  'Rooms of the two listings'' plans that agree: one kind and floor, the same dimensions (FR-7.22)'""")
    op.execute("""COMMENT ON COLUMN listing_matches.floorplan_rooms_verdict IS
                  'The plans compared by their rooms: same, mirrored (likely neighbours), different or unknown'""")


def downgrade() -> None:
    op.execute("ALTER TABLE listing_matches DROP COLUMN floorplan_rooms_verdict, DROP COLUMN floorplan_rooms")
