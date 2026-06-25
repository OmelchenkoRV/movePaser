"""Consolidated baseline: the full current schema, idempotent

Revision ID: 012
Revises: 011
Create Date: 2026-06-25

THIS migration is the new source of truth for the schema. It captures
the entire post-011 state in one place: every CREATE TABLE / INDEX /
FUNCTION / TRIGGER, plus seed `scheduled_tasks` rows. All statements
use IF NOT EXISTS / OR REPLACE / ON CONFLICT DO NOTHING so the
migration is safe to run on BOTH:

  * production (already at 011) - everything exists, the whole
    migration is effectively a no-op
  * fresh databases (CI, dev) - creates the entire schema from
    scratch, used by db/init_test_db.py instead of the deleted
    db/database.py::init_schema()

This replaces the dual source of truth that previously lived in
init_schema() (Python CREATE statements) AND the standalone
db/migrate_*.sql files (creating task_queue, task_chains,
user_notifications, email_batches, scheduled_tasks etc.).

NB: views (latest_properties_with_full_location, properties_summary*)
are intentionally NOT included here - they live in
db/create_properties_view.sql and db/create_context_views.sql and
are applied separately when the analytics views are needed. The
core OLTP schema does not depend on them.
"""
from alembic import op
from sqlalchemy import text


# revision identifiers, used by Alembic.
revision = '012'
down_revision = '011'
branch_labels = None
depends_on = None


# ---------------------------------------------------------------------------
# Core lookup + properties domain
# ---------------------------------------------------------------------------

_CORE_SCHEMA = r"""
-- Lookup tables (kept narrow on purpose; integer FKs from properties)
CREATE TABLE IF NOT EXISTS offer_types (
    id SERIAL PRIMARY KEY,
    name VARCHAR(100) UNIQUE NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS property_types (
    id SERIAL PRIMARY KEY,
    name VARCHAR(100) UNIQUE NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS statuses (
    id SERIAL PRIMARY KEY,
    name VARCHAR(200) UNIQUE NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS tenure_types (
    id SERIAL PRIMARY KEY,
    name VARCHAR(50) UNIQUE NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Hierarchical place table (county -> town -> locality -> postcode).
-- The check constraint from Alembic 001 and the trigger from 002 are
-- baked in here so a fresh-DB run gets them in one go.
CREATE TABLE IF NOT EXISTS places (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    place_type TEXT NOT NULL CHECK (
        place_type IN ('county', 'town', 'locality', 'postcode')
    ),
    parent_id INTEGER REFERENCES places(id) ON DELETE CASCADE,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(name, place_type, parent_id),
    CONSTRAINT check_town_has_parent CHECK (
        place_type = 'county' OR
        (place_type != 'county' AND parent_id IS NOT NULL)
    )
);

CREATE INDEX IF NOT EXISTS idx_places_parent_id ON places(parent_id);
CREATE INDEX IF NOT EXISTS idx_places_type      ON places(place_type);
CREATE INDEX IF NOT EXISTS idx_places_name      ON places(name);

CREATE TABLE IF NOT EXISTS addresses (
    id SERIAL PRIMARY KEY,
    building TEXT,
    place_id INTEGER REFERENCES places(id),
    display_address TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(building, place_id)
);

CREATE INDEX IF NOT EXISTS idx_addresses_place_id ON addresses(place_id);

-- Property snapshot table. property_id width is VARCHAR(50) (set by
-- Alembic 006). The legacy unused columns address_line1 / locality /
-- full_address are kept for backward compatibility - they were defined
-- in the old init_schema and may be referenced by views.
CREATE TABLE IF NOT EXISTS properties (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    property_id VARCHAR(50) NOT NULL,
    offer_type_id INTEGER REFERENCES offer_types(id),
    property_type_id INTEGER REFERENCES property_types(id),
    status_id INTEGER REFERENCES statuses(id),
    address_id INTEGER REFERENCES addresses(id),
    url TEXT NOT NULL,
    price BIGINT,
    address_line1 TEXT,
    locality VARCHAR(100),
    full_address TEXT,
    latitude DECIMAL(10, 7),
    longitude DECIMAL(10, 7),
    bedrooms VARCHAR(20),
    bathrooms VARCHAR(20),
    description TEXT,
    added_on VARCHAR(20),
    reduced_on VARCHAR(20),
    size INTEGER,
    tenure_id INTEGER REFERENCES tenure_types(id),
    council_tax_band VARCHAR(10),
    minio_images JSONB,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_properties_property_id      ON properties(property_id);
CREATE INDEX IF NOT EXISTS idx_properties_created_at       ON properties(created_at);
CREATE INDEX IF NOT EXISTS idx_properties_coordinates      ON properties(latitude, longitude);
CREATE INDEX IF NOT EXISTS idx_properties_address_id       ON properties(address_id);
CREATE INDEX IF NOT EXISTS idx_properties_property_type_id ON properties(property_type_id);
CREATE INDEX IF NOT EXISTS idx_properties_status_id        ON properties(status_id);
CREATE INDEX IF NOT EXISTS idx_property_types_name         ON property_types(name);
CREATE INDEX IF NOT EXISTS idx_statuses_name               ON statuses(name);
"""


