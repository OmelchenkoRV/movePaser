"""Repair stored sizes that are implausible for their bedrooms

Revision ID: 032
Revises: 031
Create Date: 2026-11-25

The scraper stored the first number it found next to "sq ft" or "sq m",
without its unit, and looked for one anywhere on the page when the SIZE
field said "Ask agent". So square metres, or the size of a room or a
garden, could stand as the size of a house, and the location rule
(FR-4.3) set one against another. It now reads the size with its unit,
stores it in square feet, and stores a size implausible for the bedrooms
as unknown (FR-4.14, utils/sizes.py).

A stored size has no unit, so this revision applies the bounds only. In
every snapshot, a size below 100 sq ft per room or above 1,500 becomes
NULL, counting the bedrooms and one more room: outside 400 to 6,000 for
three bedrooms. With the bedrooms unknown, only a size below 100 does.
The bounds are written here as they stand in utils/sizes.py at this
revision.

Where the unit can be told, from the listing's page, the freshness audit
writes the size it reads into the latest snapshot (record_size()), so a
live listing gets its size the next time it is audited. A listing off
the market keeps a plausible stored size. Downgrade leaves the sizes
repaired: the old figures were wrong and nothing depends on them.
"""
from alembic import op
from sqlalchemy import text


# revision identifiers, used by Alembic.
revision = '032'
down_revision = '031'
branch_labels = None
depends_on = None


# Rooms are the bedrooms and one more; "Studio" has none. NULL rooms:
# the bedrooms are unknown.
REPAIR_SQL = """
    WITH judged AS (
        SELECT id, size,
               CASE
                   WHEN bedrooms ~ '[0-9]' THEN substring(bedrooms FROM '[0-9]+')::numeric + 1
                   WHEN bedrooms ILIKE '%studio%' THEN 1
               END AS rooms
        FROM listing_snapshots
        WHERE size IS NOT NULL
    )
    UPDATE listing_snapshots s
    SET size = NULL
    FROM judged j
    WHERE s.id = j.id
      AND CASE WHEN j.rooms IS NULL THEN j.size < 100
               ELSE j.size < 100 * j.rooms OR j.size > 1500 * j.rooms
          END
"""


def upgrade() -> None:
    bind = op.get_bind()
    stored = bind.execute(text("SELECT count(*) FROM listing_snapshots WHERE size IS NOT NULL")).scalar()
    repaired = bind.execute(text(REPAIR_SQL)).rowcount
    print(f"[032] {repaired} of {stored} stored sizes were implausible for their bedrooms; now unknown.")


def downgrade() -> None:
    print("[032] Nothing to undo: the repaired sizes stay repaired.")
