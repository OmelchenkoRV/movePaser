"""An index on the certificates' postcode sector

Revision ID: 060
Revises: 059
Create Date: 2026-12-17

FR-12.10: where its own postcode holds too few certificates like a house
without an area, db/estimate_price.sql's certificate_area sizes it by
those on its street in the other postcodes of its sector (GU24 0 for
GU24 0EH), which it finds by left(postcode, -2).

Downgrade drops the index.
"""
from alembic import op


# revision identifiers, used by Alembic.
revision = '060'
down_revision = '059'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE INDEX idx_epc_certificates_sector ON epc_certificates (left(postcode, -2))")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_epc_certificates_sector")
