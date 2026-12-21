"""What houses on each backtested house's street sold for

Revision ID: 063
Revises: 062
Create Date: 2026-12-21

FR-12.16: estimate_price gives what houses on a house's own street sold
for in the last 5 years (street_sales, street_median, street_high: any
house but a flat, of any size, within 1 km, at today's prices). Valued
from sales 1 km round of its own size, a house on a street that sells
below the streets around it, or one whose area takes in an attic room,
can be valued above anything its street has fetched.

valuation_backtest.street_sales, street_median and street_high: what the
backtest found for each house, so it can report how the houses valued
above their street's highest sale sold, and street_factor what
p_street_cap (backtest --street-cap) multiplied the estimate by.

Downgrade drops them.
"""
from alembic import op


# revision identifiers, used by Alembic.
revision = '063'
down_revision = '062'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""ALTER TABLE valuation_backtest
                  ADD COLUMN street_sales  integer,
                  ADD COLUMN street_median numeric,
                  ADD COLUMN street_high   numeric,
                  ADD COLUMN street_factor numeric""")


def downgrade() -> None:
    op.execute("""ALTER TABLE valuation_backtest
                  DROP COLUMN street_sales, DROP COLUMN street_median, DROP COLUMN street_high,
                  DROP COLUMN street_factor""")
