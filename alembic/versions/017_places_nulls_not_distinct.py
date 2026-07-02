"""Normalize places uniqueness with UNIQUE NULLS NOT DISTINCT

Revision ID: 017
Revises: 016
Create Date: 2026-07-02

The baseline constraint UNIQUE(name, place_type, parent_id) treats NULLs
as distinct (default PostgreSQL semantics), so two concurrent inserts of
('Essex', 'county', NULL) both succeed - the constraint never fires for
county rows, which always have parent_id IS NULL. Both application
writers papered over this differently:

  - db/database.py used ON CONFLICT (name, place_type,
    COALESCE(parent_id, -1)) against the expression index codified in
    Alembic 016;
  - workers/geocoding/repositories.py did find-then-insert, leaving a
    TOCTOU window.

PostgreSQL 15 supports UNIQUE NULLS NOT DISTINCT, which closes the hole
directly. This migration:

  1. Drops the old NULLS-DISTINCT unique constraint (found by
     definition, not by name - prod may have created it under a
     different auto-generated name).
  2. Adds places_name_type_parent_key UNIQUE NULLS NOT DISTINCT
     (name, place_type, parent_id).
  3. Drops the now-redundant COALESCE expression index (either
     uq_places_name_type_parent from 016 or a hand-created equivalent
     such as prod's places_composite_unique) - the new constraint
     enforces strictly the same rule.

The partial postcode index (unique on (name, place_type) WHERE
place_type = 'postcode') is intentionally KEPT: postcodes stay globally
unique across parents, which the per-parent constraint cannot express.

Companion code change (same commit): db/database.py get_or_create_place
non-postcode branch now targets ON CONFLICT (name, place_type,
parent_id) - no COALESCE trick - and both branches collapse to a single
INSERT ... DO UPDATE ... RETURNING round-trip. Deploy runs migrations
before restarting workers, so the old COALESCE query never runs against
the post-017 schema.

No dedup pre-step is needed: the 016 expression index (or its prod
equivalent) already enforces exactly the semantics the new constraint
requires, so no violating rows can exist. A guard query verifies this
and aborts if the assumption is somehow wrong.
"""
from alembic import op
from sqlalchemy import text


# revision identifiers, used by Alembic.
revision = '017'
down_revision = '016'
branch_labels = None
depends_on = None


NEW_CONSTRAINT = 'places_name_type_parent_key'
# Recreated on downgrade; 016's name, matching its definition
EXPRESSION_INDEX = 'uq_places_name_type_parent'


def _find_plain_unique_constraint(conn):
    """Find the NULLS-DISTINCT unique constraint on
    (name, place_type, parent_id), whatever its name."""
    rows = conn.execute(text(
        "SELECT conname, pg_get_constraintdef(oid) AS condef "
        "FROM pg_constraint "
        "WHERE conrelid = 'places'::regclass AND contype = 'u'"
    )).fetchall()
    for conname, condef in rows:
        normalized = ' '.join(condef.lower().split())
        if ('(name, place_type, parent_id)' in normalized
                and 'nulls not distinct' not in normalized):
            return conname
    return None


def _find_expression_indexes(conn):
    """Find all unique indexes on the COALESCE(parent_id, ...) expression,
    whatever their names (016-created or hand-created)."""
    rows = conn.execute(text(
        "SELECT indexname, indexdef FROM pg_indexes "
        "WHERE tablename = 'places'"
    )).fetchall()
    matches = []
    for indexname, indexdef in rows:
        normalized = ' '.join(indexdef.lower().split())
        if 'unique' in normalized and 'coalesce(parent_id' in normalized:
            matches.append(indexname)
    return matches


def upgrade() -> None:
    conn = op.get_bind()

    version_num = int(conn.execute(text("SHOW server_version_num")).scalar())
    if version_num < 150000:
        raise RuntimeError(
            f"[017] UNIQUE NULLS NOT DISTINCT requires PostgreSQL 15+ "
            f"(server_version_num={version_num})"
        )

    # Guard: 016 (or the prod expression index) guarantees no rows
    # violate NULLS-NOT-DISTINCT semantics. Verify before swapping.
    dirty = conn.execute(text(
        "SELECT count(*) FROM ("
        "  SELECT 1 FROM places "
        "  GROUP BY name, place_type, COALESCE(parent_id, -1) "
        "  HAVING count(*) > 1"
        ") d"
    )).scalar()
    if dirty:
        raise RuntimeError(
            f"[017] Found {dirty} duplicate place groups under "
            f"NULLS NOT DISTINCT semantics - run Alembic 016's dedup "
            f"(or inspect places manually) before this migration."
        )

    old_constraint = _find_plain_unique_constraint(conn)
    if old_constraint:
        conn.execute(text(
            f"ALTER TABLE places DROP CONSTRAINT {old_constraint}"
        ))
        print(f"[017] Dropped old constraint {old_constraint}")
    else:
        print("[017] No old NULLS-DISTINCT unique constraint found - skipping drop")

    conn.execute(text(
        f"ALTER TABLE places ADD CONSTRAINT {NEW_CONSTRAINT} "
        f"UNIQUE NULLS NOT DISTINCT (name, place_type, parent_id)"
    ))
    print(f"[017] Added {NEW_CONSTRAINT} (UNIQUE NULLS NOT DISTINCT)")

    for indexname in _find_expression_indexes(conn):
        conn.execute(text(f"DROP INDEX IF EXISTS {indexname}"))
        print(f"[017] Dropped redundant expression index {indexname}")


def downgrade() -> None:
    conn = op.get_bind()

    # Restore the pre-017 shape: expression index back (the old
    # db/database.py COALESCE query depends on it), plain constraint back.
    conn.execute(text(
        f"CREATE UNIQUE INDEX IF NOT EXISTS {EXPRESSION_INDEX} "
        f"ON places (name, place_type, COALESCE(parent_id, -1))"
    ))
    conn.execute(text(
        f"ALTER TABLE places DROP CONSTRAINT IF EXISTS {NEW_CONSTRAINT}"
    ))
    conn.execute(text(
        "ALTER TABLE places ADD CONSTRAINT places_name_place_type_parent_id_key "
        "UNIQUE (name, place_type, parent_id)"
    ))
    print(f"[017] Restored plain UNIQUE constraint and {EXPRESSION_INDEX}")
