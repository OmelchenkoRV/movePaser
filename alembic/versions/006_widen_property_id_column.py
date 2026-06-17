"""Widen properties.property_id from VARCHAR(15) to VARCHAR(50)

Revision ID: 006
Revises: 005
Create Date: 2026-06-17

`db/database.py` has declared `property_id VARCHAR(50)` for a long time,
but production was found to be `VARCHAR(15)` - a drift introduced by an
earlier untracked migration. The documented schema is the source of truth
for new test fixtures and future code; bringing prod into line removes
a footgun (an Alembic test inserting a `VARCHAR(15)`-overflowing fixture
silently rolls back on prod but passes locally).

The drift only affects the `properties` snapshot table. `property_state`
and `property_scrapes` already use `TEXT`, so they are unaffected.

Cost: Postgres records the new type-cap immediately; the table is not
rewritten. Effectively instant on the production volume size.

Downgrade: re-narrowing requires that every existing value fits in 15
characters. The downgrade will fail fast if any row violates that, which
is the intended safety - we'd rather refuse than truncate user data.
"""
from alembic import op
from sqlalchemy import text


# revision identifiers, used by Alembic.
revision = '006'
down_revision = '005'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(text("""
        ALTER TABLE properties
        ALTER COLUMN property_id TYPE VARCHAR(50)
    """))
    print("[006] properties.property_id widened to VARCHAR(50)")


def downgrade() -> None:
    conn = op.get_bind()

    # Refuse to narrow if any row would be truncated. The check happens
    # before the ALTER so an offending row gives a clear error message
    # instead of a generic StringDataRightTruncation.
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

    op.execute(text("""
        ALTER TABLE properties
        ALTER COLUMN property_id TYPE VARCHAR(15)
    """))
    print("[006] properties.property_id narrowed back to VARCHAR(15)")
