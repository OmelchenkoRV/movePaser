"""Add photos_compared to listing_matches

Revision ID: 024
Revises: 023
Create Date: 2026-11-19

A photo match stores the number of matching photo pairs (photo_matches).
Four pairs say more about two galleries of five photos than about two of
thirty, so the match now also stores how many photos took part on the
smaller side (FR-7.4): the photos of the smaller gallery that are not
white canvas and not frequent. The share shown in the push and in
manage_dwellings.py show is photo_matches / photos_compared.

Existing photo matches keep NULL: their listings already share a house,
so photo matching does not compare them again. In production the column
was filled once by a script that compared each matched pair's photos.
Rows whose photos were not compared keep NULL.
"""
from alembic import op
from sqlalchemy import text


# revision identifiers, used by Alembic.
revision = '024'
down_revision = '023'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(text("ALTER TABLE listing_matches ADD COLUMN photos_compared integer"))
    op.execute(text(
        "COMMENT ON COLUMN listing_matches.photos_compared IS "
        "'Photos that took part on the smaller side when photos were compared: not white canvas, "
        "not frequent (FR-7.4). The share is photo_matches / photos_compared.'"))
    print("[024] listing_matches has photos_compared; existing photo matches keep NULL.")


def downgrade() -> None:
    op.execute(text("ALTER TABLE listing_matches DROP COLUMN IF EXISTS photos_compared"))
    print("[024] Dropped listing_matches.photos_compared")
