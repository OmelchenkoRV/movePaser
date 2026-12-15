"""Add sold_prices and house_price_index

Revision ID: 048
Revises: 047
Create Date: 2026-12-15

FR-12: a house is valued from what similar houses near it sold for.

    sold_prices        HM Land Registry's Price Paid Data for the postcode
                       districts the searches and watched houses are in,
                       keyed by the transaction ID it publishes: price,
                       date, postcode, address, property type, new build,
                       tenure and category (A, a sale at full market value;
                       B, repossessions, buy-to-lets, transfers to companies
                       and other sales). Each sale gets its postcode's
                       coordinates (FR-12.3) and, later, the floor area of
                       its address's latest Energy Performance Certificate
                       (FR-12.2). manage_sold_prices.py loads it.
    house_price_index  the UK House Price Index by local authority, month
                       and property type, which brings a sale's price to
                       today (FR-12.6).

A sale is not keyed to a dwelling: it is compared with a house by
distance, type and area, not by address. Nothing existed before, so
nothing is copied; downgrade drops both tables and their rows.
"""
from alembic import op


# revision identifiers, used by Alembic.
revision = '048'
down_revision = '047'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE sold_prices (
            transaction_id uuid        PRIMARY KEY,
            price          integer     NOT NULL CHECK (price > 0),
            sold_on        date        NOT NULL,
            postcode       text        NOT NULL,
            paon           text,
            saon           text,
            street         text,
            property_type  char(1)     NOT NULL CHECK (property_type IN ('D', 'S', 'T', 'F', 'O')),
            new_build      boolean     NOT NULL,
            tenure         char(1)     CHECK (tenure IN ('F', 'L')),
            category       char(1)     NOT NULL CHECK (category IN ('A', 'B')),
            floor_m2       numeric,                     -- the latest EPC's total floor area (FR-12.2)
            epc_lodged_on  date,
            latitude       double precision,            -- the postcode's (FR-12.3)
            longitude      double precision,
            loaded_at      timestamptz NOT NULL DEFAULT now(),
            updated_at     timestamptz NOT NULL DEFAULT now()
        )""")
    op.execute("CREATE INDEX idx_sold_prices_postcode ON sold_prices (postcode)")
    op.execute("CREATE INDEX idx_sold_prices_sold_on ON sold_prices (sold_on)")
    op.execute("""
        CREATE TABLE house_price_index (
            area_code     text    NOT NULL,             -- ONS code of the local authority
            month         date    NOT NULL,
            property_type char(1) NOT NULL CHECK (property_type IN ('D', 'S', 'T', 'F', 'A')),  -- A: all types
            hpi           numeric NOT NULL,
            PRIMARY KEY (area_code, month, property_type)
        )""")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS house_price_index")
    op.execute("DROP TABLE IF EXISTS sold_prices")
