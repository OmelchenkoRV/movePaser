"""Construction in the condition dictionary, and the date its prices are from

Revision ID: 057
Revises: 056
Create Date: 2026-12-17

FR-12.15: a house of non-standard construction sells well below a house
of brick and block its size: many lenders refuse precast reinforced
concrete (PRC) unless it is repaired, and buyers discount even the
mortgageable kinds (Wimpey no-fines, steel frame). One of the backtest's
worst cases said so in its description ("NB - Concrete Construction").

house_condition_levels gains the aspect construction, whose share is
taken off the value (non_standard 15% by default: the backtest reports
what such houses sold for, to set it by), and priced_on, the day its
cost_per_m2 or amount was priced: estimate_price raises a condition's
works by the setting valuation.works_inflation (5% a year by default)
from that day to the day valued, as building costs rise.

valuation_backtest.construction and construction_discount: what the
backtest found for each house.

Downgrade drops them and the construction rows.
"""
from alembic import op


# revision identifiers, used by Alembic.
revision = '057'
down_revision = '056'
branch_labels = None
depends_on = None

PHRASES = [
    "concrete construction", "concrete built", "non-standard construction", "non standard construction",
    "prc construction", "prc house", "precast concrete", "pre-cast concrete", "pre cast concrete",
    "precast reinforced concrete", "reinforced concrete", "no-fines", "no fines", "wimpey no fines", "reema",
    "airey house", "cornish unit", "cornish house", "steel frame construction", "steel framed",
    "steel-framed", "unmortgageable",
]


def upgrade() -> None:
    op.execute("ALTER TABLE house_condition_levels DROP CONSTRAINT house_condition_levels_aspect_check")
    op.execute("""ALTER TABLE house_condition_levels
                  ADD CONSTRAINT house_condition_levels_aspect_check
                      CHECK (aspect IN ('condition', 'layout', 'construction')),
                  ADD COLUMN share numeric CHECK (share > 0 AND share < 1),
                  ADD COLUMN priced_on date NOT NULL DEFAULT DATE '2026-12-16',
                  ADD CONSTRAINT house_condition_levels_share_check1 CHECK ((aspect = 'construction') = (share IS NOT NULL))""")
    op.execute("""INSERT INTO house_condition_levels (level, aspect, rank, share, description, priced_on)
                  VALUES ('non_standard', 'construction', 1, 0.15,
                          'Non-standard construction: concrete (PRC, no-fines), steel frame; lenders and buyers discount it',
                          DATE '2026-12-17')""")
    op.execute("INSERT INTO house_condition_phrases VALUES " + ", ".join(
        "('" + phrase.replace("'", "''") + "', 'non_standard')" for phrase in PHRASES)
        + " ON CONFLICT (phrase) DO UPDATE SET level = EXCLUDED.level")
    op.execute("""ALTER TABLE valuation_backtest
                  ADD COLUMN construction text,
                  ADD COLUMN construction_discount numeric""")


def downgrade() -> None:
    op.execute("ALTER TABLE valuation_backtest DROP COLUMN construction, DROP COLUMN construction_discount")
    op.execute("DELETE FROM house_condition_levels WHERE aspect = 'construction'")
    op.execute("""ALTER TABLE house_condition_levels
                  DROP CONSTRAINT house_condition_levels_share_check1,
                  DROP COLUMN share,
                  DROP COLUMN priced_on,
                  DROP CONSTRAINT house_condition_levels_aspect_check""")
    op.execute("""ALTER TABLE house_condition_levels
                  ADD CONSTRAINT house_condition_levels_aspect_check CHECK (aspect IN ('condition', 'layout'))""")
