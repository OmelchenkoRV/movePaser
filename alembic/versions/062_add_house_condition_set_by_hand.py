"""A house's condition, layout, construction or use set by hand, and more 2+1 phrases

Revision ID: 062
Revises: 061
Create Date: 2026-12-17

FR-12.15: house_condition finds a house's condition, layout, construction
and use in its listings' descriptions and, for a 2+1, its plans (FR-7.23).
What a viewing or the photos show the text and plans may not:
house_condition_set keeps a level set by hand on the house (manage_
sold_prices.py condition), which overrides what was found for its
aspect; a row with no level says the house has none of that aspect, as
when a plan was read wrong. It belongs to the house, so a relisting keeps
it, and a merge moves it to the house kept unless that has its own.
house_condition_levels gains UNIQUE (level, aspect) for the key that
keeps a level to its aspect.

house_condition_phrases gains the ways agents write that the third
bedroom is reached through another: "bedroom three, accessed via bedroom
two", "access to the third bedroom is through the main bedroom",
"bedroom 3 off bedroom 2". An en-suite reached from a bedroom is no 2+1,
so each needs a bedroom on both sides.

Downgrade drops the table, the key and the phrases.
"""
from alembic import op


# revision identifiers, used by Alembic.
revision = '062'
down_revision = '061'
branch_labels = None
depends_on = None

_OTHER = r"(?:the )?(?:main |master |principal |second |2nd |first |front |rear |other |another )?bedroom"
PHRASES = [
    (r"(?:bedroom (?:three|3|four|4)|(?:third|3rd|fourth|4th) bedroom)[^.;]{0,30}?\y(?:accessed|reached|entered) "
     r"(?:off|through|via|from) " + _OTHER),
    r"access to (?:the )?(?:(?:third|3rd|fourth|4th) bedroom|bedroom (?:three|3|four|4)) (?:is )?(?:off|through|via) "
    + _OTHER,
    r"(?:bedroom (?:three|3)|(?:third|3rd) bedroom) (?:is )?(?:off|through|via) bedroom (?:two|2|one|1)\y",
]


def _quote(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def upgrade() -> None:
    op.execute("ALTER TABLE house_condition_levels ADD CONSTRAINT house_condition_levels_level_aspect_key "
               "UNIQUE (level, aspect)")
    op.execute("""CREATE TABLE house_condition_set (
                      dwelling_id bigint      NOT NULL REFERENCES dwellings (id),
                      aspect      text        NOT NULL
                                  CHECK (aspect IN ('condition', 'layout', 'construction', 'use')),
                      level       text,       -- NULL: the house has none of this aspect
                      note        text,
                      set_at      timestamptz NOT NULL DEFAULT now(),
                      PRIMARY KEY (dwelling_id, aspect),
                      FOREIGN KEY (level, aspect) REFERENCES house_condition_levels (level, aspect)
                  )""")
    op.execute("""COMMENT ON TABLE house_condition_set IS
                  'A house''s condition, layout, construction or use set by hand (FR-12.15): overrides what '
                  'house_condition finds in its descriptions and plans; no level, none of that aspect'""")
    # As the driver's own SQL: SQLAlchemy's text() would read "(?:third" as a bind parameter.
    op.get_bind().exec_driver_sql(
        "INSERT INTO house_condition_phrases (phrase, level, pattern) VALUES "
        + ", ".join(f"({_quote(p)}, 'two_plus_one', true)" for p in PHRASES)
        + " ON CONFLICT (phrase) DO NOTHING")


def downgrade() -> None:
    op.get_bind().exec_driver_sql(
        "DELETE FROM house_condition_phrases WHERE phrase IN (" + ", ".join(_quote(p) for p in PHRASES) + ")")
    op.execute("DROP TABLE house_condition_set")
    op.execute("ALTER TABLE house_condition_levels DROP CONSTRAINT house_condition_levels_level_aspect_key")
