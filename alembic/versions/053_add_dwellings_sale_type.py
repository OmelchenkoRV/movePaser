"""A house's type, set by hand, for its sold comparables

Revision ID: 053
Revises: 052
Create Date: 2026-12-15

A listing typed "House", "Bungalow" or not at all names no Land Registry
type, and about a quarter of those houses say none in their other
listings or descriptions either (FR-12.4). dwellings.sale_type holds the
type someone settled from the photos: D detached, S semi-detached, T
terraced (an end of terrace too), F a flat, or O other, the Land
Registry's letter for what is none of these (a park home, a former pub,
a bungalow whose form is not known): such a house is not valued from
house sales. listing_sale_type in db/estimate_price.sql takes it before
the listing's own type; a type passed to the call (p_type) still wins. A merge keeps the older house's,
else takes the newer's. NULL for every house until set
(manage_sold_prices.py type); downgrade drops the column.
"""
from alembic import op


# revision identifiers, used by Alembic.
revision = '053'
down_revision = '052'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""ALTER TABLE dwellings
                  ADD COLUMN sale_type text CHECK (sale_type IN ('D', 'S', 'T', 'F', 'O'))""")


def downgrade() -> None:
    op.execute("ALTER TABLE dwellings DROP COLUMN IF EXISTS sale_type")
