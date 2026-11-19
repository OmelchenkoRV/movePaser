"""Raise the freshness audit batch to 1,500 listings, 5 requests at a time

Revision ID: 028
Revises: 027
Create Date: 2026-11-19

On 19 Nov 2026 the audit's pool (completed listings not stored as OFF THE
MARKET) held 1,249 listings. At 250 a day each was checked about every
five days, the oldest after eleven, so a listing removed by its agent
could show as available for over a week; that day's batch found 26
removals in 250. A batch of 1,500 checks the whole pool every day, with
room for it to grow.

Six times the requests at the same pace would be a two-minute burst of
about eleven a second, so concurrency goes from 10 to 5: the run takes
about five minutes and asks Rightmove half as fast as before.

As in revision 020, the scheduler copies task_payload into the queue each
time the schedule fires, so updating the scheduled_tasks row is enough.
Other payload keys are kept.
"""
from alembic import op
from sqlalchemy import text


# revision identifiers, used by Alembic.
revision = '028'
down_revision = '027'
branch_labels = None
depends_on = None


SCHEDULE_NAME = 'freshness_audit_08:00'


def _set(size: int, concurrency: int, old_size: int) -> None:
    result = op.get_bind().execute(text("""
        UPDATE scheduled_tasks
           SET task_payload = COALESCE(task_payload, '{}'::jsonb)
                              || jsonb_build_object('batch_size', CAST(:size AS integer),
                                                    'concurrency', CAST(:concurrency AS integer)),
               description = REPLACE(description, :old_text, :new_text)
         WHERE name = :name
    """), {
        "name": SCHEDULE_NAME,
        "size": size,
        "concurrency": concurrency,
        "old_text": f"on the {old_size} oldest",
        "new_text": f"on the {size} oldest",
    })
    if result.rowcount:
        print(f"[028] '{SCHEDULE_NAME}': batch_size {size}, concurrency {concurrency}")
    else:
        print(f"[028] scheduled_tasks row '{SCHEDULE_NAME}' not found - skipping")


def upgrade() -> None:
    _set(1500, 5, old_size=250)


def downgrade() -> None:
    _set(250, 10, old_size=1500)
