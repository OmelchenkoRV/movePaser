"""Add dwellings, agents, listings and the watchlist tables (phase 1)

Revision ID: 021
Revises: 020
Create Date: 2026-11-18

A listing is one agent's advert; a dwelling is the house. This revision
adds the tables that hold that distinction, the watchlist keyed by
dwelling, and a view with one row per house:

    dwellings             one row per house: address details and notes
    agents                one row per Rightmove agent branch
    listings              one row per listing: its dwelling and its agent
    listing_matches       one row per matched pair (filled from phase 5)
    watchlist             one row per watched house
    listing_image_hashes  one perceptual hash per stored photo (phase 7)
    push_log              one row per push event (phase 4)
    v_dwelling_latest     one row per house with its representative listing

It runs in three steps, in one transaction:

1. Drop four listing_snapshots columns that the migrations still create
   but production no longer has: address_line1, locality, full_address
   and url. Nothing reads or writes them, and url is NOT NULL in a
   migration-built database, so a snapshot insert fails there. On
   production this step finds none of them and does nothing.
   v_listing_latest selects every column, so where the columns exist it
   is dropped and recreated around the change, with its comment kept.

2. Create the seven tables and the view.

3. Backfill: give every existing listing that was seen live at least
   once its own dwelling and a listings row marked pre_agent_capture,
   so the agent_required constraint binds new rows only (FR-9.5). A
   listing only ever seen off the market gets neither, as for new
   listings (FR-4.1). The street is the building of the listing's most
   recent address, and the postcode is that address's place when it is
   a full postcode. Dwellings are numbered and dated by the listing's
   first snapshot, so an older dwelling is the older house record when
   phase 5 merges two of them.

Downgrade drops the view and the seven tables. It does not restore the
four legacy columns: production never had them, and nothing uses them.
"""
from alembic import op
from sqlalchemy import text


# revision identifiers, used by Alembic.
revision = '021'
down_revision = '020'
branch_labels = None
depends_on = None


LEGACY_SNAPSHOT_COLUMNS = ('address_line1', 'locality', 'full_address', 'url')

# The definition from Alembic 014, on the names from 019.
V_LISTING_LATEST_SQL = """
    CREATE VIEW v_listing_latest AS
    SELECT DISTINCT ON (listing_id) *
    FROM listing_snapshots
    ORDER BY listing_id, created_at DESC
"""

