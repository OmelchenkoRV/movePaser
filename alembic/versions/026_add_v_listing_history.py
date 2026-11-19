"""Add v_listing_history: each snapshot with the period it was current

Revision ID: 026
Revises: 025
Create Date: 2026-11-19

A snapshot is written only when a listing changes, so it stays current
until the listing's next snapshot. v_listing_history adds that period to
every snapshot row, so the listings as they stood at any moment are a
filter on one column:

    SELECT * FROM v_listing_history
    WHERE valid_during @> timestamptz '2026-10-01 12:00 Europe/London';

valid_during is a tstzrange from the snapshot's created_at up to, not
including, the next snapshot's; the latest snapshot's range is open at
the end. A listing's ranges therefore never overlap. Two snapshots with
the same created_at give the earlier one (by id) an empty range.

created_at is cast to timestamptz because its type differs between
databases: production's listing_snapshots predates the baseline (012)
and has timestamp with time zone, while a database built by Alembic has
timestamp without time zone. The cast does nothing in production; in a
test database it reads the value in the session's time zone. The first
version of this revision used tsrange and failed on production.

The dates are when the scraper saw a change, not when it happened on
Rightmove: a change between two scrapes shows from the second.

Like v_listing_latest, the view lists the table's columns as they are
now (s.*): a column added later does not appear until the view is
recreated, and dropping a column needs the view dropped first.
"""
from alembic import op
from sqlalchemy import text


# revision identifiers, used by Alembic.
revision = '026'
down_revision = '025'
branch_labels = None
depends_on = None


# {view} and {snapshots} are filled in by upgrade(), and by the tests,
# which run the same statement on a temporary table of each created_at
# type.
VIEW_SQL = """
    CREATE OR REPLACE VIEW {view} AS
    SELECT s.*,
           tstzrange(s.created_at::timestamptz,
                     (lead(s.created_at) OVER (PARTITION BY s.listing_id
                                               ORDER BY s.created_at, s.id))::timestamptz,
                     '[)') AS valid_during
    FROM {snapshots} s
"""


def upgrade() -> None:
    op.execute(text(VIEW_SQL.format(view="v_listing_history", snapshots="listing_snapshots")))
    op.execute(text(
        "COMMENT ON VIEW v_listing_history IS "
        "'Every snapshot with valid_during, the period it was current: from its created_at up to the "
        "listing''s next snapshot, open for the latest. The listings as they stood at a moment: "
        "WHERE valid_during @> timestamptz ''...''.'"
    ))
    print("[026] Created v_listing_history")


def downgrade() -> None:
    op.execute(text("DROP VIEW IF EXISTS v_listing_history"))
    print("[026] Dropped v_listing_history")
