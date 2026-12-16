"""The condition a house's descriptions name, and what it costs

Revision ID: 056
Revises: 055
Create Date: 2026-12-16

FR-12.15: the sales a house is valued from are of houses in every state,
so a house that needs work sells below its estimate by about the works,
and a "2+1", whose third bedroom is a box room, about £20,000 to £30,000
below an ordinary three-bedroom house. The backtest's worst cases were
such houses: refurbishment throughout, a box room counted as a bedroom.

house_condition_levels: what each level costs. A condition (touch_up,
modernise, refurbish: the higher rank wins) costs cost_per_m2 times the
house's area valued; a layout (two_plus_one) takes amount off the value.

house_condition_phrases: the phrases that name a level in a listing's
description, in lower case, with no spaces around a plus ("2+1"). Only
phrases of need: "full refurbishment" alone is as often "has undergone a
full refurbishment". Both tables are the dictionary, to edit by hand:

    INSERT INTO house_condition_phrases (phrase, level) VALUES ('needs a new kitchen', 'modernise');
    UPDATE house_condition_levels SET cost_per_m2 = 450 WHERE level = 'refurbish';

db/estimate_price.sql's house_condition() reads them; estimate_price
gives the works and value_as_is, and offer_price takes the works off
when no viewing has found any.

valuation_backtest.condition, works, layout and layout_discount: what
the backtest found for each house, so it shows how far below their
estimates such houses sold, against the dictionary's figures.

Downgrade drops the columns and the tables.
"""
from alembic import op


# revision identifiers, used by Alembic.
revision = '056'
down_revision = '055'
branch_labels = None
depends_on = None

LEVELS = [
    # level, aspect, rank, cost_per_m2, amount, description
    ("touch_up", "condition", 1, 40, None, "Cosmetic: redecoration, a touch-up"),
    ("modernise", "condition", 2, 200, None, "Dated: a kitchen, a bathroom, decoration to update"),
    ("refurbish", "condition", 3, 400, None, "Throughout: rewiring, heating, kitchen, bathroom, plastering"),
    ("two_plus_one", "layout", 1, None, 25000,
     "2+1: the third bedroom a box room, £20,000 to £30,000 under an ordinary three-bedroom house"),
]

PHRASES = {
    "touch_up": [
        "touch up", "touch-up", "touchup", "lick of paint", "freshen up", "cosmetic updating",
        "cosmetic improvement", "some cosmetic", "redecoration", "would benefit from some updating",
    ],
    "modernise": [
        "in need of modernisation", "requires modernisation", "requiring modernisation", "needs modernisation",
        "would benefit from modernisation", "would benefit from some modernisation", "modernisation required",
        "scope to modernise", "in need of updating", "in need of some updating", "requires updating",
        "requiring updating", "needs updating", "would benefit from updating", "updating required",
    ],
    "refurbish": [
        "in need of refurbishment", "requires refurbishment", "requiring refurbishment", "needs refurbishment",
        "refurbishment required", "would benefit from refurbishment", "would benefit from a refurbishment",
        "would benefit from full refurbishment", "would benefit from a full refurbishment",
        "in need of renovation", "requires renovation", "requiring renovation", "renovation project",
        "in need of complete", "requires extensive", "doer upper", "doer-upper", "unmodernised",
        "un-modernised", "cash buyers only",
    ],
    "two_plus_one": [
        "2+1", "two plus one", "box room", "boxroom", "bedroom three/study", "bedroom 3/study",
        "third bedroom/study", "study/bedroom",
    ],
}


def _quote(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def upgrade() -> None:
    op.execute("""
        CREATE TABLE house_condition_levels (
            level        text PRIMARY KEY,
            aspect       text    NOT NULL CHECK (aspect IN ('condition', 'layout')),
            rank         integer NOT NULL,          -- within its aspect, the higher wins
            cost_per_m2  numeric CHECK (cost_per_m2 >= 0),
            amount       numeric CHECK (amount >= 0),
            description  text    NOT NULL,
            CHECK ((aspect = 'condition') = (cost_per_m2 IS NOT NULL)),
            CHECK ((aspect = 'layout') = (amount IS NOT NULL))
        )""")
    op.execute("""
        CREATE TABLE house_condition_phrases (
            phrase  text PRIMARY KEY CHECK (phrase = lower(phrase) AND phrase !~ '(\\s\\+|\\+\\s)'),
            level   text NOT NULL REFERENCES house_condition_levels(level) ON UPDATE CASCADE ON DELETE CASCADE
        )""")
    op.execute("INSERT INTO house_condition_levels VALUES " + ", ".join(
        f"({_quote(level)}, {_quote(aspect)}, {rank}, {'NULL' if cost is None else cost}, "
        f"{'NULL' if amount is None else amount}, {_quote(text)})"
        for level, aspect, rank, cost, amount, text in LEVELS))
    op.execute("INSERT INTO house_condition_phrases VALUES " + ", ".join(
        f"({_quote(phrase)}, {_quote(level)})" for level, phrases in PHRASES.items() for phrase in phrases))
    op.execute("""ALTER TABLE valuation_backtest
                  ADD COLUMN condition text,
                  ADD COLUMN works numeric,
                  ADD COLUMN layout text,
                  ADD COLUMN layout_discount numeric""")


def downgrade() -> None:
    op.execute("""ALTER TABLE valuation_backtest
                  DROP COLUMN condition, DROP COLUMN works, DROP COLUMN layout, DROP COLUMN layout_discount""")
    op.execute("DROP TABLE IF EXISTS house_condition_phrases")
    op.execute("DROP TABLE IF EXISTS house_condition_levels")
