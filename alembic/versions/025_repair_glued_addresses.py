"""Repair addresses whose parts ran together

Revision ID: 025
Revises: 024
Create Date: 2026-11-19

Some listing pages give the address with no separator between its parts,
so the scraper stored "Briants AvenueCavershamReadingBerkshire" as the
display address, the same text as the building (the part before the
first comma), and the house's street with it. Street comparison (FR-4.3,
FR-7.7) then failed for those houses.

The scraper now puts the commas back (scraper/extractors/address.py,
tidy_address). This revision applies the same rule to the stored rows:

    addresses.display_address   line breaks become commas; a full
                                postcode run onto the last word is split
                                off; an address with no comma is split
                                where a word of three or more lower-case
                                letters runs into a capitalised word
    addresses.building          the first part of the same repair, for
                                buildings with no comma
    dwellings.street            the same as the building

Three lower-case letters keep names such as McDonald and MacGregor
whole. Rows with commas keep their words. Downgrade leaves the data
repaired: the old text was wrong and nothing depends on it.

Houses on a repaired street are not matched again automatically: photo
matching finds them with `python manage_photos.py match --apply`.
"""
from alembic import op
from sqlalchemy import text


# revision identifiers, used by Alembic.
revision = '025'
down_revision = '024'
branch_labels = None
depends_on = None


# A session-only function, so the three updates share one rule.
TIDY_FUNCTION_SQL = r"""
    CREATE FUNCTION pg_temp.tidy_address(s text) RETURNS text
    LANGUAGE sql IMMUTABLE AS $fn$
        SELECT regexp_replace(
                   CASE WHEN t ~ ',' THEN t ELSE regexp_replace(t, '([a-z]{3})([A-Z][a-z])', '\1, \2', 'g') END,
                   '([a-z]{3})([A-Z]{1,2}[0-9]{1,2}[A-Z]?\s?[0-9][A-Z]{2})$', '\1, \2')
        FROM (SELECT btrim(regexp_replace(s, '[ ,]*[\r\n]+[\s,]*', ', ', 'g'), ' ,') AS t) AS x
    $fn$
"""

DISPLAY_SQL = """
    UPDATE addresses SET display_address = pg_temp.tidy_address(display_address)
    WHERE display_address IS DISTINCT FROM pg_temp.tidy_address(display_address)
"""

BUILDING_SQL = """
    UPDATE addresses SET building = btrim(split_part(pg_temp.tidy_address(building), ',', 1))
    WHERE building !~ ','
      AND building IS DISTINCT FROM btrim(split_part(pg_temp.tidy_address(building), ',', 1))
"""

STREET_SQL = """
    UPDATE dwellings SET street = btrim(split_part(pg_temp.tidy_address(street), ',', 1)), updated_at = now()
    WHERE street !~ ','
      AND street IS DISTINCT FROM btrim(split_part(pg_temp.tidy_address(street), ',', 1))
"""


def upgrade() -> None:
    bind = op.get_bind()
    bind.execute(text(TIDY_FUNCTION_SQL))
    counts = {name: bind.execute(text(sql)).rowcount
              for name, sql in (("display addresses", DISPLAY_SQL), ("buildings", BUILDING_SQL),
                                ("dwelling streets", STREET_SQL))}
    bind.execute(text("DROP FUNCTION pg_temp.tidy_address(text)"))
    print("[025] Repaired " + ", ".join(f"{n} {name}" for name, n in counts.items()) + ".")


def downgrade() -> None:
    print("[025] Nothing to undo: the repaired addresses stay repaired.")
