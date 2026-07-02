"""Codify the unique indexes that places ON CONFLICT clauses require

Revision ID: 016
Revises: 015
Create Date: 2026-07-02

db/database.py get_or_create_place() runs two INSERTs whose ON CONFLICT
targets are NOT satisfiable by anything the migrations create:

    -- postcode branch (db/database.py)
    ON CONFLICT (name, place_type) WHERE place_type = 'postcode'
        -> needs a partial UNIQUE index on (name, place_type)
           WHERE place_type = 'postcode'

    -- non-postcode branch (db/database.py)
    ON CONFLICT (name, place_type, COALESCE(parent_id, -1))
        -> needs an expression UNIQUE index on
           (name, place_type, COALESCE(parent_id, -1))

The baseline (Alembic 012) only creates UNIQUE(name, place_type,
parent_id). On a database built purely from `alembic upgrade head`,
both statements fail at runtime with 42P10 ("there is no unique or
exclusion constraint matching the ON CONFLICT specification").
Production survives because 012 used CREATE TABLE IF NOT EXISTS, so a
pre-Alembic database keeps whatever hand-created indexes it already
had. This migration ends that drift by making the indexes part of the
migrated schema.

Defensive behaviour:
  1. If an EQUIVALENT unique index already exists under any name
     (the presumed production state), creation is skipped - we do not
     stack a duplicate index on top of it.
  2. Before creating each index, duplicate rows that would violate it
     are merged (keeper = lowest id). The merge is recursive: child
     places that would collide under the keeper are merged into the
     keeper's matching child, addresses that would collide on
     UNIQUE(building, place_id) are merged by repointing
     properties.address_id. FK map (Alembic 012): places.parent_id
     (self, ON DELETE CASCADE), addresses.place_id, properties.address_id.
     On healthy databases (prod with indexes, or fresh/empty) this is
     a no-op.

Side effect worth knowing: with the expression index in place, the
geocoding path's plain `ON CONFLICT (name, place_type, parent_id)`
(workers/geocoding/repositories.py) can no longer silently create
duplicate NULL-parent counties in a race - the second insert now
raises instead, and _insert_place's existing fetch-fallback resolves
it to the surviving row.
"""
from alembic import op
from sqlalchemy import text


# revision identifiers, used by Alembic.
revision = '016'
down_revision = '015'
branch_labels = None
depends_on = None


POSTCODE_INDEX = 'uq_places_postcode_name'
EXPRESSION_INDEX = 'uq_places_name_type_parent'

_MAX_DEDUP_PASSES = 10


def _find_equivalent_index(conn, required_fragments):
    """Return the name of an existing UNIQUE index on places whose
    definition contains all required fragments, or None."""
    rows = conn.execute(text(
        "SELECT indexname, indexdef FROM pg_indexes "
        "WHERE tablename = 'places'"
    )).fetchall()
    for indexname, indexdef in rows:
        normalized = ' '.join(indexdef.lower().split())
        if 'unique' not in normalized:
            continue
        if all(fragment in normalized for fragment in required_fragments):
            return indexname
    return None


def _merge_place(conn, dup_id, keeper_id):
    """Merge place `dup_id` into `keeper_id`, recursively resolving
    child and address collisions so no unique constraint is violated."""
    children = conn.execute(text(
        "SELECT id, name, place_type FROM places WHERE parent_id = :dup"
    ), {"dup": dup_id}).fetchall()

    for child_id, child_name, child_type in children:
        match = conn.execute(text(
            "SELECT id FROM places "
            "WHERE parent_id = :keeper AND name = :name AND place_type = :type"
        ), {"keeper": keeper_id, "name": child_name, "type": child_type}).scalar()
        if match:
            _merge_place(conn, child_id, match)
        else:
            conn.execute(text(
                "UPDATE places SET parent_id = :keeper WHERE id = :child"
            ), {"keeper": keeper_id, "child": child_id})

    addresses = conn.execute(text(
        "SELECT id, building FROM addresses WHERE place_id = :dup"
    ), {"dup": dup_id}).fetchall()

    for addr_id, building in addresses:
        match = None
        if building is not None:
            # UNIQUE(building, place_id): only non-NULL buildings collide
            match = conn.execute(text(
                "SELECT id FROM addresses "
                "WHERE place_id = :keeper AND building = :building"
            ), {"keeper": keeper_id, "building": building}).scalar()
        if match:
            conn.execute(text(
                "UPDATE properties SET address_id = :target "
                "WHERE address_id = :dup_addr"
            ), {"target": match, "dup_addr": addr_id})
            conn.execute(text(
                "DELETE FROM addresses WHERE id = :dup_addr"
            ), {"dup_addr": addr_id})
        else:
            conn.execute(text(
                "UPDATE addresses SET place_id = :keeper WHERE id = :addr"
            ), {"keeper": keeper_id, "addr": addr_id})

    conn.execute(text("DELETE FROM places WHERE id = :dup"), {"dup": dup_id})
    print(f"[016] Merged duplicate place {dup_id} into {keeper_id}")