# ---------------------------------------------------------------------------
# Scrape state machine + audit
# ---------------------------------------------------------------------------

_SCRAPE_STATE_SCHEMA = r"""
CREATE TABLE IF NOT EXISTS property_state (
    property_id TEXT PRIMARY KEY,
    scrape_status TEXT NOT NULL DEFAULT 'idle'
        CHECK (scrape_status IN ('idle', 'pending', 'completed', 'failed')),
    url TEXT,
    last_checked_at TIMESTAMPTZ,
    retry_count INTEGER NOT NULL DEFAULT 0 CHECK (retry_count >= 0),
    last_error TEXT,
    scrape_hash TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_property_state_recheck
    ON property_state(last_checked_at NULLS FIRST, retry_count)
    WHERE scrape_status IN ('idle', 'failed') AND retry_count < 5;

CREATE INDEX IF NOT EXISTS idx_property_state_scrape_status
    ON property_state(scrape_status);

CREATE INDEX IF NOT EXISTS idx_property_state_crash_recovery
    ON property_state(last_checked_at)
    WHERE scrape_status = 'pending';

CREATE INDEX IF NOT EXISTS idx_property_state_url
    ON property_state(url)
    WHERE url IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_property_state_hash
    ON property_state(scrape_hash)
    WHERE scrape_hash IS NOT NULL;

CREATE TABLE IF NOT EXISTS property_scrapes (
    id BIGSERIAL PRIMARY KEY,
    property_id TEXT NOT NULL,
    scrape_hash TEXT,
    scraped_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    scrape_status TEXT DEFAULT 'success'
        CHECK (scrape_status IN ('success', 'partial', 'failed')),
    error_message TEXT
);

CREATE INDEX IF NOT EXISTS idx_property_scrapes_property_id
    ON property_scrapes(property_id);

CREATE INDEX IF NOT EXISTS idx_property_scrapes_property_time
    ON property_scrapes(property_id, scraped_at DESC);

CREATE INDEX IF NOT EXISTS idx_property_scrapes_hash
    ON property_scrapes(scrape_hash)
    WHERE scrape_hash IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_property_scrapes_scraped_at
    ON property_scrapes(scraped_at DESC);

CREATE INDEX IF NOT EXISTS idx_property_scrapes_failed
    ON property_scrapes(scraped_at DESC)
    WHERE scrape_status = 'failed';

CREATE TABLE IF NOT EXISTS processed_events (
    event_id UUID PRIMARY KEY,
    event_type TEXT NOT NULL,
    worker_name TEXT NOT NULL,
    processed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    event_payload JSONB,
    processing_status TEXT DEFAULT 'success'
        CHECK (processing_status IN ('success', 'failed', 'partial')),
    duration_ms INTEGER CHECK (duration_ms >= 0),
    error_message TEXT
);

CREATE INDEX IF NOT EXISTS idx_processed_events_type
    ON processed_events(event_type);
CREATE INDEX IF NOT EXISTS idx_processed_events_worker
    ON processed_events(worker_name);
CREATE INDEX IF NOT EXISTS idx_processed_events_processed_at
    ON processed_events(processed_at DESC);
CREATE INDEX IF NOT EXISTS idx_processed_events_type_time
    ON processed_events(event_type, processed_at DESC);
CREATE INDEX IF NOT EXISTS idx_processed_events_failed
    ON processed_events(processed_at DESC)
    WHERE processing_status = 'failed';
"""


# ---------------------------------------------------------------------------
# Users + email/notification tables
# ---------------------------------------------------------------------------

