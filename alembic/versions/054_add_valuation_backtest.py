"""The valuation backtest: each sold house's estimate against its price

Revision ID: 054
Revises: 053
Create Date: 2026-12-16

manage_sold_prices.py backtest links houses whose listing went sale
agreed to their own Land Registry sale (same street and type, near the
listing, completed 2 weeks to 9 months later at 85% to 105% of the
asking price, and the only sale that fits), values each as at the day
its sale was agreed, from sales before that day only, and stores the
estimate beside the price it sold for. Each run of a variant (the model
as it is, or with a size factor) replaces that variant's rows, so the
variants are compared on the same houses. epc_m2 is the sold house's
own certificate area, beside the floorplan area the model used: the pair
that calibrates one measure to the other.

Downgrade drops the table.
"""
from alembic import op


# revision identifiers, used by Alembic.
revision = '054'
down_revision = '053'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE valuation_backtest (
            variant        text        NOT NULL,     -- 'current', or 'area 0.95'
            dwelling_id    bigint      NOT NULL REFERENCES dwellings(id) ON DELETE CASCADE,
            listing_id     text        NOT NULL,     -- the listing valued (the house's in properties_summary)
            transaction_id uuid        NOT NULL,     -- its Land Registry sale
            agreed_on      date        NOT NULL,     -- the first day a listing of it showed sale agreed
            asking_price   bigint      NOT NULL,     -- its asking price then
            sold_price     integer     NOT NULL,
            sold_on        date        NOT NULL,
            basis          text,                     -- sold or asking: what the estimate was made from
            estimate       numeric,
            estimate_low   numeric,
            estimate_high  numeric,
            sold_comps     integer,
            area_m2        numeric,                  -- the area valued
            area_from      text,                     -- plan or agent
            area_factor    numeric     NOT NULL DEFAULT 1,  -- the variant's p_area_factor
            epc_m2         numeric,                  -- the sold house's own certificate area
            run_at         timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (variant, dwelling_id)
        )
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS valuation_backtest")
