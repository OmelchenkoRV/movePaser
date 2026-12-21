"""A house's own Energy Performance Certificate, to value it at its area

Revision ID: 064
Revises: 063
Create Date: 2026-12-21

FR-12.17: the sales a house is valued from are sized by their
certificates, and a house was valued at its plan's area, else the
agent's: the backtest of December 2026 found estimates 6.3% from the
prices at each house's own certificate area, against 10.1% as it was,
and one house's plan gave 98.7 m² where its certificate gives 90 m².

dwellings.epc_certificate_id is the house's own certificate:
manage_sold_prices.py areas matches a house with a house number (or a
UPRN) and a full postcode to its address's latest certificate, and
`certificate LISTING_ID NUMBER` sets one by hand (epc_by_hand), which a
match leaves alone; `none` sets that it has none. estimate_price values
the house at its area (area_from 'own certificate'). A merge keeps the
one set by hand, else the older house's.

Downgrade drops the columns.
"""
from alembic import op


# revision identifiers, used by Alembic.
revision = '064'
down_revision = '063'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""ALTER TABLE dwellings
                  ADD COLUMN epc_certificate_id text REFERENCES epc_certificates (certificate_id) ON DELETE SET NULL,
                  ADD COLUMN epc_by_hand        boolean NOT NULL DEFAULT false""")


def downgrade() -> None:
    op.execute("ALTER TABLE dwellings DROP COLUMN epc_certificate_id, DROP COLUMN epc_by_hand")
