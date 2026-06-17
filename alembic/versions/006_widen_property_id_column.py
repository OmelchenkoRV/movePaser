"""Widen properties.property_id from VARCHAR(15) to VARCHAR(50)

Revision ID: 006
Revises: 005
Create Date: 2026-06-17

`db/database.py` has declared `property_id VARCHAR(50)` for a long time,
but production was found to be `VARCHAR(15)` - a drift introduced by an
earlier untracked migration.

Complication: a *variable* number of views depend on this column across
deployments. `db/create_properties_view.sql` defines:

    latest_properties_with_full_location
    properties_summary
    get_properties_by_town(TEXT)

`db/create_context_views.sql` then layers on:

    properties_summary_canonical
    properties_summary_market         (depends on properties directly)
    properties_summary                (rewritten to wrap _market)
    get_properties_by_town(TEXT)      (rewritten with explicit RETURNS TABLE)

Whether any given environment has all of these depends on whether the
context-views file was applied. Hard-coding the list breaks the moment
someone adds a sixth view.

Strategy: query `pg_depend` at runtime to find every view that depends
(transitively) on `properties.property_id`, save the live definitions,
drop them, alter the column, then recreate from the saved definitions.
This adapts to whatever is actually in the deployed schema.

Functions are handled separately because `pg_depend` doesn't surface
function dependencies through the same join shape. The two known
functions (`get_properties_by_town` in two forms) are dropped by name;
they'll be recreated by re-running the canonical SQL on the next
`init_schema` boot if needed - but the migration itself focuses on the
column widening, not full view-stack reconstitution.

Downgrade: re-narrowing to VARCHAR(15) requires that every existing
value fits. The downgrade refuses if any row violates that.
"""
from alembic import op
from sqlalchemy import text


# revision identifiers, used by Alembic.
revision = '006'
down_revision = '005'
branch_labels = None
depends_on = None


def _find_dependent_views(conn):
    """Walk pg_depend transitively from properties.property_id and return
    a list of (view_name, view_def, depth) tuples ordered deepest-first.

    Depth = how many view-on-view hops from the base table. Drop in this
    order, recreate in reverse.
    """
    rows = conn.execute(text("""
        WITH RECURSIVE dependents AS (
            -- Anchor: views that reference properties.property_id directly
            SELECT DISTINCT
                view_class.oid       AS view_oid,
                view_class.relname   AS view_name,
                0                    AS depth
            FROM pg_depend d
            JOIN pg_rewrite r        ON d.objid = r.oid
            JOIN pg_class view_class ON r.ev_class = view_class.oid
            JOIN pg_class src_class  ON d.refobjid = src_class.oid
            JOIN pg_attribute att
                    ON att.attrelid = d.refobjid
                   AND att.attnum   = d.refobjsubid
            WHERE src_class.relname = 'properties'
              AND att.attname       = 'property_id'
              AND view_class.relkind = 'v'

            UNION

            -- Recursive: views that depend on any view we already know about
            SELECT DISTINCT
                vc.oid,
                vc.relname,
                dependents.depth + 1
            FROM dependents
            JOIN pg_depend d  ON d.refobjid = dependents.view_oid
            JOIN pg_rewrite r ON d.objid = r.oid
            JOIN pg_class vc  ON r.ev_class = vc.oid
            WHERE vc.relkind = 'v'
              AND vc.oid != dependents.view_oid
        )
        SELECT
            view_name,
            pg_get_viewdef(view_oid, true) AS view_def,
            MAX(depth)                     AS depth
        FROM dependents
        GROUP BY view_oid, view_name
        ORDER BY MAX(depth) DESC, view_name
    """)).fetchall()
    return [(r.view_name, r.view_def, r.depth) for r in rows]


def upgrade() -> None:
    conn = op.get_bind()

    # 1. Discover what depends on the column right now.
    saved = _find_dependent_views(conn)
    print(f"[006] Found {len(saved)} dependent view(s): "
          f"{[v[0] for v in saved]}")

    # 2. Drop every dependent view in deepest-first order. CASCADE on each
    #    for safety against transitive deps we may have missed.
    for view_name, _, _ in saved:
        op.execute(text(f'DROP VIEW IF EXISTS "{view_name}" CASCADE'))

    # 3. Drop dependent functions. Both signatures of get_properties_by_town
    #    have lived here at different times; CASCADE on the table version is
    #    a defensive net for anything else nearby.
    op.execute(text("DROP FUNCTION IF EXISTS get_properties_by_town(TEXT) CASCADE"))

    # 4. The column widening itself.
    op.execute(text(
        "ALTER TABLE properties ALTER COLUMN property_id TYPE VARCHAR(50)"
    ))
    print("[006] properties.property_id widened to VARCHAR(50)")

    # 5. Recreate views in reverse order (shallowest first), using their
    #    live definitions captured before the drop.
    for view_name, view_def, _ in reversed(saved):
        op.execute(text(f'CREATE VIEW "{view_name}" AS {view_def}'))
    print(f"[006] Recreated {len(saved)} view(s) from saved definitions")

    # 6. The function isn't recreated here. Re-running
    #    db/create_properties_view.sql or db/create_context_views.sql
    #    (init_schema and bootstrap scripts already do this on worker
    #    startup) will restore it. If a deployment relies on the function
    #    being present immediately, run those scripts explicitly after
    #    this migration.


def downgrade() -> None:
    conn = op.get_bind()

    offender = conn.execute(text("""
        SELECT property_id
        FROM properties
        WHERE LENGTH(property_id) > 15
        LIMIT 1
    """)).scalar()

    if offender is not None:
        raise RuntimeError(
            f"Cannot downgrade properties.property_id to VARCHAR(15): "
            f"existing value '{offender}' is longer than 15 characters. "
            "Either delete the offending row(s) or skip the downgrade."
        )

    # Same dance in reverse: discover, drop, narrow, recreate.
    saved = _find_dependent_views(conn)
    for view_name, _, _ in saved:
        op.execute(text(f'DROP VIEW IF EXISTS "{view_name}" CASCADE'))
    op.execute(text("DROP FUNCTION IF EXISTS get_properties_by_town(TEXT) CASCADE"))

    op.execute(text(
        "ALTER TABLE properties ALTER COLUMN property_id TYPE VARCHAR(15)"
    ))

    for view_name, view_def, _ in reversed(saved):
        op.execute(text(f'CREATE VIEW "{view_name}" AS {view_def}'))
    print("[006] properties.property_id narrowed back to VARCHAR(15)")
