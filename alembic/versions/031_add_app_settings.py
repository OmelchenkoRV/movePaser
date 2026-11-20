"""Add app_settings: the cross-cutting tunables, one row per changed setting

Revision ID: 031
Revises: 030
Create Date: 2026-11-20

FR-10.4: the tunables that no single task owns (the photo-match
thresholds, the white-canvas share, the frequency limit, the location
tolerances, the flag phrases and the push look-back) can be changed
through the API without a deploy.

    key          group.name: photo.white_canvas_share
    value        the value, as JSON
    description  what it is, copied from the code when the row is written
    updated_at   when the row was last written

The table starts empty. The defaults stay in the code (db/app_settings.py),
a missing row means the default, and resetting a setting deletes its row.
The value is checked when it is read, not here, so a row written by hand
that the code refuses is ignored with a warning and the default applies.

Secrets and connection settings stay in the environment, and the settings
of one task stay in its scheduled_tasks.task_payload (FR-10.5).
"""
from alembic import op


# revision identifiers, used by Alembic.
revision = '031'
down_revision = '030'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE app_settings (
            key          text PRIMARY KEY CHECK (key ~ '^[a-z][a-z_]*\\.[a-z][a-z_]*$'),
            value        jsonb NOT NULL,
            description  text NOT NULL,
            updated_at   timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("COMMENT ON TABLE app_settings IS "
               "'Cross-cutting tunables (FR-10.4). A missing row means the default in db/app_settings.py.'")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS app_settings")
