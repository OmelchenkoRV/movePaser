"""Give each sale its local authority

Revision ID: 051
Revises: 050
Create Date: 2026-12-15

The UK House Price Index is published by local authority and property
type (FR-12.6), so a sale's price is brought to today by its own area's
index. area_code is the ONS code of the local authority its postcode lies
in, from postcodes.io's bulk lookup with its coordinates (codes.admin_
district), or for a retired postcode the one most of its postcode
sector's sales lie in. NULL for every sale until manage_sold_prices.py
coordinates looks it up; downgrade drops the column.
"""
from alembic import op


# revision identifiers, used by Alembic.
revision = '051'
down_revision = '050'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE sold_prices ADD COLUMN area_code text")


def downgrade() -> None:
    op.execute("ALTER TABLE sold_prices DROP COLUMN IF EXISTS area_code")
