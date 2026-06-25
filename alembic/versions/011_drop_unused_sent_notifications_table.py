"""Drop unused sent_notifications table

Revision ID: 011
Revises: 010
Create Date: 2026-06-25

`sent_notifications` was the original per-user notification audit table
(key: user_id + property_id + template). It was superseded by
`user_notifications` (key: user_id + property_snapshot_id), which is
what every actual code path now reads and writes. Nothing INSERTs into
sent_notifications anywhere in the application; the only SQL the
application runs against it is a periodic DELETE inside the cleanup
handler, which has been pointlessly purging an empty table.

The accompanying code commit removes:
  - the 'sent_notifications' entry in workers/task_handlers.py::RETENTION
  - the matching step in _CLEANUP_STEPS
  - the CREATE TABLE + 7 CREATE INDEX blocks in db/database.py::init_schema
  - the trailing mention in init_schema's success log message
  - the README bullet that listed it as one of the cleanup targets
"""
from alembic import op
from sqlalchemy import text


# revision identifiers, used by Alembic.
revision = '011'
down_revision = '010'
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()

    fk_count = conn.execute(text("""
        SELECT COUNT(*)
        FROM information_schema.table_constraints tc
        JOIN information_schema.constraint_column_usage ccu
          ON tc.constraint_name = ccu.constraint_name
        WHERE tc.constraint_type = 'FOREIGN KEY'
          AND ccu.table_name = 'sent_notifications'
    """)).scalar()

    if fk_count and fk_count > 0:
        raise RuntimeError(
            f"sent_notifications table has {fk_count} foreign-key reference(s) - "
            "investigate before re-running this migration"
        )

    op.execute(text("DROP TABLE IF EXISTS sent_notifications CASCADE"))
    print("[011] Dropped unused sent_notifications table")


def downgrade() -> None:
    op.execute(text("""
        CREATE TABLE IF NOT EXISTS sent_notifications (
            user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            property_id TEXT NOT NULL,
            template TEXT NOT NULL,
            trigger_event_id UUID,
            sent_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            delivery_status TEXT DEFAULT 'sent'
                CHECK (delivery_status IN ('sent', 'delivered', 'failed', 'bounced')),
            delivery_metadata JSONB,
            content JSONB,
            PRIMARY KEY (user_id, property_id, template)
        )
    """))
    print("[011] Re-created sent_notifications table (empty; original data is lost)")
