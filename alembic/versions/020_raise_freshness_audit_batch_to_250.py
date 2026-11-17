"""Raise the freshness audit batch to 250 listings

Revision ID: 020
Revises: 019
Create Date: 2026-11-17

The daily freshness audit checked the 100 oldest completed listings.
Phase 1 does not refresh last_checked_at for a listing whose search card
is unchanged, so much of each batch went on listings still visible in
search, and listings that had dropped out of search waited long for a
check. Now that the audit reads price and status again (FR-2.17), the
batch goes up to 250. Concurrency stays at 10 requests in flight: the
run takes longer, it does not hit Rightmove harder.

The scheduler copies task_payload into the queue each time the schedule
fires, so updating the scheduled_tasks row is enough. Only batch_size
changes; other payload keys are kept.
"""
from alembic import op
from sqlalchemy import text


# revision identifiers, used by Alembic.
revision = '020'
down_revision = '019'
branch_labels = None
depends_on = None


SCHEDULE_NAME = 'freshness_audit_08:00'


def _set_batch_size(size: int, old_size: int) -> None:
    conn = op.get_bind()
    result = conn.execute(text("""
        UPDATE scheduled_tasks
           SET task_payload = jsonb_set(
                   COALESCE(task_payload, '{}'::jsonb),
                   '{batch_size}',
                   to_jsonb(CAST(:size AS integer))
               ),
               description = REPLACE(description, :old_text, :new_text)
         WHERE name = :name
    """), {
        "name": SCHEDULE_NAME,
        "size": size,
        "old_text": f"on the {old_size} oldest",
        "new_text": f"on the {size} oldest",
    })
    if result.rowcount:
        print(f"[020] '{SCHEDULE_NAME}' batch_size set to {size}")
    else:
        print(f"[020] scheduled_tasks row '{SCHEDULE_NAME}' not found - skipping")


def upgrade() -> None:
    _set_batch_size(250, old_size=100)


def downgrade() -> None:
    _set_batch_size(100, old_size=250)
