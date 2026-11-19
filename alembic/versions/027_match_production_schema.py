"""Give a database built by migrations production's column types and rules

Revision ID: 027
Revises: 026
Create Date: 2026-11-19

Production's tables are older than the consolidated baseline (012), which
creates only what is missing, so production kept its own column types,
and rules added by hand were never written into a migration. A database
built by Alembic, as in CI, therefore differed from production, and the
tests ran on a more lenient schema: revision 026 passed them and failed
on production because listing_snapshots.created_at has a time zone there.

Compared on 19 Nov 2026, schema against schema. This revision makes a
database built by migrations match production:

    listing_snapshots.created_at      timestamp -> timestamp with time zone
    listing_snapshots.latitude,
                      longitude       numeric(10,7) -> double precision
    places.created_at                 timestamp -> timestamp with time zone
    listing_snapshots                 checks on price, size, latitude,
                                      longitude and council_tax_band;
                                      unique (listing_id, created_at)
    addresses                         unique display_address
    indexes                           the four production has in addition

Every step checks first: a column already of production's type, a check
already on that column, a unique constraint already on those columns, an
index of that name. On production every check finds its object, so the
revision changes nothing there.

A column type changes only after the views that read the table, and any
function built on those views, are dropped; they are created again from
their own definitions, with their comments, in the same transaction. A
test database with the analytics views applied by hand keeps them.

Not carried over:
- places.place_type stays text with a check on the four values, where
  production has place_type_enum. The two accept the same values and
  compare with literals alike, and the analytics views of a test database
  compare place_type with text, so they could not be recreated on the enum.
- the place_transitions table and its function, enums and audit view,
  three old helper functions, and the analytics views. They are applied by
  hand from db/*.sql and used only for analysis.
- tenure_types.created_at, which only a database built by migrations has,
  and index names that differ.

Downgrade leaves the schema as it is: production never had the old types.
"""
from alembic import op
from sqlalchemy import text


# revision identifiers, used by Alembic.
revision = '027'
down_revision = '026'
branch_labels = None
depends_on = None


# Views that read a table, directly or through other views, deepest last.
_DEPENDENT_VIEWS_SQL = """
    WITH RECURSIVE deps(oid, depth) AS (
        SELECT DISTINCT r.ev_class, 1
        FROM pg_depend d JOIN pg_rewrite r ON r.oid = d.objid
        WHERE d.refobjid = CAST(:table AS regclass) AND r.ev_class <> d.refobjid
        UNION
        SELECT DISTINCT r.ev_class, deps.depth + 1
        FROM deps JOIN pg_depend d ON d.refobjid = deps.oid JOIN pg_rewrite r ON r.oid = d.objid
        WHERE r.ev_class <> deps.oid
    )
    SELECT c.relname AS name, pg_get_viewdef(c.oid) AS definition,
           obj_description(c.oid, 'pg_class') AS comment, max(deps.depth) AS depth
    FROM deps JOIN pg_class c ON c.oid = deps.oid
    WHERE c.relkind = 'v'
    GROUP BY c.oid, c.relname
    ORDER BY max(deps.depth), c.relname
"""

# Functions that depend on those views, or on their row types (an
# analytics function returning SETOF a view): they block dropping the view.
_DEPENDENT_FUNCTIONS_SQL = """
    SELECT DISTINCT p.oid, pg_get_functiondef(p.oid) AS definition,
           p.proname || '(' || pg_get_function_identity_arguments(p.oid) || ')' AS signature,
           obj_description(p.oid, 'pg_proc') AS comment
    FROM pg_depend d
    JOIN pg_proc p ON d.classid = 'pg_proc'::regclass AND p.oid = d.objid
    JOIN pg_class c ON d.refobjid IN (c.oid, c.reltype)
    WHERE c.relnamespace = 'public'::regnamespace AND c.relname = ANY (CAST(:views AS text[]))
"""

_COLUMN_TYPE_SQL = """
    SELECT format_type(a.atttypid, a.atttypmod)
    FROM pg_attribute a
    WHERE a.attrelid = CAST(:table AS regclass) AND a.attname = :column AND NOT a.attisdropped
"""

# A constraint of the given kind on exactly the given columns.
_CONSTRAINT_ON_SQL = """
    SELECT EXISTS (
        SELECT 1 FROM pg_constraint c
        WHERE c.conrelid = CAST(:table AS regclass) AND c.contype::text = :kind
          AND (SELECT array_agg(a.attname::text ORDER BY a.attname::text)
               FROM pg_attribute a
               WHERE a.attrelid = c.conrelid AND a.attnum = ANY (c.conkey)) = CAST(:columns AS text[])
    )
"""

# listing_snapshots checks, by column, as production has them.
_SNAPSHOT_CHECKS = {
    "price": "price IS NULL OR (price > 0 AND price < 100000000)",
    "size": "size IS NULL OR (size > 0 AND size < 100000)",
    "latitude": "latitude IS NULL OR (latitude >= -90 AND latitude <= 90)",
    "longitude": "longitude IS NULL OR (longitude >= -180 AND longitude <= 180)",
    "council_tax_band": "council_tax_band IS NULL OR council_tax_band IN ('A', 'B', 'C', 'D', 'E', 'F', 'G', 'H')",
}

