"""Drop unused counties table and its dead writer

Revision ID: 008
Revises: 007
Create Date: 2026-06-25

The `counties` table is a vestige from before the hierarchical `places`
table replaced it. No FK references it; no view or function reads from
it; the only caller (`insert_property` line 1203) fire-and-forgets
`get_or_create_county()` and discards the return value, so removing both
is a pure cleanup.

The data the application actually uses lives in `places` rows with
place_type='county', built by `get_or_create_hierarchical_place` and
consumed by `latest_properties_with_full_location` etc.

This migration only drops the table. The accompanying code commit
deletes `db/database.py::get_or_create_county` and its single caller
in `insert_property`. Order doesn't matter for correctness - the
function only writes to the table; nothing reads from its return value
- so the migration can run before or after the code lands.
"""
from alembic import op
from sqlalchemy import text


# revision identifiers, used by Alembic.
revision = '008'
down_revision = '007'
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()

    # Defensive check: refuse to drop if any FK has crept in since this
    # migration was written. Catches the case where someone added a
    # counties.id reference between the audit and the deploy.
    fk_count = conn.execute(text("""
        SELECT COUNT(*)
        FROM information_schema.table_constraints tc
        JOIN information_schema.constraint_column_usage ccu
          ON tc.constraint_name = ccu.constraint_name
        WHERE tc.constraint_type = 'FOREIGN KEY'
          AND ccu.table_name = 'counties'
    """)).scalar()

    if fk_count and fk_count > 0:
        raise RuntimeError(
            f"counties table has {fk_count} foreign-key reference(s) - "
            "investigate before re-running this migration"
        )

    op.execute(text("DROP TABLE IF EXISTS counties"))
    print("[008] Dropped unused counties table")


def downgrade() -> None:
    op.execute(text("""
        CREATE TABLE IF NOT EXISTS counties (
            id SERIAL PRIMARY KEY,
            name VARCHAR(100) UNIQUE NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """))
    print("[008] Re-created counties table (empty; original data is lost)")
