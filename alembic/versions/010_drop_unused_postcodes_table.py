"""Drop unused postcodes table and its dead writer

Revision ID: 010
Revises: 009
Create Date: 2026-06-25

Last of the three vestigial lookup tables (counties/towns/postcodes)
that pre-date the hierarchical `places` table. This one is even cleaner
than counties/towns: `get_or_create_postcode` is defined in
`db/database.py` but has zero callers outside the docs - the codebase
already routes through `get_or_create_place(postcode, 'postcode', ...)`
which writes to the `places` table with place_type='postcode'.

The accompanying code commit deletes:
  - `db/database.py::get_or_create_postcode` (the dead method)
  - the `CREATE TABLE IF NOT EXISTS postcodes` block in init_schema()
"""
from alembic import op
from sqlalchemy import text


# revision identifiers, used by Alembic.
revision = '010'
down_revision = '009'
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()

    # Same defensive check as 008 / 009: refuse to drop if any FK has
    # been added since this migration was written.
    fk_count = conn.execute(text("""
        SELECT COUNT(*)
        FROM information_schema.table_constraints tc
        JOIN information_schema.constraint_column_usage ccu
          ON tc.constraint_name = ccu.constraint_name
        WHERE tc.constraint_type = 'FOREIGN KEY'
          AND ccu.table_name = 'postcodes'
    """)).scalar()

    if fk_count and fk_count > 0:
        raise RuntimeError(
            f"postcodes table has {fk_count} foreign-key reference(s) - "
            "investigate before re-running this migration"
        )

    op.execute(text("DROP TABLE IF EXISTS postcodes"))
    print("[010] Dropped unused postcodes table")


def downgrade() -> None:
    op.execute(text("""
        CREATE TABLE IF NOT EXISTS postcodes (
            id SERIAL PRIMARY KEY,
            postcode VARCHAR(20) UNIQUE NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """))
    print("[010] Re-created postcodes table (empty; original data is lost)")