NEW_TABLES = [
    """
    CREATE TABLE dwellings (
        id             bigserial PRIMARY KEY,
        paon           text,                     -- house number or name (Land Registry naming)
        saon           text,                     -- flat or unit
        street         text,
        postcode       text,
        uprn           text,                     -- Unique Property Reference Number, when known
        address_source text CHECK (address_source IN
                           ('LISTING','VIEWING','PHOTO','EPC','LAND_REGISTRY','OTHER')),
        notes          text,
        merged_into    bigint REFERENCES dwellings(id),
        created_at     timestamptz NOT NULL DEFAULT now(),
        updated_at     timestamptz NOT NULL DEFAULT now()
    )
    """,
    """
    CREATE TABLE agents (
        id                  serial PRIMARY KEY,
        name                text,                -- branch name; empty until first read from a page
        rightmove_branch_id text NOT NULL UNIQUE,
        created_at          timestamptz NOT NULL DEFAULT now()
    )
    """,
    """
    CREATE TABLE listings (
        listing_id        text    PRIMARY KEY,   -- Rightmove's property ID
        dwelling_id       bigint  NOT NULL REFERENCES dwellings(id),
        agent_id          integer REFERENCES agents(id),
        pre_agent_capture boolean NOT NULL DEFAULT false,  -- true only for rows created by revision 021
        check_errors      integer NOT NULL DEFAULT 0,      -- light-check errors in a row (FR-2.13)
        -- every listing must have an agent, except those that existed before agents were captured
        CONSTRAINT agent_required CHECK (agent_id IS NOT NULL OR pre_agent_capture)
    )
    """,
    "CREATE INDEX idx_listings_dwelling ON listings (dwelling_id)",
    """
    CREATE TABLE listing_matches (
        listing_id_a  text        NOT NULL,
        listing_id_b  text        NOT NULL,
        confidence    text        NOT NULL CHECK (confidence IN ('MATCH','POSSIBLE')),
        match_basis   text        NOT NULL
                      CHECK (match_basis IN ('LOCATION','PHOTO_HASH','PHOTO_EMBEDDING','ADDRESS','MANUAL')),
        photo_matches integer,                   -- matching photo pairs, when photos were the basis
        status        text        NOT NULL DEFAULT 'active' CHECK (status IN ('active','rejected')),
        detected_at   timestamptz NOT NULL DEFAULT now(),
        updated_at    timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY (listing_id_a, listing_id_b),
        CHECK (listing_id_a < listing_id_b)      -- one row per pair
    )
    """,
    """
    CREATE TABLE watchlist (
        dwelling_id          bigint PRIMARY KEY REFERENCES dwellings(id),
        added_via_listing_id text        NOT NULL,       -- the listing the user named (FR-1.7)
        reason               text,
        check_every          interval    NOT NULL DEFAULT '8 hours',
        hot_until            timestamptz,
        active               boolean     NOT NULL DEFAULT true,
        added_at             timestamptz NOT NULL DEFAULT now(),
        deactivated_at       timestamptz
    )
    """,
    """
    CREATE TABLE listing_image_hashes (
        listing_id  text        NOT NULL,
        image_key   text        NOT NULL,         -- MinIO object key
        phash       bigint      NOT NULL,         -- 64-bit pHash, stored as a signed integer
        white_ratio real        NOT NULL,         -- share of near-white pixels, 0 to 1 (FR-7.13)
        created_at  timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY (listing_id, image_key)
    )
    """,
    "CREATE INDEX idx_listing_image_hashes_phash ON listing_image_hashes (phash)",
    """
    CREATE TABLE push_log (
        event_key  text PRIMARY KEY,   -- 'snapshot:<uuid>', 'match:<listing_id_a>:<listing_id_b>:<confidence>',
                                       -- 'check_failing:<listing_id>:<date>', 'backoff:<date>'
        channel    text        NOT NULL DEFAULT 'ntfy',
        title      text        NOT NULL,
        status     text        NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','sent','failed')),
        attempts   integer     NOT NULL DEFAULT 0,
        created_at timestamptz NOT NULL DEFAULT now(),
        sent_at    timestamptz
    )
    """,
]

# Dropped in this order on downgrade (children before parents).
DOWNGRADE_TABLES = [
    'push_log', 'listing_image_hashes', 'watchlist', 'listing_matches',
    'listings', 'agents', 'dwellings',
]

# FR-8.8 and FR-9.8. A listing is live unless its latest snapshot is OFF
# THE MARKET; a listing with no snapshot yet (added through the CLI
# before its first scrape) counts as live. The representative is: live
# before off the market; among live, an agreed sale before available;
# then the lowest price; then the most recent snapshot.
V_DWELLING_LATEST_SQL = """
    CREATE VIEW v_dwelling_latest AS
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
           p.listings
    FROM dwellings d
    JOIN ranked r       ON r.dwelling_id = d.id AND r.rank = 1
    JOIN per_dwelling p ON p.dwelling_id = d.id
    WHERE d.merged_into IS NULL
"""

V_DWELLING_LATEST_COMMENT = (
    "One row per house (dwelling): its representative listing, chosen live "
    "before off the market, then agreed sale before available, then lowest "
    "price, then most recent snapshot; plus the number of live listings and "
    "every listing with its agent (FR-8.8, FR-9.8)."
)

