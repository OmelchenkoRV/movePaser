"""Rename the property vocabulary to listings

Revision ID: 019
Revises: 018
Create Date: 2026-11-16

"Property" has meant two things in this schema: one Rightmove advert,
and the house it advertises. The advert is renamed to a *listing*
everywhere, so the word "property" is free for the house (the
dwellings table that comes next):

    properties                               -> listing_snapshots
    property_state                           -> listing_state
    property_scrapes                         -> listing_scrapes
    <each of those>.property_id              -> listing_id
    user_notifications.property_snapshot_id  -> listing_snapshot_id
    v_property_latest                        -> v_listing_latest

property_types keeps its name: detached or terraced describes the house.

Everything is renamed in place, nothing is dropped and recreated, so no
row is copied and every view keeps its exact definition:

  * Views follow a table or column rename on their own (they reference
    columns by position), but their *output* column names do not. So
    every view in the schema with a property_id or property_snapshot_id
    column has that column renamed. This is generic on purpose: the
    analytics views (db/create_properties_view.sql,
    db/create_context_views.sql) live outside Alembic and differ between
    environments, the same reason migration 006 discovered views at
    runtime.
  * Index, constraint, trigger, trigger-function and sequence names on
    the renamed tables are renamed by the same vocabulary, so that
    \\d listing_snapshots shows no property names. Names are read from
    the catalog, not hardcoded, because production indexes predate the
    012 baseline and may not match it.
  * Queue and schedule payloads that are still to run carry the old
    keys. The image task's "property_id" and the cleanup step toggle
    "property_scrapes" are renamed in pending and claimed tasks, in
    scheduled_tasks and in task_chains, so nothing queued before the
    deploy fails after it. Finished tasks are history and keep theirs.
  * get_properties_by_town(TEXT), defined only in the analytics view
    files, is a PL/pgSQL function whose body names columns as text and
    would fail at call time. It is dropped, as migration 006 did. Re-run
    db/create_properties_view.sql and then db/create_context_views.sql
    after this migration to recreate it on the new names.

Stored data that merely mentions the old names is left alone: MinIO
object keys (properties/<id>/<n>.jpg), Rightmove URLs and historical
JSON.

The whole revision runs in Alembic's single transaction, so it applies
completely or not at all. downgrade() reverses every step.
"""
from alembic import op
from sqlalchemy import text


# revision identifiers, used by Alembic.
revision = '019'
down_revision = '018'
branch_labels = None
depends_on = None


# (old, new) in the order they are applied on upgrade.
TABLE_RENAMES = [
    ('properties', 'listing_snapshots'),
    ('property_state', 'listing_state'),
    ('property_scrapes', 'listing_scrapes'),
]

# (table after rename, old column, new column)
COLUMN_RENAMES = [
    ('listing_snapshots', 'property_id', 'listing_id'),
    ('listing_state', 'property_id', 'listing_id'),
    ('listing_scrapes', 'property_id', 'listing_id'),
    ('user_notifications', 'property_snapshot_id', 'listing_snapshot_id'),
]

# View output columns renamed wherever they occur.
VIEW_COLUMN_RENAMES = [
    ('property_id', 'listing_id'),
    ('property_snapshot_id', 'listing_snapshot_id'),
]

VIEW_RENAMES = [('v_property_latest', 'v_listing_latest')]

# Tables whose index, constraint, trigger and sequence names are renamed.
NAMED_OBJECT_TABLES = ['listing_snapshots', 'listing_state', 'listing_scrapes', 'user_notifications']

# Substring replacements for object names, applied in order. Each pair is
# unambiguous in both directions, so the downgrade is the same list
# reversed. Names that do not fit the pattern are listed exactly.
NAME_SUBSTITUTIONS = [
    ('property_snapshot_id', 'listing_snapshot_id'),
    ('property_scrapes', 'listing_scrapes'),
    ('property_state', 'listing_state'),
    ('properties', 'listing_snapshots'),
    ('property_id', 'listing_id'),
    ('property_time', 'listing_time'),
]
NAME_EXACT = {'idx_user_notifications_property': 'idx_user_notifications_listing_snapshot'}

FUNCTION_RENAMES = [('update_property_state_updated_at', 'update_listing_state_updated_at')]

# Top-level JSON keys renamed in payloads that have not run yet.
PAYLOAD_KEY_RENAMES = [('property_id', 'listing_id'), ('property_scrapes', 'listing_scrapes')]

