"""Add ON DELETE CASCADE to task_chains.parent_task_id

Revision ID: 004
Revises: 003
Create Date: 2026-06-14

The nightly cleanup (workers/task_handlers.py::cleanup_handler) tried to
purge old task_queue rows and was blocked by orphaned task_chains rows
still pointing at them via the parent_task_id FK (no ON DELETE clause →
NO ACTION → DELETE blocked).

task_chains is a one-shot follow-up owned by its parent task: scheduler
handle_task_completion() (workers/scheduler.py) deletes the chain row when
the parent finishes, but tasks that crash mid-flight leak the chain row
and then sit as a permanent block on every cleanup pass.

Switching the FK to ON DELETE CASCADE lets the cleanup proceed and lines
up with the row's true ownership semantics — the chain has no meaning
without its parent.
"""
from alembic import op
from sqlalchemy import text


# revision identifiers, used by Alembic.
revision = '004'
down_revision = '003'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(text("""
        ALTER TABLE task_chains
        DROP CONSTRAINT IF EXISTS task_chains_parent_task_id_fkey
    """))
    op.execute(text("""
        ALTER TABLE task_chains
        ADD CONSTRAINT task_chains_parent_task_id_fkey
        FOREIGN KEY (parent_task_id)
        REFERENCES task_queue(id)
        ON DELETE CASCADE
    """))
    print("[004] task_chains.parent_task_id FK now ON DELETE CASCADE")


def downgrade() -> None:
    op.execute(text("""
        ALTER TABLE task_chains
        DROP CONSTRAINT IF EXISTS task_chains_parent_task_id_fkey
    """))
    op.execute(text("""
        ALTER TABLE task_chains
        ADD CONSTRAINT task_chains_parent_task_id_fkey
        FOREIGN KEY (parent_task_id)
        REFERENCES task_queue(id)
    """))
    print("[004] task_chains.parent_task_id FK restored to NO ACTION")
