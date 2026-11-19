"""Add v_listing_history: each snapshot with the period it was current

Revision ID: 026
Revises: 025
Create Date: 2026-11-19

A snapshot is written only when a listing changes, so it stays current
until the listing's next snapshot. v_listing_history adds that period to
every snapshot row, so the listings as they stood at any moment are a
filter on one column:

    SELECT * FROM v_listing_history
    WHERE valid_during @> timestamp '2026-10-01 12:00';

valid_during is a tsrange, the type of listing_snapshots.created_at
(timestamp without time zone), from the snapshot's created_at up to,
not including, the next snapshot's; the latest snapshot's range is open
at the end. A listing's ranges therefore never overlap. Two snapshots
with the same created_at give the earlier one (by id) an empty range.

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


def upgrade() -> None:
    op.execute(text("""
        CREATE OR REPLACE VIEW v_listing_history AS
        SELECT s.*,
               tsrange(s.created_at,
                       lead(s.created_at) OVER (PARTITION BY s.listing_id ORDER BY s.created_at, s.id),
                       '[)') AS valid_during
        FROM listing_snapshots s
    """))
    op.execute(text(
        "COMMENT ON VIEW v_listing_history IS "
        "'Every snapshot with valid_during, the period it was current: from its created_at up to the "
        "listing''s next snapshot, open for the latest. The listings as they stood at a moment: "
        "WHERE valid_during @> timestamp ''...''.'"
    ))
    print("[026] Created v_listing_history")


def downgrade() -> None:
    op.execute(text("DROP VIEW IF EXISTS v_listing_history"))
    print("[026] Dropped v_listing_history")