_USERS_AND_NOTIFICATIONS_SCHEMA = r"""
CREATE TABLE IF NOT EXISTS users (
    id BIGSERIAL PRIMARY KEY,
    email TEXT NOT NULL UNIQUE,
    password_hash TEXT,
    name TEXT,
    is_active BOOLEAN NOT NULL DEFAULT true,
    is_verified BOOLEAN NOT NULL DEFAULT false,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_login_at TIMESTAMPTZ,
    role TEXT DEFAULT 'user'
        CHECK (role IN ('user', 'admin', 'moderator')),
    preferences JSONB DEFAULT '{}'::jsonb,
    deactivated_at TIMESTAMPTZ,
    send_notification BOOLEAN NOT NULL DEFAULT true
);

CREATE INDEX IF NOT EXISTS idx_users_email_lower ON users(LOWER(email));
CREATE INDEX IF NOT EXISTS idx_users_is_active   ON users(is_active) WHERE is_active = true;
CREATE INDEX IF NOT EXISTS idx_users_role        ON users(role);
CREATE INDEX IF NOT EXISTS idx_users_created_at  ON users(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_users_active_role ON users(role, created_at DESC)
    WHERE is_active = true;

-- email_batches stores email HTML once per batch. Multiple
-- user_notifications can point at the same batch (one email covering
-- many properties). The FK is ON DELETE SET NULL so cleanup of old
-- batches doesn't break the per-user audit row.
CREATE TABLE IF NOT EXISTS email_batches (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    sent_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    subject TEXT,
    html_content TEXT,
    snapshot_count INTEGER,
    delivery_status TEXT DEFAULT 'sent'
        CHECK (delivery_status IN ('sent', 'delivered', 'failed', 'bounced'))
);

CREATE INDEX IF NOT EXISTS idx_email_batches_user_sent_at
    ON email_batches(user_id, sent_at DESC);
CREATE INDEX IF NOT EXISTS idx_email_batches_sent_at
    ON email_batches(sent_at DESC);

CREATE TABLE IF NOT EXISTS user_notifications (
    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    property_snapshot_id UUID NOT NULL REFERENCES properties(id) ON DELETE CASCADE,
    sent_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    delivery_status TEXT DEFAULT 'sent'
        CHECK (delivery_status IN ('sent', 'delivered', 'failed', 'bounced')),
    notification_content JSONB,
    email_batch_id UUID REFERENCES email_batches(id) ON DELETE SET NULL,
    PRIMARY KEY (user_id, property_snapshot_id)
);

CREATE INDEX IF NOT EXISTS idx_user_notifications_user_sent_at
    ON user_notifications(user_id, sent_at DESC);
CREATE INDEX IF NOT EXISTS idx_user_notifications_sent_at
    ON user_notifications(sent_at DESC);
CREATE INDEX IF NOT EXISTS idx_user_notifications_failed
    ON user_notifications(delivery_status)
    WHERE delivery_status = 'failed';
CREATE INDEX IF NOT EXISTS idx_user_notifications_property
    ON user_notifications(property_snapshot_id);
CREATE INDEX IF NOT EXISTS idx_user_notifications_batch
    ON user_notifications(email_batch_id);
"""


# ---------------------------------------------------------------------------
# Task queue + scheduler
# ---------------------------------------------------------------------------

