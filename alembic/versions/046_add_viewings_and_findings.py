"""Add viewings, viewing_photos, findings and finding_photos

Revision ID: 046
Revises: 045
Create Date: 2026-12-14

FR-11: viewings and what they found are recorded on the house, the
dwelling, so every listing of it shows them, one matched later included:

    viewings        a viewing of a dwelling: the listing it was booked
                    through, the date, who went, a first impression
                    (go_on, maybe, no) and notes (FR-11.1)
    viewing_photos  the photos taken on it, stored in MinIO under
                    viewings/<dwelling_id>/<viewing_id>/<file name>, with
                    when each was taken, the room it shows (FR-7.21's
                    kinds) and a caption (FR-11.2); a key is stored once
    findings        what was seen on a dwelling: its room, category,
                    severity, the fix it needs, its cost as a low and a
                    high figure, the specialist who must look first, whether
                    it is optional, and its status (FR-11.3)
    finding_photos  the photos that show a finding

When two dwellings merge, their viewings and findings move to the one
that stays; when a dwelling splits, a viewing goes with the listing it
was booked through and its findings with it (db/repositories/viewings.py).
A photo's key keeps the dwelling it was stored under.

The refurbishment estimate (FR-11.4) is a query over findings, not a
stored figure. Nothing existed before, so nothing is copied. Downgrade
drops the four tables and their rows; the photos stay in MinIO.
"""
from alembic import op


# revision identifiers, used by Alembic.
revision = '046'
down_revision = '045'
branch_labels = None
depends_on = None


# FR-11.3's categories; 'other' takes the rest.
CATEGORIES = ("damp", "cracks", "roof", "heating", "electrics", "plumbing", "windows", "asbestos",
              "garden_fences", "trees", "layout", "other")


def _sql_list(values) -> str:
    return ", ".join(f"'{v}'" for v in values)


UPGRADE = [
    """CREATE TABLE viewings (
        id          serial      PRIMARY KEY,
        dwelling_id bigint      NOT NULL REFERENCES dwellings(id),
        listing_id  text        REFERENCES listings(listing_id),   -- the listing it was booked through
        viewed_on   date        NOT NULL,
        attendees   text,
        impression  text        CHECK (impression IN ('go_on', 'maybe', 'no')),
        notes       text,
        created_at  timestamptz NOT NULL DEFAULT now()
    )""",
    "CREATE INDEX idx_viewings_dwelling ON viewings (dwelling_id)",
    """CREATE TABLE viewing_photos (
        id          serial      PRIMARY KEY,
        viewing_id  integer     NOT NULL REFERENCES viewings(id) ON DELETE CASCADE,
        image_key   text        NOT NULL UNIQUE,   -- viewings/<dwelling_id>/<viewing_id>/<file name>
        taken_at    timestamptz,                   -- from the photo's EXIF data
        room_kind   text,                          -- FR-7.21's kinds, or NULL
        caption     text,
        created_at  timestamptz NOT NULL DEFAULT now()
    )""",
    "CREATE INDEX idx_viewing_photos_viewing ON viewing_photos (viewing_id)",
    f"""CREATE TABLE findings (
        id          serial      PRIMARY KEY,
        dwelling_id bigint      NOT NULL REFERENCES dwellings(id),
        viewing_id  integer     REFERENCES viewings(id),
        room_kind   text,
        category    text        NOT NULL CHECK (category IN ({_sql_list(CATEGORIES)})),
        severity    text        NOT NULL CHECK (severity IN ('cosmetic', 'moderate', 'serious', 'deal_breaker')),
        description text        NOT NULL,
        fix         text,
        cost_low    integer     CHECK (cost_low >= 0),
        cost_high   integer     CHECK (cost_high >= cost_low),
        specialist  text,                          -- who must look first: structural engineer, surveyor, ...
        optional    boolean     NOT NULL DEFAULT false,   -- listed, not counted in the estimate
        status      text        NOT NULL DEFAULT 'open'
                                CHECK (status IN ('open', 'confirmed', 'dismissed', 'fixed')),
        created_at  timestamptz NOT NULL DEFAULT now(),
        updated_at  timestamptz NOT NULL DEFAULT now()
    )""",
    "CREATE INDEX idx_findings_dwelling ON findings (dwelling_id)",
    """CREATE TABLE finding_photos (
        finding_id  integer NOT NULL REFERENCES findings(id) ON DELETE CASCADE,
        photo_id    integer NOT NULL REFERENCES viewing_photos(id) ON DELETE CASCADE,
        PRIMARY KEY (finding_id, photo_id)
    )""",
    """COMMENT ON TABLE viewings IS
        'Viewings of a house (dwelling), with the listing each was booked through (FR-11.1)'""",
    """COMMENT ON TABLE viewing_photos IS
        'Photos taken on a viewing, stored in MinIO; private: never emailed, pushed or linked (FR-11.2)'""",
    """COMMENT ON TABLE findings IS
        'What viewings found on a house, its fix and cost; open and confirmed ones, not optional, '
        'add up to the refurbishment estimate (FR-11.3, FR-11.4)'""",
    "COMMENT ON TABLE finding_photos IS 'The photos that show a finding (FR-11.3)'",
]


def upgrade() -> None:
    for sql in UPGRADE:
        op.execute(sql)


def downgrade() -> None:
    for table in ("finding_photos", "findings", "viewing_photos", "viewings"):
        op.execute(f"DROP TABLE {table}")
