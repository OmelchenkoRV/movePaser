"""Mark sales placed by a retired postcode

Revision ID: 049
Revises: 048
Create Date: 2026-12-15

The Land Registry keeps the postcode a sale was registered under, and
Royal Mail retires postcodes, when a site is redeveloped or an area's
postcodes are re-coded. postcodes.io's lookup drops a retired postcode;
its retired-postcode lookup still gives its last coordinates (FR-12.3).
A sale placed by those is marked postcode_retired: its place is right,
its postcode no longer delivers. False for every sale until a lookup
finds otherwise; downgrade drops the column.
"""
from alembic import op


# revision identifiers, used by Alembic.
revision = '049'
down_revision = '048'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE sold_prices ADD COLUMN postcode_retired boolean NOT NULL DEFAULT false")


def downgrade() -> None:
    op.execute("ALTER TABLE sold_prices DROP COLUMN IF EXISTS postcode_retired")