_TASKS_AND_SCHEDULER_SCHEMA = r"""
CREATE TABLE IF NOT EXISTS task_queue (
    id BIGSERIAL PRIMARY KEY,
    task_type TEXT NOT NULL,
    task_payload JSONB NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'claimed', 'completed', 'failed')),
    priority INTEGER DEFAULT 0,
    scheduled_for TIMESTAMPTZ DEFAULT now(),
    expires_at TIMESTAMPTZ,
    retry_count INTEGER DEFAULT 0,
    max_retries INTEGER DEFAULT 3,
    claimed_by TEXT,
    claimed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    error_message TEXT
);

CREATE INDEX IF NOT EXISTS idx_task_queue_pending
    ON task_queue(task_type, priority DESC, created_at ASC)
    WHERE status = 'pending';
CREATE INDEX IF NOT EXISTS idx_task_queue_status
    ON task_queue(status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_task_queue_claimed
    ON task_queue(claimed_by, claimed_at DESC)
    WHERE status = 'claimed';
CREATE INDEX IF NOT EXISTS idx_task_queue_scheduled
    ON task_queue(scheduled_for)
    WHERE status = 'pending';
CREATE INDEX IF NOT EXISTS idx_task_queue_expired
    ON task_queue(expires_at)
    WHERE expires_at IS NOT NULL AND status IN ('pending', 'claimed');

CREATE TABLE IF NOT EXISTS scheduled_tasks (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    description TEXT,
    task_type TEXT NOT NULL,
    task_payload JSONB DEFAULT '{}',
    schedule_type TEXT NOT NULL CHECK (schedule_type IN ('cron', 'interval')),
    cron_minute TEXT,
    cron_hour TEXT,
    cron_day TEXT,
    cron_month TEXT,
    cron_weekday TEXT,
    interval_seconds INTEGER,
    next_task_type TEXT,
    next_task_payload JSONB,
    priority INTEGER DEFAULT 0,
    max_retries INTEGER DEFAULT 3,
    enabled BOOLEAN DEFAULT true,
    last_run_at TIMESTAMPTZ,
    next_run_at TIMESTAMPTZ,
    run_count INTEGER DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_scheduled_tasks_next_run
    ON scheduled_tasks(next_run_at)
    WHERE enabled = true AND next_run_at IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_scheduled_tasks_type
    ON scheduled_tasks(task_type, enabled);

-- task_chains.parent_task_id is ON DELETE CASCADE (Alembic 004) so leaked
-- chain rows from crashed tasks don't permanently block the cleanup.
CREATE TABLE IF NOT EXISTS task_chains (
    id SERIAL PRIMARY KEY,
    parent_task_id BIGINT NOT NULL REFERENCES task_queue(id) ON DELETE CASCADE,
    next_task_type TEXT NOT NULL,
    next_task_payload JSONB DEFAULT '{}',
    priority INTEGER DEFAULT 0,
    max_retries INTEGER DEFAULT 3,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_task_chains_parent ON task_chains(parent_task_id);
"""


# ---------------------------------------------------------------------------
# Triggers & functions
# ---------------------------------------------------------------------------

