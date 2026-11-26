"""listing_image_embeddings: one DINOv2 vector per photo, for tier 2

Revision ID: 038
Revises: 037
Create Date: 2026-11-26

FR-7.8, FR-7.9: the embedding task stores one 384-dimension unit vector
per stored photo and model ('dinov2_vits14'), compared by cosine
similarity (pgvector's <=>). Tier 2 compares the photos of candidate
pairs only, never searches all of them, so the table has no vector index.

The vector extension is created by the postgres superuser on the server
(#167, README); here IF NOT EXISTS leaves it as it is, and creates it in
a test database, whose user is a superuser.
"""
from alembic import op


# revision identifiers, used by Alembic.
revision = '038'
down_revision = '037'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.execute("""CREATE TABLE listing_image_embeddings (
                      listing_id  text        NOT NULL,
                      image_key   text        NOT NULL,
                      model       text        NOT NULL,
                      embedding   vector(384) NOT NULL,
                      created_at  timestamptz NOT NULL DEFAULT now(),
                      PRIMARY KEY (listing_id, image_key, model)
                  )""")
    op.execute("""COMMENT ON TABLE listing_image_embeddings IS
                  'One unit-length image embedding per stored photo and model, for tier 2 photo matching '
                  '(FR-7.8, FR-7.9).'""")


def downgrade() -> None:
    op.execute("DROP TABLE listing_image_embeddings")