# Literal text for COMMENT ON, which takes no bind parameters. No quotes inside.
V_LATEST_COMMENT_NEW = (
    "Latest snapshot row per listing_id. Lightweight, no joins - for use by "
    "hot-path operational queries; see latest_properties_with_full_location "
    "for the analytics variant."
)
V_LATEST_COMMENT_OLD = (
    "Latest snapshot row per property_id. Lightweight, no joins - for use by "
    "hot-path operational queries; see latest_properties_with_full_location "
    "for the analytics variant."
)


def _q(identifier: str) -> str:
    """Quote an identifier read from the catalog."""
    return '"' + identifier.replace('"', '""') + '"'


def _new_name(name: str) -> str:
    if name in NAME_EXACT:
        return NAME_EXACT[name]
    for old, new in NAME_SUBSTITUTIONS:
        name = name.replace(old, new)
    return name


def _old_name(name: str) -> str:
    reverse_exact = {new: old for old, new in NAME_EXACT.items()}
    if name in reverse_exact:
        return reverse_exact[name]
    for old, new in reversed(NAME_SUBSTITUTIONS):
        name = name.replace(new, old)
    return name


def _object_names(conn, tables):
    """Constraints, plain indexes, triggers and owned sequences of the tables.

    Indexes that back a constraint are left out: renaming the constraint
    renames its index.
    """
    constraints = conn.execute(text("""
        SELECT c.relname AS table_name, con.conname AS name
        FROM pg_constraint con
        JOIN pg_class c ON c.oid = con.conrelid
        WHERE c.relnamespace = 'public'::regnamespace AND c.relname = ANY(:tables)
    """), {'tables': tables}).fetchall()
    indexes = conn.execute(text("""
        SELECT ic.relname AS name
        FROM pg_index i
        JOIN pg_class ic ON ic.oid = i.indexrelid
        JOIN pg_class tc ON tc.oid = i.indrelid
        WHERE tc.relnamespace = 'public'::regnamespace AND tc.relname = ANY(:tables)
          AND NOT EXISTS (SELECT 1 FROM pg_constraint con WHERE con.conindid = i.indexrelid)
    """), {'tables': tables}).fetchall()
    triggers = conn.execute(text("""
        SELECT c.relname AS table_name, t.tgname AS name
        FROM pg_trigger t
        JOIN pg_class c ON c.oid = t.tgrelid
        WHERE c.relnamespace = 'public'::regnamespace AND c.relname = ANY(:tables)
          AND NOT t.tgisinternal
    """), {'tables': tables}).fetchall()
    sequences = conn.execute(text("""
        SELECT s.relname AS name
        FROM pg_depend d
        JOIN pg_class s ON s.oid = d.objid AND s.relkind = 'S'
        JOIN pg_class t ON t.oid = d.refobjid
        WHERE d.deptype IN ('a', 'i')
          AND t.relnamespace = 'public'::regnamespace AND t.relname = ANY(:tables)
    """), {'tables': tables}).fetchall()
    return constraints, indexes, triggers, sequences


def _rename_objects(conn, tables, rename) -> int:
    constraints, indexes, triggers, sequences = _object_names(conn, tables)
    count = 0
    for row in constraints:
        if rename(row.name) != row.name:
            op.execute(text(f"ALTER TABLE {_q(row.table_name)} RENAME CONSTRAINT "
                            f"{_q(row.name)} TO {_q(rename(row.name))}"))
            count += 1
    for row in indexes:
        if rename(row.name) != row.name:
            op.execute(text(f"ALTER INDEX {_q(row.name)} RENAME TO {_q(rename(row.name))}"))
            count += 1
    for row in triggers:
        if rename(row.name) != row.name:
            op.execute(text(f"ALTER TRIGGER {_q(row.name)} ON {_q(row.table_name)} "
                            f"RENAME TO {_q(rename(row.name))}"))
            count += 1
    for row in sequences:
        if rename(row.name) != row.name:
            op.execute(text(f"ALTER SEQUENCE {_q(row.name)} RENAME TO {_q(rename(row.name))}"))
            count += 1
    return count


