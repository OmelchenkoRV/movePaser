"""Drop unused towns table and its dead writer

Revision ID: 009
Revises: 008
Create Date: 2026-06-25

Same shape as the counties cleanup in revision 008: the `towns` table is
a vestige from before the hierarchical `places` table replaced it. No FK
references it; no view or function reads from it; the only caller
(`insert_property` line 1163) writes to it and lands the returned id in
a local variable that's logged but never used by any subsequent SQL.

The real "town" rows live in `places` with place_type='town', built by
`get_or_create_hierarchical_place` from the town NAME (not the towns.id).
Dropping the table and its writer leaves the hierarchical pipeline
untouched.

The accompanying code commit removes `db/database.py::get_or_create_town`
and the dead call site in `insert_property` (which also lets the now-
unused `town_id` local variable go away).
"""
from alembic import op
from sqlalchemy import text


# revision identifiers, used by Alembic.
revision = '009'
down_revision = '008'
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()

    # Same defensive check as migration 008: refuse to drop if any FK has
    # been added since this migration was written.
    fk_count = conn.execute(text("""
        SELECT COUNT(*)
        FROM information_schema.table_constraints tc
        JOIN information_schema.constraint_column_usage ccu
          ON tc.constraint_name = ccu.constraint_name
        WHERE tc.constraint_type = 'FOREIGN KEY'
          AND ccu.table_name = 'towns'
    """)).scalar()

    if fk_count and fk_count > 0:
        raise RuntimeError(
            f"towns table has {fk_count} foreign-key reference(s) - "
            "investigate before re-running this migration"
        )

    op.execute(text("DROP TABLE IF EXISTS towns"))
    print("[009] Dropped unused towns table")


def downgrade() -> None:
    op.execute(text("""
        CREATE TABLE IF NOT EXISTS towns (
            id SERIAL PRIMARY KEY,
            name VARCHAR(100) UNIQUE NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """))
    print("[009] Re-created towns table (empty; original data is lost)")
