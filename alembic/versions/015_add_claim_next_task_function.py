"""Add claim_next_task PG function (atomic task-queue claim)

Revision ID: 015
Revises: 014
Create Date: 2026-06-30

The atomic "claim the next pending task of type X for worker W"
operation was a CTE living inline in workers/postgres_worker.py:

    UPDATE task_queue
    SET status = 'claimed', claimed_by = $1, claimed_at = now()
    WHERE id = (
        SELECT id FROM task_queue
        WHERE task_type = $2
          AND status = 'pending'
          AND scheduled_for <= now()
        ORDER BY priority DESC, created_at ASC
        LIMIT 1
        FOR UPDATE SKIP LOCKED
    )
    RETURNING ...

That SQL is the *single contract* between every worker and the queue:
get it wrong (lose FOR UPDATE SKIP LOCKED, lose the priority/created_at
order, forget the scheduled_for gate) and the whole queue's correctness
goes with it. Lifting it into a PG function does three things:

  1. The contract lives in one place (the migration), not in whatever
     Python file happens to call into the queue. Future callers
     (admin scripts, debugging from psql/DataGrip, alternative worker
     implementations) all go through the same atomic primitive.
  2. The query plan is cached server-side instead of re-prepared per
     connection on first use.
  3. It's introspectable from ops: `\df claim_next_task` in psql shows
     the contract; `SELECT * FROM claim_next_task('admin-debug',
     'scraper')` lets you manually drain a stuck queue.

The function returns a TABLE matching the columns the worker currently
reads from the RETURNING clause - id, task_type, task_payload,
retry_count, max_retries. Anything else the worker needs (claimed_at,
claimed_by, status) is set as a side-effect of the UPDATE and isn't
something callers consume from the return.

CREATE OR REPLACE so this is idempotent. The function depends only on
the task_queue table (created in Alembic 012), so on fresh DBs it
applies cleanly after the baseline.
"""
from alembic import op
from sqlalchemy import text


# revision identifiers, used by Alembic.
revision = '015'
down_revision = '014'
branch_labels = None
depends_on = None


_CREATE_FUNCTION = r"""
CREATE OR REPLACE FUNCTION claim_next_task(
    p_worker_id TEXT,
    p_task_type TEXT
)
RETURNS TABLE (
    id BIGINT,
    task_type TEXT,
    task_payload JSONB,
    retry_count INTEGER,
    max_retries INTEGER
)
LANGUAGE sql
AS $$
    UPDATE task_queue
    SET status = 'claimed',
        claimed_by = p_worker_id,
        claimed_at = now()
    WHERE id = (
        SELECT id FROM task_queue
        WHERE task_type = p_task_type
          AND status = 'pending'
          AND scheduled_for <= now()
        ORDER BY priority DESC, created_at ASC
        LIMIT 1
        FOR UPDATE SKIP LOCKED
    )
    RETURNING id, task_type, task_payload, retry_count, max_retries;
$$
"""


_COMMENT = (
    "COMMENT ON FUNCTION claim_next_task(TEXT, TEXT) IS "
    "'Atomic task-queue claim. Selects the highest-priority pending task "
    "for the given task_type whose scheduled_for has elapsed, locks it "
    "with FOR UPDATE SKIP LOCKED, flips it to claimed, and returns the "
    "row to the caller. Returns an empty set if no task is available. "
    "Sole authoritative definition of what claim means - all workers and "
    "ops scripts must go through this function.'"
)


def upgrade() -> None:
    op.execute(text(_CREATE_FUNCTION))
    op.execute(text(_COMMENT))
    print("[015] Created claim_next_task function")


def downgrade() -> None:
    op.execute(text("DROP FUNCTION IF EXISTS claim_next_task(TEXT, TEXT)"))
    print("[015] Dropped claim_next_task function")
