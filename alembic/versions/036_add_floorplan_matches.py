"""listing_matches: basis FLOORPLAN and floorplan_score

Revision ID: 036
Revises: 035
Create Date: 2026-11-25

FR-7.17, FR-7.18: two candidates whose floorplans' wall lines overlay at
or above the setting floorplan.min_overlay are a floorplan match
(db/floorplan_matching.py). A floorplan match alone is stored as POSSIBLE
with the new basis FLOORPLAN, for review; floorplan_score keeps the best
overlay of the pair's plans, 1.00 for the same drawing, also on a pair
stored on another basis. Existing rows keep NULL.

Downgrade drops the floorplan matches still waiting for review. A pair
rejected or marked as neighbours by hand keeps its row, with basis
MANUAL, so the two houses stay apart.
"""
from alembic import op


# revision identifiers, used by Alembic.
revision = '036'
down_revision = '035'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE listing_matches DROP CONSTRAINT listing_matches_match_basis_check")
    op.execute("""ALTER TABLE listing_matches ADD CONSTRAINT listing_matches_match_basis_check
                  CHECK (match_basis IN ('LOCATION', 'PHOTO_HASH', 'PHOTO_EMBEDDING', 'FLOORPLAN',
                                         'ADDRESS', 'MANUAL'))""")
    op.execute("ALTER TABLE listing_matches ADD COLUMN floorplan_score real")
    op.execute("""COMMENT ON COLUMN listing_matches.floorplan_score IS
                  'Best overlay of the wall lines of the two listings'' floorplans, 1.00 for the same '
                  'drawing (FR-7.16, FR-7.18); NULL when they were not compared.'""")


def downgrade() -> None:
    op.execute("DELETE FROM listing_matches WHERE match_basis = 'FLOORPLAN' AND status = 'active'")
    op.execute("UPDATE listing_matches SET match_basis = 'MANUAL', updated_at = now() WHERE match_basis = 'FLOORPLAN'")
    op.execute("ALTER TABLE listing_matches DROP COLUMN floorplan_score")
    op.execute("ALTER TABLE listing_matches DROP CONSTRAINT listing_matches_match_basis_check")
    op.execute("""ALTER TABLE listing_matches ADD CONSTRAINT listing_matches_match_basis_check
                  CHECK (match_basis IN ('LOCATION', 'PHOTO_HASH', 'PHOTO_EMBEDDING', 'ADDRESS', 'MANUAL'))""")
