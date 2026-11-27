"""Give removed listings' snapshots the address they had

Revision ID: 039
Revises: 038
Create Date: 2026-11-27

When a listing's page says it was removed, the scraper writes an OFF THE
MARKET snapshot that copies the listing's latest one, so the house keeps
its price, bedrooms, pin and the rest (scraper/services/scraper_service.py,
the removed-listing record). Until 20 June 2026 it did not copy the
address: the snapshot was stored with no address_id and became the
listing's latest. A listing with no address has no street, so the
location rule (FR-4.3), photo matching (FR-7.7) and the address rule
(FR-8.5) never compared it with another listing, and its email card said
"Location not available". On 27 November 2026, 422 listings had a latest
snapshot with no address, and 421 of them had one in an earlier snapshot;
among them was a house relisted at the same pin with the same 28 photos,
which nothing had compared.

This revision gives each OFF THE MARKET snapshot with no address the
address of the listing's latest earlier snapshot that has one. A listing
first seen already removed has none to take and stays as it is; so does
any other snapshot without an address. Downgrade leaves the addresses in
place: nothing depends on their absence.

The houses are not matched again automatically. A dry run of
`python manage_photos.py match` shows the photo matches the repaired
addresses make possible, and --apply stores them.
"""
from alembic import op
from sqlalchemy import text


# revision identifiers, used by Alembic.
revision = '039'
down_revision = '038'
branch_labels = None
depends_on = None


# The removed-listing records without an address, each with the address
# of the listing's latest earlier snapshot that has one.
REPAIR_SQL = """
    WITH repaired AS (
        SELECT s.id,
               (SELECT e.address_id FROM listing_snapshots e
                WHERE e.listing_id = s.listing_id AND e.created_at < s.created_at AND e.address_id IS NOT NULL
                ORDER BY e.created_at DESC
                LIMIT 1) AS address_id
        FROM listing_snapshots s
        JOIN statuses st ON st.id = s.status_id
        WHERE s.address_id IS NULL AND UPPER(st.name) = 'OFF THE MARKET'
    )
    UPDATE listing_snapshots s
    SET address_id = r.address_id
    FROM repaired r
    WHERE s.id = r.id AND r.address_id IS NOT NULL
"""

COUNT_SQL = """
    SELECT count(*) FROM listing_snapshots s JOIN statuses st ON st.id = s.status_id
    WHERE s.address_id IS NULL AND UPPER(st.name) = 'OFF THE MARKET'
"""


def upgrade() -> None:
    bind = op.get_bind()
    without = bind.execute(text(COUNT_SQL)).scalar()
    repaired = bind.execute(text(REPAIR_SQL)).rowcount
    print(f"[039] {repaired} of {without} removed-listing snapshots without an address took the address "
          "of the listing's snapshot before.")


def downgrade() -> None:
    print("[039] Nothing to undo: the repaired addresses stay in place.")