def _dedup_pass(conn):
    """Run one merge pass. Returns the number of rows merged."""
    merged = 0

    # Groups that would violate the expression index:
    # same (name, place_type, COALESCE(parent_id, -1))
    general_groups = conn.execute(text(
        "SELECT array_agg(id ORDER BY id) AS ids "
        "FROM places "
        "GROUP BY name, place_type, COALESCE(parent_id, -1) "
        "HAVING count(*) > 1"
    )).fetchall()

    for (ids,) in general_groups:
        keeper = ids[0]
        for dup in ids[1:]:
            _merge_place(conn, dup, keeper)
            merged += 1

    # Groups that would violate the partial postcode index:
    # same name across different parents
    postcode_groups = conn.execute(text(
        "SELECT array_agg(id ORDER BY id) AS ids "
        "FROM places "
        "WHERE place_type = 'postcode' "
        "GROUP BY name "
        "HAVING count(*) > 1"
    )).fetchall()

    for (ids,) in postcode_groups:
        keeper = ids[0]
        for dup in ids[1:]:
            _merge_place(conn, dup, keeper)
            merged += 1

    return merged


def upgrade() -> None:
    conn = op.get_bind()

    # Data repair: merge rows that would block the unique indexes.
    # Merging can cascade (children repointed under a keeper may
    # themselves become duplicates), so loop until clean.
    for pass_no in range(1, _MAX_DEDUP_PASSES + 1):
        merged = _dedup_pass(conn)
        if merged == 0:
            if pass_no == 1:
                print("[016] No duplicate places found - data already clean")
            break
        print(f"[016] Dedup pass {pass_no}: merged {merged} duplicate places")
    else:
        raise RuntimeError(
            f"[016] Places still contain duplicates after "
            f"{_MAX_DEDUP_PASSES} merge passes - aborting before index "
            f"creation. Inspect the places table manually."
        )

    # Partial unique index for the postcode ON CONFLICT branch
    existing = _find_equivalent_index(
        conn, ['(name, place_type)', 'where', "'postcode'"]
    )
    if existing:
        print(f"[016] Equivalent postcode index already exists "
              f"({existing}) - skipping {POSTCODE_INDEX}")
    else:
        conn.execute(text(
            f"CREATE UNIQUE INDEX {POSTCODE_INDEX} "
            f"ON places (name, place_type) "
            f"WHERE place_type = 'postcode'"
        ))
        print(f"[016] Created {POSTCODE_INDEX}")

    # Expression unique index for the non-postcode ON CONFLICT branch
    existing = _find_equivalent_index(conn, ['coalesce(parent_id'])
    if existing:
        print(f"[016] Equivalent expression index already exists "
              f"({existing}) - skipping {EXPRESSION_INDEX}")
    else:
        conn.execute(text(
            f"CREATE UNIQUE INDEX {EXPRESSION_INDEX} "
            f"ON places (name, place_type, COALESCE(parent_id, -1))"
        ))
        print(f"[016] Created {EXPRESSION_INDEX}")


def downgrade() -> None:
    # Only drop indexes this migration created (by name). Hand-created
    # equivalents under other names are left alone, and the duplicate
    # merge is intentionally not reversible.
    op.execute(text(f"DROP INDEX IF EXISTS {POSTCODE_INDEX}"))
    op.execute(text(f"DROP INDEX IF EXISTS {EXPRESSION_INDEX}"))
    print(f"[016] Dropped {POSTCODE_INDEX} and {EXPRESSION_INDEX} "
          f"(if they existed)")
