"""When a certificate's house was built

Revision ID: 066
Revises: 065
Create Date: 2026-12-29

FR-12.20: the sales a house is valued from are of its type and size near
it, of any age, so a house of 2010 among Victorian terraces was valued at
their price per m2, about £50,000 under what the houses of its own
development fetch. A full Energy Performance Certificate says when the
house was built, by a year or an age band.

epc_certificates.built_year is that year, or the middle of the band (1890
for "before 1900"); age_read_at is when a certificate read in full was
last asked for it, whether or not it said, so the ones read before this
revision can be read again (manage_sold_prices.py ages).

valuation_backtest.built_year and built_from: the year the backtest took
each house to be built (house_built), and what said so.

Downgrade drops them.
"""
from alembic import op


# revision identifiers, used by Alembic.
revision = '066'
down_revision = '065'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""ALTER TABLE epc_certificates
                  ADD COLUMN built_year  smallint,
                  ADD COLUMN age_read_at timestamptz""")
    op.execute("""ALTER TABLE valuation_backtest
                  ADD COLUMN built_year smallint,
                  ADD COLUMN built_from text""")


def downgrade() -> None:
    op.execute("ALTER TABLE valuation_backtest DROP COLUMN built_year, DROP COLUMN built_from")
    op.execute("ALTER TABLE epc_certificates DROP COLUMN built_year, DROP COLUMN age_read_at")
