"""listing_matches.embedding_score: tier 2 matches stored for review

Revision ID: 042
Revises: 041
Create Date: 2026-11-28

FR-7.10, FR-7.11: photo matching stores a pair the location rule proposes
whose photos tier 1 does not match, but whose photos tier 2 pairs,
as POSSIBLE by PHOTO_EMBEDDING for review: the second pair of the photos
tier 1 did not pair reaches the setting embedding.min_similarity
(db/photo_matching.py). It merges nothing on its own; the final check
before a merge uses it with the floorplans (FR-7.20, db/merge_check.py).

embedding_score is that second pair's cosine similarity, 1.00 for the
same photo, on any pair tier 2 compared and stored; NULL otherwise.
"""
from alembic import op


# revision identifiers, used by Alembic.
revision = '042'
down_revision = '041'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""ALTER TABLE listing_matches
                  ADD COLUMN embedding_score real CONSTRAINT listing_matches_embedding_score_check
                      CHECK (embedding_score BETWEEN -1 AND 1)""")
    op.execute("""COMMENT ON COLUMN listing_matches.embedding_score IS
                  'Tier 2: cosine similarity of the second pair of the photos tier 1 did not pair (FR-7.10)'""")


def downgrade() -> None:
    op.execute("ALTER TABLE listing_matches DROP COLUMN embedding_score")
