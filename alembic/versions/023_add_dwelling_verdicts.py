"""Add dwelling verdicts and the verdict column of v_dwelling_latest

Revision ID: 023
Revises: 022
Create Date: 2026-11-18

A verdict is a judgement on a house, stored once per dwelling and read
by listing, so every listing of the house shows it (FR-8.12 to FR-8.15):

    dwelling_verdicts    at most one verdict per dwelling, with its reason
                         and the listing it was given on
    v_listing_verdicts   the verdict of any listing, through its dwelling
    v_dwelling_latest    gains a verdict column, at the end

No verdict table existed before, so nothing is copied. The only verdict
value is REJECT (the daily email leaves the house out, FR-6.3); the
check constraint is widened when another value is needed. Verdicts are
set with manage_dwellings.py, and merges and splits move them
(db/repositories/verdicts.py).

v_dwelling_latest is replaced in place (CREATE OR REPLACE VIEW adds a
column at the end), so the analytics views built on it keep working.
After upgrading, re-run db/create_properties_view.sql and then
db/create_context_views.sql to give them the verdict column too.

Downgrade puts a NULL verdict column in the view's place, because CREATE
OR REPLACE VIEW cannot drop a column while the analytics views depend on
it, then drops v_listing_verdicts and dwelling_verdicts. Revision 021's
downgrade drops the view altogether.
"""
from alembic import op
from sqlalchemy import text


# revision identifiers, used by Alembic.
revision = '023'
down_revision = '022'
branch_labels = None
depends_on = None


CREATE_VERDICTS_SQL = """
    CREATE TABLE dwelling_verdicts (
        dwelling_id         bigint      PRIMARY KEY REFERENCES dwellings(id),
        verdict             text        NOT NULL CHECK (verdict IN ('REJECT')),
        reason              text,
        given_on_listing_id text        NOT NULL,   -- the listing named when it was set (FR-8.14)
        created_at          timestamptz NOT NULL DEFAULT now(),
        updated_at          timestamptz NOT NULL DEFAULT now()
    )
"""

# FR-8.13: any listing of the house, including one that joins it later.
CREATE_LISTING_VERDICTS_SQL = """
    CREATE VIEW v_listing_verdicts AS
    SELECT l.listing_id,
           l.dwelling_id,
           v.verdict,
           v.reason,
           v.given_on_listing_id,
           v.created_at,
           v.updated_at
    FROM listings l
    JOIN dwelling_verdicts v ON v.dwelling_id = l.dwelling_id
"""

COMMENTS = {
    "TABLE dwelling_verdicts": (
        "At most one verdict per house (dwelling), with its reason and the "
        "listing it was given on (FR-8.12). REJECT leaves the house out of "
        "the daily email (FR-6.3)."
    ),
    "VIEW v_listing_verdicts": (
        "The verdict of every listing, through its dwelling, so all listings "
        "of a house show it (FR-8.13)."
    ),
    "VIEW v_dwelling_latest": (
        "One row per house (dwelling): its representative listing, chosen live "
        "before off the market, then agreed sale before available, then lowest "
        "price, then most recent snapshot; plus the number of live listings, "
        "every listing with its agent (FR-8.8, FR-9.8) and the house's verdict "
        "(FR-8.13)."
    ),
}

# The view of revision 021 with the verdict column at the end (FR-8.13).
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
                   'live',       live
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

# The same view with a NULL verdict, for the downgrade.
V_DWELLING_LATEST_DOWNGRADE_SQL = """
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
                   'live',       live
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
           NULL::text AS verdict
    FROM dwellings d
    JOIN ranked r       ON r.dwelling_id = d.id AND r.rank = 1
    JOIN per_dwelling p ON p.dwelling_id = d.id
    WHERE d.merged_into IS NULL
"""


def _sql_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def upgrade() -> None:
    op.execute(text(CREATE_VERDICTS_SQL))
    op.execute(text(CREATE_LISTING_VERDICTS_SQL))
    op.execute(text(V_DWELLING_LATEST_SQL))
    for target, comment in COMMENTS.items():
        op.execute(text(f"COMMENT ON {target} IS {_sql_literal(comment)}"))
    print("[023] Created dwelling_verdicts and v_listing_verdicts; v_dwelling_latest has a verdict column. "
          "Re-run db/create_properties_view.sql, then db/create_context_views.sql.")


def downgrade() -> None:
    op.execute(text(V_DWELLING_LATEST_DOWNGRADE_SQL))
    op.execute(text("DROP VIEW IF EXISTS v_listing_verdicts"))
    op.execute(text("DROP TABLE IF EXISTS dwelling_verdicts"))
    print("[023] Dropped v_listing_verdicts and dwelling_verdicts; the verdict column of "
          "v_dwelling_latest is NULL")