# Indexes production has in addition, by name.
_INDEXES = {
    "idx_listing_snapshots_has_images": "ON listing_snapshots (((minio_images IS NOT NULL)))",
    "idx_listing_snapshots_id_created": "ON listing_snapshots (listing_id, created_at DESC)",
    "idx_listing_state_failed": "ON listing_state (retry_count, last_checked_at) WHERE scrape_status = 'failed'",
    "idx_users_send_notification": "ON users (send_notification) WHERE send_notification = true AND is_active = true",
}


def _column_type(bind, table, column):
    return bind.execute(text(_COLUMN_TYPE_SQL), {"table": table, "column": column}).scalar()


def _has_constraint(bind, table, kind, columns):
    return bind.execute(text(_CONSTRAINT_ON_SQL),
                        {"table": table, "kind": kind, "columns": sorted(columns)}).scalar()


def _quoted(value):
    """A string literal, for COMMENT, which takes no parameters."""
    return "'" + value.replace("'", "''") + "'"


def _alter_with_views(bind, table, statements):
    """Run ALTER statements on a table whose columns views read: drop the
    views, and the functions built on them, alter, and create them again
    from their saved definitions, with their comments."""
    views = bind.execute(text(_DEPENDENT_VIEWS_SQL), {"table": table}).mappings().all()
    functions = bind.execute(text(_DEPENDENT_FUNCTIONS_SQL),
                             {"views": [v["name"] for v in views]}).mappings().all()
    for function in functions:
        bind.exec_driver_sql(f"DROP FUNCTION {function['signature']}")
    for view in reversed(views):
        bind.exec_driver_sql(f'DROP VIEW "{view["name"]}"')
    for statement in statements:
        bind.execute(text(statement))
    for view in views:
        bind.exec_driver_sql(f'CREATE VIEW "{view["name"]}" AS {view["definition"]}')
        if view["comment"] is not None:
            bind.exec_driver_sql(f'COMMENT ON VIEW "{view["name"]}" IS {_quoted(view["comment"])}')
    for function in functions:
        bind.exec_driver_sql(function["definition"])
        if function["comment"] is not None:
            bind.exec_driver_sql(f"COMMENT ON FUNCTION {function['signature']} IS {_quoted(function['comment'])}")
    return [v["name"] for v in views] + [f["signature"] for f in functions]


def upgrade() -> None:
    bind = op.get_bind()
    done = []

    # Column types of listing_snapshots.
    alters = []
    if _column_type(bind, "listing_snapshots", "created_at") == "timestamp without time zone":
        alters.append("ALTER TABLE listing_snapshots ALTER COLUMN created_at TYPE timestamp with time zone")
    for column in ("latitude", "longitude"):
        if _column_type(bind, "listing_snapshots", column) != "double precision":
            alters.append(f"ALTER TABLE listing_snapshots ALTER COLUMN {column} TYPE double precision")
    if alters:
        views = _alter_with_views(bind, "listing_snapshots", alters)
        done.append(f"listing_snapshots column types ({len(alters)}; recreated: {', '.join(views) or 'none'})")

    # places.created_at.
    if _column_type(bind, "places", "created_at") == "timestamp without time zone":
        views = _alter_with_views(bind, "places", [
            "ALTER TABLE places ALTER COLUMN created_at TYPE timestamp with time zone"])
        done.append(f"places.created_at type (recreated: {', '.join(views) or 'none'})")

    # Rules production enforces.
    for column, check in _SNAPSHOT_CHECKS.items():
        if not _has_constraint(bind, "listing_snapshots", "c", [column]):
            bind.execute(text(f"ALTER TABLE listing_snapshots ADD CONSTRAINT listing_snapshots_{column}_check "
                              f"CHECK ({check})"))
            done.append(f"check on listing_snapshots.{column}")
    if not _has_constraint(bind, "listing_snapshots", "u", ["listing_id", "created_at"]):
        bind.execute(text("ALTER TABLE listing_snapshots ADD CONSTRAINT listing_snapshots_unique_snapshot "
                          "UNIQUE (listing_id, created_at)"))
        done.append("unique (listing_id, created_at) on listing_snapshots")
    if not _has_constraint(bind, "addresses", "u", ["display_address"]):
        bind.execute(text("ALTER TABLE addresses ADD CONSTRAINT addresses_unique_display_address "
                          "UNIQUE (display_address)"))
        done.append("unique display_address on addresses")

    for name, definition in _INDEXES.items():
        exists = bind.execute(text("SELECT to_regclass(:name) IS NOT NULL"), {"name": name}).scalar()
        if not exists:
            bind.execute(text(f"CREATE INDEX {name} {definition}"))
            done.append(f"index {name}")

    print("[027] " + ("Changed: " + "; ".join(done) + "." if done
                      else "Nothing to change: the schema already matches production."))


def downgrade() -> None:
    print("[027] Nothing to undo: production never had the old column types.")