BACKFILL_SQL = [
    # One row per listing seen live at least once, numbered by first sight.
    """
    CREATE TEMP TABLE _dwelling_backfill ON COMMIT DROP AS
    SELECT row_number() OVER (ORDER BY seen.first_seen, seen.listing_id) AS dwelling_id,
           seen.listing_id,
           seen.first_seen,
           NULLIF(btrim(a.building), '')                        AS street,
           CASE WHEN pl.place_type = 'postcode' THEN pl.name END AS postcode
    FROM (
        SELECT s.listing_id, min(s.created_at) AS first_seen
        FROM listing_snapshots s
        LEFT JOIN statuses st ON st.id = s.status_id
        WHERE st.name IS NULL OR UPPER(st.name) <> 'OFF THE MARKET'
        GROUP BY s.listing_id
    ) seen
    LEFT JOIN LATERAL (
        SELECT s.address_id
        FROM listing_snapshots s
        WHERE s.listing_id = seen.listing_id AND s.address_id IS NOT NULL
        ORDER BY s.created_at DESC
        LIMIT 1
    ) latest_address ON true
    LEFT JOIN addresses a ON a.id = latest_address.address_id
    LEFT JOIN places pl   ON pl.id = a.place_id
    """,
    """
    INSERT INTO dwellings (id, street, postcode, created_at, updated_at)
    SELECT dwelling_id, street, postcode, first_seen, first_seen
    FROM _dwelling_backfill
    """,
    """
    INSERT INTO listings (listing_id, dwelling_id, pre_agent_capture)
    SELECT listing_id, dwelling_id, true
    FROM _dwelling_backfill
    """,
    # The ids were set explicitly, so move the sequence past them.
    """
    SELECT setval(pg_get_serial_sequence('dwellings', 'id'),
                  COALESCE((SELECT max(id) FROM dwellings), 1),
                  (SELECT count(*) > 0 FROM dwellings))
    """,
]


def _sql_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _drop_legacy_snapshot_columns(conn) -> None:
    present_columns = set(conn.execute(text("""
        SELECT column_name
        FROM information_schema.columns
        WHERE table_schema = current_schema()
          AND table_name = 'listing_snapshots'
    """)).scalars())
    legacy = [c for c in LEGACY_SNAPSHOT_COLUMNS if c in present_columns]
    if not legacy:
        print("[021] listing_snapshots has none of the legacy columns - nothing to drop")
        return

    comment = conn.execute(text(
        "SELECT obj_description('v_listing_latest'::regclass, 'pg_class')"
    )).scalar()
    # The view selects every column, so it depends on the legacy ones.
    # Dropping it without CASCADE fails loudly if anything else depends on it.
    op.execute(text("DROP VIEW v_listing_latest"))
    op.execute(text(
        "ALTER TABLE listing_snapshots "
        + ", ".join(f"DROP COLUMN {column}" for column in legacy)
    ))
    op.execute(text(V_LISTING_LATEST_SQL))
    if comment:
        op.execute(text(f"COMMENT ON VIEW v_listing_latest IS {_sql_literal(comment)}"))
    print(f"[021] Dropped legacy listing_snapshots columns: {', '.join(legacy)}")


def upgrade() -> None:
    conn = op.get_bind()

    _drop_legacy_snapshot_columns(conn)

    for statement in NEW_TABLES:
        op.execute(text(statement))
    op.execute(text(V_DWELLING_LATEST_SQL))
    op.execute(text(f"COMMENT ON VIEW v_dwelling_latest IS {_sql_literal(V_DWELLING_LATEST_COMMENT)}"))
    print("[021] Created dwellings, agents, listings, listing_matches, watchlist, "
          "listing_image_hashes, push_log and v_dwelling_latest")

    for statement in BACKFILL_SQL:
        op.execute(text(statement))
    created = conn.execute(text("SELECT count(*) FROM listings")).scalar()
    skipped = conn.execute(text("""
        SELECT count(DISTINCT s.listing_id)
        FROM listing_snapshots s
        WHERE NOT EXISTS (SELECT 1 FROM listings l WHERE l.listing_id = s.listing_id)
    """)).scalar()
    op.execute(text("DROP TABLE _dwelling_backfill"))
    print(f"[021] Backfilled {created} listing(s), each with its own dwelling; "
          f"{skipped} listing(s) only ever seen off the market were left out")


def downgrade() -> None:
    op.execute(text("DROP VIEW IF EXISTS v_dwelling_latest"))
    for table in DOWNGRADE_TABLES:
        op.execute(text(f"DROP TABLE IF EXISTS {table}"))
    print("[021] Dropped v_dwelling_latest and the seven phase 1 tables "
          "(the legacy listing_snapshots columns are not restored)")
