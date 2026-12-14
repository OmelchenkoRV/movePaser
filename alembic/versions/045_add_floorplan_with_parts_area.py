"""listing_floorplans.area_with_parts_sqft: the total with the parts a plan prints apart

Revision ID: 045
Revises: 044
Create Date: 2026-12-14

FR-7.19: RICS IPMS 2 plans print the house's area, then the parts they
leave out of it, then a total with them: "Approximate Area = 814 sq ft /
75.6 sqm / Outbuilding = 357 sq ft / 33.1 sqm / Total = 1171 sq ft /
108.7 sqm", or "Approximate Area = 1071 sq ft / Limited Use Area(s) = 246
sq ft / Outbuilding = 117 sq ft / Total = 1434 sq ft". The house's area is
the plan's floor area. Agents often quote the total, so a listing whose
plans gave only the area could fail the 5% size check (FR-4.14) against
another listing of the house that has the agent's figure: 814 against
1,163.

area_with_parts_sqft: that total as printed, read with the floor area
(utils/floorplan_area.py); NULL when the plan prints none, and with no
floor area. The size with the parts (measured_gross_sql) takes it before
the total plus a garage printed apart (revision 044). Plans read before
have none until `manage_photos.py floorplan-areas --all` reads them again.
"""
from alembic import op


# revision identifiers, used by Alembic.
revision = '045'
down_revision = '044'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""ALTER TABLE listing_floorplans
                  ADD COLUMN area_with_parts_sqft integer
                      CONSTRAINT listing_floorplans_with_parts_sqft_check
                      CHECK (area_with_parts_sqft IS NULL
                             OR (area_sqft IS NOT NULL AND area_with_parts_sqft > area_sqft
                                 AND area_with_parts_sqft <= 99999))""")
    op.execute("""COMMENT ON COLUMN listing_floorplans.area_with_parts_sqft IS
                  'The total the plan prints with the parts it leaves out of its area: outbuildings, '
                  'space of limited headroom, a garage (FR-7.19); NULL when it prints none'""")


def downgrade() -> None:
    op.execute("ALTER TABLE listing_floorplans DROP COLUMN area_with_parts_sqft")
