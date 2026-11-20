"""Add is_auction to listing_snapshots, and to the listings of v_dwelling_latest

Revision ID: 029
Revises: 028
Create Date: 2026-11-20

FR-3.8, FR-3.9: an auction guide price is often well below what the house
sells for, so a push or an email that shows one without saying so is
hard to read. Rightmove marks an auction listing itself: auctionOnly in
the page data is true on every auction lot checked on 20 Nov 2026 and
false on a private sale. The full scrape stores it on each snapshot:

    listing_snapshots.is_auction   true, false, or NULL when not read

Existing snapshots keep NULL. The first full scrape that reads a listing
writes the value into its latest snapshot instead of a new one, so the
deploy writes no snapshot and sends no push.

The views that list the table's columns are made again, so they show the
new column:

    v_listing_latest    CREATE OR REPLACE: SELECT * adds the column at the end
    v_listing_history   dropped and created again: its range column comes
                        after the snapshot's columns, so the new column
                        cannot be added in place
    v_dwelling_latest   each entry of `listings` gains is_auction, which the
                        push, the email and the API read

Downgrade puts back the listings of revision 023 and keeps the column and
the other two views: dropping the column would mean dropping every view
built on listing_snapshots, and a NULL column changes nothing.
"""
import importlib.util
from pathlib import Path

from alembic import op
from sqlalchemy import text


# revision identifiers, used by Alembic.
revision = '029'
down_revision = '028'
branch_labels = None
depends_on = None

_VERSIONS = Path(__file__).resolve().parent


def _revision(filename):
    spec = importlib.util.spec_from_file_location(filename, _VERSIONS / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


V_LISTING_LATEST_SQL = """
    CREATE OR REPLACE VIEW v_listing_latest AS
    SELECT DISTINCT ON (listing_id) *
    FROM listing_snapshots
    ORDER BY listing_id, created_at DESC
"""

V_LISTING_HISTORY_COMMENT = (
    "COMMENT ON VIEW v_listing_history IS "
    "'Every snapshot with valid_during, the period it was current: from its created_at up to the "
    "listing''s next snapshot, open for the latest. The listings as they stood at a moment: "
    "WHERE valid_during @> timestamptz ''...''.'"
)

# The view of revision 023 with is_auction on every listing (FR-3.9).
V_DWELLING_LATEST_SQL = """
    CREATE OR REPLACE VIEW v_dwelling_latest AS
    WITH members AS (
        SELECT l.dwelling_id,
               l.listing_id,
               l.agent_id,
               ag.name                AS agent_name,
               ag.rightmove_branch_id,
               v.id                   AS listing_snapshot_id,
               v.price,
               v.status_id,
               st.name                AS status,
               v.address_id,
               v.created_at           AS snapshot_at,
               v.is_auction,
               COALESCE(UPPER(st.name) <> 'OFF THE MARKET', true) AS live,
               COALESCE(UPPER(st.name) IN ('SOLD STC', 'UNDER OFFER', 'RESERVED'), false)
                                      AS sale_agreed
        FROM listings l
        LEFT JOIN v_listing_latest v ON v.listing_id = l.listing_id
        LEFT JOIN statuses st        ON st.id = v.status_id
        LEFT JOIN agents ag          ON ag.id = l.agent_id
    ),
    ranked AS (
        SELECT m.*,
               row_number() OVER (
                   PARTITION BY m.dwelling_id
                   ORDER BY m.live DESC,
                            m.sale_agreed DESC,
                            m.price ASC NULLS LAST,
                            m.snapshot_at DESC NULLS LAST,
                            m.listing_id
               ) AS rank
        FROM members m
    ),
    per_dwelling AS (
        SELECT dwelling_id,
               count(*) FILTER (WHERE live) AS live_listings,
               count(*)                     AS listing_count,
               array_agg(listing_id ORDER BY rank) AS listing_ids,
               jsonb_agg(jsonb_build_object(
                   'listing_id', listing_id,
                   'agent',      agent_name,
                   'branch_id',  rightmove_branch_id,
                   'status',     status,
                   'price',      price,
                   'live',       live,
                   'is_auction', is_auction
               ) ORDER BY rank) AS listings
        FROM ranked
        GROUP BY dwelling_id
    )
    SELECT d.id                  AS dwelling_id,
           d.paon,
           d.saon,
           d.street,
           d.postcode,
           d.uprn,
           d.address_source,
           d.notes,
           r.listing_id,
           r.listing_snapshot_id,
           r.price,
           r.status_id,
           r.status,
           r.address_id,
           r.agent_id,
           r.agent_name,
           r.rightmove_branch_id,
           r.snapshot_at,
           p.live_listings,
           p.listing_count,
           p.listing_ids,
           p.listings,
           vd.verdict
    FROM dwellings d
    JOIN ranked r       ON r.dwelling_id = d.id AND r.rank = 1
    JOIN per_dwelling p ON p.dwelling_id = d.id
    LEFT JOIN dwelling_verdicts vd ON vd.dwelling_id = d.id
    WHERE d.merged_into IS NULL
"""


def upgrade() -> None:
    op.execute(text("ALTER TABLE listing_snapshots ADD COLUMN IF NOT EXISTS is_auction boolean"))
    op.execute(text(
        "COMMENT ON COLUMN listing_snapshots.is_auction IS "
        "'FR-3.8: Rightmove''s auctionOnly flag when the snapshot was taken; NULL when not read. "
        "The first value read for a listing is written into its latest snapshot.'"))
    op.execute(text(V_LISTING_LATEST_SQL))

    history_sql = _revision("026_add_v_listing_history.py").VIEW_SQL
    op.execute(text("DROP VIEW IF EXISTS v_listing_history"))
    op.execute(text(history_sql.format(view="v_listing_history", snapshots="listing_snapshots")))
    op.execute(text(V_LISTING_HISTORY_COMMENT))

    op.execute(text(V_DWELLING_LATEST_SQL))
    print("[029] listing_snapshots has is_auction (NULL until the next full scrape of each listing); "
          "v_listing_latest, v_listing_history and the listings of v_dwelling_latest carry it.")


def downgrade() -> None:
    op.execute(text(_revision("023_add_dwelling_verdicts.py").V_DWELLING_LATEST_SQL))
    print("[029] The listings of v_dwelling_latest are back to revision 023; "
          "listing_snapshots.is_auction and the other views keep the column.")