def _rename_view_columns(conn, pairs) -> int:
    count = 0
    for old, new in pairs:
        views = conn.execute(text("""
            SELECT c.relname
            FROM pg_attribute a
            JOIN pg_class c ON c.oid = a.attrelid
            WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('v', 'm')
              AND a.attname = :old AND NOT a.attisdropped
            ORDER BY c.relname
        """), {'old': old}).scalars().all()
        for view in views:
            op.execute(text(f"ALTER TABLE {_q(view)} RENAME COLUMN {_q(old)} TO {_q(new)}"))
            count += 1
    return count


def _rename_payload_keys(pairs) -> None:
    """Rename top-level keys in payloads that have not run yet."""
    targets = [
        ("task_queue", "task_payload", "status IN ('pending', 'claimed')"),
        ("scheduled_tasks", "task_payload", "TRUE"),
        ("scheduled_tasks", "next_task_payload", "TRUE"),
        ("task_chains", "next_task_payload", "TRUE"),
    ]
    for table, column, where in targets:
        for old, new in pairs:
            op.execute(text(f"""
                UPDATE {table}
                   SET {column} = ({column} - '{old}') || jsonb_build_object('{new}', {column} -> '{old}')
                 WHERE {where}
                   AND jsonb_typeof({column}) = 'object'
                   AND {column} ? '{old}'
            """))


def _rename_function(conn, old: str, new: str) -> None:
    exists = conn.execute(text(
        "SELECT 1 FROM pg_proc WHERE proname = :name AND pronamespace = 'public'::regnamespace"
    ), {'name': old}).scalar()
    if exists:
        op.execute(text(f"ALTER FUNCTION {_q(old)}() RENAME TO {_q(new)}"))


def upgrade() -> None:
    conn = op.get_bind()

    for old, new in TABLE_RENAMES:
        op.execute(text(f"ALTER TABLE {_q(old)} RENAME TO {_q(new)}"))
    for table, old, new in COLUMN_RENAMES:
        op.execute(text(f"ALTER TABLE {_q(table)} RENAME COLUMN {_q(old)} TO {_q(new)}"))
    print("[019] Renamed 3 tables and 4 columns")

    for old, new in VIEW_RENAMES:
        op.execute(text(f"ALTER VIEW IF EXISTS {_q(old)} RENAME TO {_q(new)}"))
    renamed_view_columns = _rename_view_columns(conn, VIEW_COLUMN_RENAMES)
    op.execute(text(f"COMMENT ON VIEW v_listing_latest IS '{V_LATEST_COMMENT_NEW}'"))
    print(f"[019] Renamed v_property_latest and {renamed_view_columns} view column(s)")

    renamed_objects = _rename_objects(conn, NAMED_OBJECT_TABLES, _new_name)
    for old, new in FUNCTION_RENAMES:
        _rename_function(conn, old, new)
    print(f"[019] Renamed {renamed_objects} index, constraint, trigger and sequence name(s)")

    _rename_payload_keys(PAYLOAD_KEY_RENAMES)

    op.execute(text("DROP FUNCTION IF EXISTS get_properties_by_town(TEXT)"))
    print("[019] Dropped get_properties_by_town(TEXT). Re-run db/create_properties_view.sql "
          "and db/create_context_views.sql to recreate it on the new names.")


def downgrade() -> None:
    conn = op.get_bind()

    op.execute(text("DROP FUNCTION IF EXISTS get_properties_by_town(TEXT)"))

    _rename_payload_keys([(new, old) for old, new in PAYLOAD_KEY_RENAMES])

    for old, new in FUNCTION_RENAMES:
        _rename_function(conn, new, old)
    _rename_objects(conn, NAMED_OBJECT_TABLES, _old_name)

    op.execute(text(f"COMMENT ON VIEW v_listing_latest IS '{V_LATEST_COMMENT_OLD}'"))
    _rename_view_columns(conn, [(new, old) for old, new in VIEW_COLUMN_RENAMES])
    for old, new in VIEW_RENAMES:
        op.execute(text(f"ALTER VIEW IF EXISTS {_q(new)} RENAME TO {_q(old)}"))

    for table, old, new in COLUMN_RENAMES:
        op.execute(text(f"ALTER TABLE {_q(table)} RENAME COLUMN {_q(new)} TO {_q(old)}"))
    for old, new in reversed(TABLE_RENAMES):
        op.execute(text(f"ALTER TABLE {_q(new)} RENAME TO {_q(old)}"))
    print("[019] Restored the property vocabulary. Re-run db/create_properties_view.sql "
          "and db/create_context_views.sql from before 019 to recreate get_properties_by_town.")
