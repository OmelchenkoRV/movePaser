"""Add v_property_latest view (latest snapshot per property)

Revision ID: 014
Revises: 013
Create Date: 2026-06-30

The "give me one row per property_id with the most recent snapshot"
pattern was repeated inline in three callers:

  - workers/freshness_audit.py::fetch_candidates
  - db/database.py::get_all_properties_latest
  - db/database.py::get_stats (the avg_price subquery)

Each spelled `SELECT DISTINCT ON (property_id) ... ORDER BY
property_id, created_at DESC` slightly differently and was easy to
get subtly wrong (column lists drift, ORDER BY clause must match the
DISTINCT ON exactly to be deterministic).

This migration extracts the shape into a single thin view so each
caller becomes a normal `SELECT ... FROM v_property_latest WHERE ...`
query. The view is intentionally minimal - it just emits all columns
of the latest row per property, no joins. Callers add their own
joins (to property_state, statuses, etc.) on top.

`CREATE OR REPLACE` so this is idempotent. The view depends only on
the properties table (created in Alembic 012), so on fresh DBs it
applies cleanly after the baseline.

NB: this is distinct from `latest_properties_with_full_location` in
db/create_properties_view.sql - that one drags in the full places
hierarchy (recursive joins through county/town/locality/postcode)
and is intended for analytics / DataGrip queries. This new view is
the lightweight operational variant for hot-path callers that just
want "latest properties row per id".
"""
from alembic import op
from sqlalchemy import text


# revision identifiers, used by Alembic.
revision = '014'
down_revision = '013'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(text("""
        CREATE OR REPLACE VIEW v_property_latest AS
        SELECT DISTINCT ON (property_id) *
        FROM properties
        ORDER BY property_id, created_at DESC
    """))
    op.execute(text(
        "COMMENT ON VIEW v_property_latest IS "
        "'Latest snapshot row per property_id. Lightweight, no joins - "
        "for use by hot-path operational queries; see "
        "latest_properties_with_full_location for the analytics variant.'"
    ))
    print("[014] Created v_property_latest view")


def downgrade() -> None:
    op.execute(text("DROP VIEW IF EXISTS v_property_latest"))
    print("[014] Dropped v_property_latest view")
