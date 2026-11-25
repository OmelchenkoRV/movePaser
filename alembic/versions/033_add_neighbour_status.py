"""listing_matches.status gains 'neighbour'

Revision ID: 033
Revises: 032
Create Date: 2026-11-25

FR-4.13: a pair can be marked by hand as neighbours, two different houses
next to each other. Like a rejected pair, it is never matched again; no
match through other listings merges the two houses, and each house shows
the other's listings as a comparable (db/repositories/neighbours.py).

Downgrade turns every neighbour mark into a rejection, which keeps the
two houses apart, and restores the old check.
"""
from alembic import op


# revision identifiers, used by Alembic.
revision = '033'
down_revision = '032'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE listing_matches DROP CONSTRAINT listing_matches_status_check")
    op.execute("""ALTER TABLE listing_matches ADD CONSTRAINT listing_matches_status_check
                  CHECK (status IN ('active', 'rejected', 'neighbour'))""")


def downgrade() -> None:
    op.execute("UPDATE listing_matches SET status = 'rejected', updated_at = now() WHERE status = 'neighbour'")
    op.execute("ALTER TABLE listing_matches DROP CONSTRAINT listing_matches_status_check")
    op.execute("""ALTER TABLE listing_matches ADD CONSTRAINT listing_matches_status_check
                  CHECK (status IN ('active', 'rejected'))""")