_FUNCTIONS_AND_TRIGGERS = r"""
-- property_state updated_at maintenance
CREATE OR REPLACE FUNCTION update_property_state_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trigger_property_state_updated_at ON property_state;
CREATE TRIGGER trigger_property_state_updated_at
    BEFORE UPDATE ON property_state
    FOR EACH ROW
    EXECUTE FUNCTION update_property_state_updated_at();

-- users updated_at maintenance
CREATE OR REPLACE FUNCTION update_users_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trigger_users_updated_at ON users;
CREATE TRIGGER trigger_users_updated_at
    BEFORE UPDATE ON users
    FOR EACH ROW
    EXECUTE FUNCTION update_users_updated_at();

-- places parent-check trigger (Alembic 002). Belt-and-braces alongside
-- the CHECK constraint above - the trigger gives a clearer error
-- message that the application layer catches gracefully.
CREATE OR REPLACE FUNCTION places_check_parent_before_insert()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF NEW.place_type = 'county' THEN
        RETURN NEW;
    END IF;
    IF NEW.parent_id IS NULL THEN
        RAISE EXCEPTION
            'Cannot insert % "%" without a parent_id. '
            'Provide a valid parent before inserting non-county places.',
            NEW.place_type, NEW.name
        USING ERRCODE = 'check_violation',
              CONSTRAINT = 'check_town_has_parent';
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_places_check_parent ON places;
CREATE TRIGGER trg_places_check_parent
    BEFORE INSERT OR UPDATE ON places
    FOR EACH ROW
    EXECUTE FUNCTION places_check_parent_before_insert();

-- scheduled_tasks updated_at maintenance
CREATE OR REPLACE FUNCTION update_scheduled_tasks_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trigger_update_scheduled_tasks_updated_at ON scheduled_tasks;
CREATE TRIGGER trigger_update_scheduled_tasks_updated_at
    BEFORE UPDATE ON scheduled_tasks
    FOR EACH ROW
    EXECUTE FUNCTION update_scheduled_tasks_updated_at();

-- Next-run calculator for cron-style schedules. From migrate_add_scheduler.sql.
CREATE OR REPLACE FUNCTION calculate_next_cron_run(
    p_cron_minute TEXT,
    p_cron_hour TEXT,
    p_cron_day TEXT,
    p_cron_month TEXT,
    p_cron_weekday TEXT,
    p_from_time TIMESTAMPTZ DEFAULT now()
)
RETURNS TIMESTAMPTZ AS $$
DECLARE
    v_next_run TIMESTAMPTZ;
    v_minute INTEGER;
    v_hour INTEGER;
    v_attempt INTEGER := 0;
    v_max_attempts INTEGER := 1000;
BEGIN
    v_next_run := date_trunc('minute', p_from_time) + interval '1 minute';
    WHILE v_attempt < v_max_attempts LOOP
        v_minute := EXTRACT(MINUTE FROM v_next_run)::INTEGER;
        v_hour := EXTRACT(HOUR FROM v_next_run)::INTEGER;
        IF (p_cron_minute = '*' OR p_cron_minute::INTEGER = v_minute)
           AND (p_cron_hour = '*' OR p_cron_hour::INTEGER = v_hour)
           AND (p_cron_day = '*' OR p_cron_day::INTEGER = EXTRACT(DAY FROM v_next_run)::INTEGER)
           AND (p_cron_month = '*' OR p_cron_month::INTEGER = EXTRACT(MONTH FROM v_next_run)::INTEGER)
           AND (p_cron_weekday = '*' OR p_cron_weekday::INTEGER = EXTRACT(DOW FROM v_next_run)::INTEGER)
        THEN
            RETURN v_next_run;
        END IF;
        v_next_run := v_next_run + interval '1 minute';
        v_attempt := v_attempt + 1;
    END LOOP;
    RETURN date_trunc('day', p_from_time) + interval '1 day' +
           (p_cron_hour::INTEGER || ' hours')::INTERVAL +
           (p_cron_minute::INTEGER || ' minutes')::INTERVAL;
END;
$$ LANGUAGE plpgsql;

-- Updates next_run_at after a scheduled task fires.
CREATE OR REPLACE FUNCTION update_next_run_time(p_schedule_id INTEGER)
RETURNS VOID AS $$
DECLARE
    v_schedule RECORD;
    v_next_run TIMESTAMPTZ;
BEGIN
    SELECT * INTO v_schedule FROM scheduled_tasks WHERE id = p_schedule_id;
    IF NOT FOUND OR NOT v_schedule.enabled THEN
        RETURN;
    END IF;
    IF v_schedule.schedule_type = 'cron' THEN
        v_next_run := calculate_next_cron_run(
            v_schedule.cron_minute, v_schedule.cron_hour,
            v_schedule.cron_day, v_schedule.cron_month, v_schedule.cron_weekday,
            COALESCE(v_schedule.last_run_at, now())
        );
    ELSIF v_schedule.schedule_type = 'interval' THEN
        v_next_run := COALESCE(v_schedule.last_run_at, now()) +
                      (v_schedule.interval_seconds || ' seconds')::INTERVAL;
    END IF;
    UPDATE scheduled_tasks
    SET next_run_at = v_next_run,
        run_count = run_count + 1,
        last_run_at = now()
    WHERE id = p_schedule_id;
END;
$$ LANGUAGE plpgsql;

-- LISTEN/NOTIFY trigger: emits 'task_<type>' notifications when a new
-- pending task is enqueued, so subscribed workers claim immediately.
CREATE OR REPLACE FUNCTION notify_task_inserted()
RETURNS TRIGGER AS $$
BEGIN
    PERFORM pg_notify('task_' || NEW.task_type, NEW.id::text);
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trigger_notify_task ON task_queue;
CREATE TRIGGER trigger_notify_task
    AFTER INSERT ON task_queue
    FOR EACH ROW
    WHEN (NEW.status = 'pending' AND NEW.scheduled_for <= now())
    EXECUTE FUNCTION notify_task_inserted();
"""


# ---------------------------------------------------------------------------
# Seed: the scheduled_tasks rows that 003 / 005 installed.
# ---------------------------------------------------------------------------

