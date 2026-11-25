"""listing_floorplans.area_sqft and area_source: the floor area of each plan

Revision ID: 037
Revises: 036
Create Date: 2026-11-25

FR-7.19: the floorplan task reads the floor area printed on each plan with
OCR (utils/floorplan_area.py) and stores it in square feet, with TOTAL as
its source; a plan that prints no total gets the sum of its rooms, a lower
figure, with ROOMS. Both stay NULL until the plan is read, and when it
gives no figure. Plans stored before this revision get theirs from
`manage_photos.py floorplan-areas`. A listing's largest TOTAL is preferred
to the agent's size when the location rule compares sizes (FR-4.14).
"""
from alembic import op


# revision identifiers, used by Alembic.
revision = '037'
down_revision = '036'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""ALTER TABLE listing_floorplans
                  ADD COLUMN area_sqft integer CONSTRAINT listing_floorplans_area_sqft_check
                      CHECK (area_sqft BETWEEN 100 AND 99999),
                  ADD COLUMN area_source text CONSTRAINT listing_floorplans_area_source_check
                      CHECK (area_source IN ('TOTAL', 'ROOMS')),
                  ADD CONSTRAINT listing_floorplans_area_together
                      CHECK ((area_sqft IS NULL) = (area_source IS NULL))""")


def downgrade() -> None:
    op.execute("""ALTER TABLE listing_floorplans
                  DROP CONSTRAINT listing_floorplans_area_together,
                  DROP COLUMN area_source,
                  DROP COLUMN area_sqft""")
