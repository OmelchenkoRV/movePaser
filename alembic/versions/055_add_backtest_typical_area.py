"""The valuation backtest keeps each house's usual area

Revision ID: 055
Revises: 054
Create Date: 2026-12-16

valuation_backtest.typical_m2: the median area of houses like the sold
one for sale near it (db/estimate_price.sql's typical_area), stored by
the variants that ask for it (manage_sold_prices.py backtest
--typical-area), so the backtest shows whether a listed area far above
the usual one is what puts an estimate out.

Downgrade drops the column.
"""
from alembic import op


# revision identifiers, used by Alembic.
revision = '055'
down_revision = '054'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE valuation_backtest ADD COLUMN typical_m2 numeric")


def downgrade() -> None:
    op.execute("ALTER TABLE valuation_backtest DROP COLUMN typical_m2")
