"""Patterns in the condition dictionary, and a house converted to flats or an HMO

Revision ID: 058
Revises: 057
Create Date: 2026-12-17

FR-12.15: the backtest's 25 worst houses, read by hand, named their state
in words the dictionary's fixed phrases missed: "in need of general
modernisation", "requiring internal updating", "in need of comprehensive
updating", "no sanitary ware in the bathroom", "the 3rd bedroom being off
bedroom 2", "a third interconnected bedroom". Two of the three worst were
not one house at all: a terrace converted into two self-contained
apartments, and a former HMO, both sold whole to investors below a
family house's price.

house_condition_phrases.pattern: the phrase is a regular expression
(PostgreSQL's, matched against the description in lower case), for
words between ("in need of (?:general |some )*modernisation"); found, the
text it matched is the phrase reported. A pattern that does not compile
is refused when it is stored.

house_condition_levels gains the aspect use, whose share is taken off
the value: converted (20% by default), a house let as flats or rooms.
The backtest reports what such houses sold for, to set it by.

valuation_backtest.house_use and use_discount: what the backtest found.

Downgrade drops them, the patterns and the use rows.
"""
from alembic import op


# revision identifiers, used by Alembic.
revision = '058'
down_revision = '057'
branch_labels = None
depends_on = None

# (phrase, level, pattern)
PHRASES = [
    # refurbish
    ("no sanitary ware", "refurbish", False),
    ("cash purchasers only", "refurbish", False),
    ("responsible for fitting", "refurbish", False),
    ("comprehensive updating", "refurbish", False),
    ("seeking to renovate", "refurbish", False),
    (r"in need of (?:comprehensive|complete|full|extensive|total|major) (?:updating|modernisation|renovation|refurbishment)",
     "refurbish", True),
    # modernise
    ("blank canvas", "modernise", False),
    ("put their own stamp", "modernise", False),
    ("put your own stamp", "modernise", False),
    ("create your own style", "modernise", False),
    ("scope to improve", "modernise", False),
    ("reflected in the price", "modernise", False),
    ("reflected in price", "modernise", False),
    ("priced very competitively", "modernise", False),
    (r"in need of (?:general |some |a degree of |internal )*(?:modernisation|updating|modernising|improvement)",
     "modernise", True),
    (r"requir(?:es|ing|e) (?:some |general |internal |a degree of )*(?:modernisation|updating|modernising)",
     "modernise", True),
    (r"\ycanvass?\y", "modernise", True),
    # two_plus_one
    (r"(?:third|3rd) bedroom (?:being )?(?:off|through|via|accessed (?:off|through|via)) (?:the )?(?:main )?bedroom",
     "two_plus_one", True),
    (r"(?:interconnect(?:ed|ing)|inter-connect(?:ed|ing)|walk-through|walk through) (?:third |3rd |single )?bedroom",
     "two_plus_one", True),
    # converted
    ("self-contained apartments", "converted", False),
    ("self-contained flats", "converted", False),
    ("self contained flats", "converted", False),
    ("two flats", "converted", False),
    ("converted into two", "converted", False),
    ("converted into flats", "converted", False),
    ("house of multiple occupation", "converted", False),
    ("house in multiple occupation", "converted", False),
    ("multiple occupancy", "converted", False),
    ("student let", "converted", False),
    (r"\yhmo\y", "converted", True),
]


def _quote(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def upgrade() -> None:
    op.execute("""ALTER TABLE house_condition_phrases
                  ADD COLUMN pattern boolean NOT NULL DEFAULT false,
                  ADD CONSTRAINT house_condition_phrases_pattern_check
                      CHECK (NOT pattern OR ('' ~ phrase) IS NOT NULL)""")
    op.execute("ALTER TABLE house_condition_levels DROP CONSTRAINT house_condition_levels_aspect_check")
    op.execute("ALTER TABLE house_condition_levels DROP CONSTRAINT house_condition_levels_share_check1")
    op.execute("""ALTER TABLE house_condition_levels
                  ADD CONSTRAINT house_condition_levels_aspect_check
                      CHECK (aspect IN ('condition', 'layout', 'construction', 'use')),
                  ADD CONSTRAINT house_condition_levels_share_check1
                      CHECK ((aspect IN ('construction', 'use')) = (share IS NOT NULL))""")
    op.execute("""INSERT INTO house_condition_levels (level, aspect, rank, share, description, priced_on)
                  VALUES ('converted', 'use', 1, 0.20,
                          'Converted to flats or let as an HMO: sold whole, to investors, below a family house',
                          DATE '2026-12-17')""")
    # As the driver's own SQL: SQLAlchemy's text() would read "(?:comprehensive" as a bind parameter.
    op.get_bind().exec_driver_sql("INSERT INTO house_condition_phrases (phrase, level, pattern) VALUES " + ", ".join(
        f"({_quote(phrase)}, {_quote(level)}, {'true' if pattern else 'false'})" for phrase, level, pattern in PHRASES)
        + " ON CONFLICT (phrase) DO UPDATE SET level = EXCLUDED.level, pattern = EXCLUDED.pattern")
    op.execute("ALTER TABLE valuation_backtest ADD COLUMN house_use text, ADD COLUMN use_discount numeric")


def downgrade() -> None:
    op.execute("ALTER TABLE valuation_backtest DROP COLUMN house_use, DROP COLUMN use_discount")
    op.execute("DELETE FROM house_condition_phrases WHERE pattern")
    op.execute("DELETE FROM house_condition_phrases WHERE phrase IN (" + ", ".join(
        _quote(phrase) for phrase, _, pattern in PHRASES if not pattern) + ")")
    op.execute("DELETE FROM house_condition_levels WHERE aspect = 'use'")
    op.execute("ALTER TABLE house_condition_levels DROP CONSTRAINT house_condition_levels_share_check1")
    op.execute("ALTER TABLE house_condition_levels DROP CONSTRAINT house_condition_levels_aspect_check")
    op.execute("""ALTER TABLE house_condition_levels
                  ADD CONSTRAINT house_condition_levels_aspect_check
                      CHECK (aspect IN ('condition', 'layout', 'construction')),
                  ADD CONSTRAINT house_condition_levels_share_check1
                      CHECK ((aspect = 'construction') = (share IS NOT NULL))""")
    op.execute("ALTER TABLE house_condition_phrases DROP CONSTRAINT house_condition_phrases_pattern_check, "
               "DROP COLUMN pattern")