_SCHEDULED_TASKS_SEED = r"""
INSERT INTO scheduled_tasks (
    name, description, task_type, task_payload,
    schedule_type, cron_minute, cron_hour, cron_day, cron_month, cron_weekday,
    next_task_type, next_task_payload, priority, enabled
)
VALUES (
    'daily_scraper_14:00',
    'Run scraper daily at 14:00, then geocoding, then email notification',
    'scraper', '{}'::jsonb,
    'cron', '0', '14', '*', '*', '*',
    'geocoding', '{}'::jsonb,
    5, true
) ON CONFLICT (name) DO NOTHING;

INSERT INTO scheduled_tasks (
    name, description, task_type, task_payload,
    schedule_type, cron_minute, cron_hour, cron_day, cron_month, cron_weekday,
    priority, enabled
)
VALUES (
    'nightly_cleanup_03:00',
    'Nightly housekeeping: purge old task_queue, property_scrapes, '
    'processed_events, user_notifications and email_batches rows per '
    'workers/task_handlers.py RETENTION policy.',
    'cleanup', '{}'::jsonb,
    'cron', '0', '3', '*', '*', '*',
    0, true
) ON CONFLICT (name) DO NOTHING;

INSERT INTO scheduled_tasks (
    name, description, task_type, task_payload,
    schedule_type, cron_minute, cron_hour, cron_day, cron_month, cron_weekday,
    priority, enabled
)
VALUES (
    'freshness_audit_08:00',
    'Daily lightweight HTTP-only freshness check on the 100 oldest '
    'completed properties. Re-queues any showing a removal banner or '
    'price/status drift so Phase 2 confirms with Playwright.',
    'freshness_audit', '{"batch_size": 100, "concurrency": 10}'::jsonb,
    'cron', '0', '8', '*', '*', '*',
    0, true
) ON CONFLICT (name) DO NOTHING;

-- Initialise next_run_at for any newly-inserted schedules.
UPDATE scheduled_tasks
SET next_run_at = calculate_next_cron_run(
    cron_minute, cron_hour, cron_day, cron_month, cron_weekday, now()
)
WHERE schedule_type = 'cron'
  AND enabled = true
  AND next_run_at IS NULL;
"""


def _split_statements(sql: str) -> list[str]:
    """Split a multi-statement SQL string into individual statements.

    asyncpg's prepared-statement protocol rejects multi-statement SQL,
    so we can't pass a whole block to `conn.execute(text(...))` - each
    CREATE / INSERT must go through SQLAlchemy as its own statement.

    Handles `$$ ... $$` dollar-quoted function bodies correctly: a `;`
    inside a function body must NOT split the statement. Tracks an
    in-body flag by counting `$$` occurrences per line (every odd
    count toggles the flag). We don't use named-tag dollar quotes
    ($tag$ ... $tag$) anywhere in this migration, so the simple `$$`
    tracker is sufficient.

    Comments (-- lines) inside a multi-line statement are preserved.
    """
    statements: list[str] = []
    buffer: list[str] = []
    in_function_body = False

    for line in sql.split('\n'):
        # Toggle for each pair of $$; an odd count on a single line
        # flips the in-body state.
        if line.count('$$') % 2 == 1:
            in_function_body = not in_function_body

        buffer.append(line)

        # Statement ends only when we see a trailing ';' AND we're not
        # currently inside a $$ ... $$ function body.
        if not in_function_body and line.rstrip().endswith(';'):
            stmt = '\n'.join(buffer).strip()
            if stmt:
                statements.append(stmt)
            buffer = []

    # Trailing content with no closing semicolon (shouldn't happen for
    # us, but harmless to handle).
    trailing = '\n'.join(buffer).strip()
    if trailing:
        statements.append(trailing)

    return statements


def upgrade() -> None:
    conn = op.get_bind()
    for block_name, sql in (
        ('core', _CORE_SCHEMA),
        ('scrape_state', _SCRAPE_STATE_SCHEMA),
        ('users_and_notifications', _USERS_AND_NOTIFICATIONS_SCHEMA),
        ('tasks_and_scheduler', _TASKS_AND_SCHEDULER_SCHEMA),
        ('functions_and_triggers', _FUNCTIONS_AND_TRIGGERS),
        ('scheduled_tasks_seed', _SCHEDULED_TASKS_SEED),
    ):
        statements = _split_statements(sql)
        for stmt in statements:
            conn.execute(text(stmt))
        print(f"[012] applied {block_name} block ({len(statements)} statements)")


def downgrade() -> None:
    """Downgrade is intentionally a no-op.

    This migration is the schema baseline. Reverting it would mean
    dropping the entire database, which downgrade-by-one doesn't imply.
    Anyone genuinely wanting to wipe should DROP the database and start
    fresh rather than rely on Alembic downgrade.
    """
    print("[012] downgrade is a no-op (this migration is the schema baseline)")
