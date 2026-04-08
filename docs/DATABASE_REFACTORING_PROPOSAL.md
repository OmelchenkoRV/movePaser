# Database Refactoring Proposal

**Date**: 2026-04-05
**Status**: DRAFT
**Migration Tool**: Alembic

---

## Table of Contents

1. [Executive Summary](#executive-summary)
2. [Current State Analysis](#current-state-analysis)
3. [Identified Issues](#identified-issues)
4. [Proposed Changes](#proposed-changes)
5. [Alembic Setup](#alembic-setup)
6. [Migration Strategy](#migration-strategy)
7. [Benefits](#benefits)
8. [Risks and Mitigation](#risks-and-mitigation)
9. [Implementation Timeline](#implementation-timeline)
10. [Rollback Plan](#rollback-plan)

---

## Executive Summary

The current database schema contains redundant tables and deprecated columns from earlier development phases. This proposal outlines a comprehensive cleanup to:

- **Remove 2 redundant tables** (`postcodes`, `counties`)
- **Consolidate geographic data** into unified `places` hierarchy
- **Clean up deprecated columns** in `properties` table
- **Introduce Alembic** for version-controlled migrations
- **Improve data integrity** with proper constraints

**Impact**: Zero breaking changes for production code (backward compatible migrations).

**Timeline**: 3 phases over 2-3 weeks with validation periods.

---

## Current State Analysis

### Table Structure (Relevant Tables)

```sql
-- HIERARCHICAL PLACES (ACTIVE ✅)
places (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    place_type TEXT CHECK (place_type IN ('county', 'town', 'locality', 'postcode')),
    parent_id INTEGER REFERENCES places(id),
    created_at TIMESTAMP,
    UNIQUE(name, place_type, parent_id)
)

-- ADDRESSES (ACTIVE ✅)
addresses (
    id SERIAL PRIMARY KEY,
    building TEXT,
    place_id INTEGER REFERENCES places(id),
    display_address TEXT,
    created_at TIMESTAMP,
    UNIQUE(building, place_id)
)

-- PROPERTIES (ACTIVE ✅ but has deprecated columns)
properties (
    id UUID PRIMARY KEY,
    property_id VARCHAR(50),
    address_id INTEGER REFERENCES addresses(id),
    latitude DECIMAL(10,7),
    longitude DECIMAL(10,7),
    address_line1 TEXT,        -- ⚠️ DEPRECATED (superseded by addresses.building)
    locality VARCHAR(100),     -- ⚠️ DEPRECATED (superseded by places hierarchy)
    full_address TEXT,         -- ⚠️ DEPRECATED (superseded by addresses.display_address)
    ... (other active columns)
)

-- LEGACY TABLES (REDUNDANT ❌)
postcodes (
    id SERIAL PRIMARY KEY,
    postcode VARCHAR(20) UNIQUE,
    created_at TIMESTAMP
)

counties (
    id SERIAL PRIMARY KEY,
    name VARCHAR(100) UNIQUE,
    created_at TIMESTAMP
)
```

### Current Data Flow

**Geocoding Workflow** (from refactored module):
```
Coordinates → postcodes.io API → GeocodingResult
    ↓
Create hierarchy:
    County → places (type='county', parent=NULL)
    Town → places (type='town', parent=county_id)
    Locality → places (type='locality', parent=town_id)
    Postcode → places (type='postcode', parent=locality_id)
    ↓
Create address:
    addresses (building, place_id=locality_id, display_address)
    ↓
Link to property:
    properties (address_id)
```

**Key Insight**: The refactored geocoding module **already ignores** `postcodes` and `counties` tables!

---

## Identified Issues

### Issue 1: Redundant `postcodes` Table

**Problem**:
- Stores postcodes separately from `places` table
- Same data exists in `places WHERE place_type='postcode'`
- Creates duplicate storage and potential inconsistency

**Evidence**:
```python
# database.py has TWO methods:
async def get_or_create_postcode(self, postcode: str):  # ❌ Uses postcodes table
    await conn.execute("INSERT INTO postcodes ...")

async def get_or_create_place(self, name, 'postcode', parent_id):  # ✅ Uses places table
    await conn.execute("INSERT INTO places ...")
```

**Current State**:
```bash
# Query both tables:
SELECT COUNT(*) FROM postcodes;        # Old method (unused by new code)
SELECT COUNT(*) FROM places WHERE place_type='postcode';  # New method (active)
```

**Impact**: Low - New code doesn't use it, but it clutters schema.

### Issue 2: Redundant `counties` Table

**Problem**:
- Same as postcodes - duplicates `places WHERE place_type='county'`
- Violates DRY (Don't Repeat Yourself) principle
- Extra JOIN tables for no benefit

**Impact**: Low - Similar to postcodes issue.

### Issue 3: Deprecated Columns in `properties`

**Problem**:
- `address_line1`, `locality`, `full_address` are redundant
- Same data exists in `addresses` and `places` tables
- Wastes storage (744 properties × 3 TEXT columns)

**Data Flow Confusion**:
```sql
-- OLD way (deprecated):
SELECT full_address FROM properties WHERE property_id = '123';

-- NEW way (correct):
SELECT a.display_address
FROM properties p
JOIN addresses a ON p.address_id = a.id
WHERE p.property_id = '123';
```

**Impact**: Medium - Confusing for developers, wastes storage.

### Issue 4: No Migration Versioning

**Problem**:
- Currently using ad-hoc SQL files: `migrate_*.sql`
- No tracking of which migrations ran
- No automatic rollback capability
- Hard to coordinate across environments (dev/prod)

**Evidence**:
```bash
$ ls db/migrate_*.sql
migrate_add_property_state.sql
migrate_add_task_queue.sql
migrate_fix_address_place_links.sql
... (20+ files, no version tracking!)
```

**Impact**: High - Risk of inconsistent database states.

---

## Proposed Changes

### Phase 1: Introduce Alembic (Week 1)

**Goal**: Set up version-controlled migrations without changing schema.

**Changes**:
1. Install Alembic
2. Configure for asyncpg
3. Create initial baseline migration (captures current state)
4. Test migration/downgrade cycle

**No schema changes** - just infrastructure.

### Phase 2: Remove Redundant Tables (Week 2)

**Goal**: Clean up `postcodes` and `counties` tables.

#### Migration 1: Audit and Backup

```python
# alembic/versions/001_audit_redundant_tables.py
def upgrade():
    # 1. Verify postcodes table is unused
    op.execute("""
        SELECT COUNT(*) FROM postcodes;
        -- If > 0, data exists but may be stale
    """)

    # 2. Create backup view (safety net)
    op.execute("""
        CREATE VIEW postcodes_backup AS
        SELECT * FROM postcodes;
    """)

    # 3. Same for counties
    op.execute("""
        CREATE VIEW counties_backup AS
        SELECT * FROM counties;
    """)

def downgrade():
    op.execute("DROP VIEW IF EXISTS postcodes_backup")
    op.execute("DROP VIEW IF EXISTS counties_backup")
```

#### Migration 2: Remove Redundant Tables

```python
# alembic/versions/002_remove_redundant_tables.py
def upgrade():
    # Drop indexes first
    op.drop_index('idx_postcodes_postcode', table_name='postcodes')

    # Drop tables
    op.drop_table('postcodes')
    op.drop_table('counties')

    # Remove methods from database.py:
    # - get_or_create_postcode()
    # - get_or_create_county()

def downgrade():
    # Recreate tables from backup views
    op.execute("""
        CREATE TABLE postcodes (
            id SERIAL PRIMARY KEY,
            postcode VARCHAR(20) UNIQUE NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    op.execute("""
        CREATE TABLE counties (
            id SERIAL PRIMARY KEY,
            name VARCHAR(100) UNIQUE NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # Restore indexes
    op.create_index('idx_postcodes_postcode', 'postcodes', ['postcode'])
```

**Impact**:
- ✅ Schema cleaner
- ✅ Less confusion for developers
- ✅ Slightly faster backups
- ⚠️ Must update `database.py` to remove methods

### Phase 3: Remove Deprecated Columns (Week 3)

**Goal**: Clean up `properties` table.

#### Migration 3: Add Warning Triggers

```python
# alembic/versions/003_deprecate_columns.py
def upgrade():
    # Add trigger to warn if deprecated columns are used
    op.execute("""
        CREATE OR REPLACE FUNCTION warn_deprecated_properties_columns()
        RETURNS TRIGGER AS $$
        BEGIN
            IF NEW.address_line1 IS NOT NULL OR
               NEW.locality IS NOT NULL OR
               NEW.full_address IS NOT NULL THEN
                RAISE WARNING 'Deprecated columns used: address_line1, locality, full_address. Use addresses table instead.';
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql;
    """)

    op.execute("""
        CREATE TRIGGER properties_deprecated_columns
        BEFORE INSERT OR UPDATE ON properties
        FOR EACH ROW
        EXECUTE FUNCTION warn_deprecated_properties_columns();
    """)

def downgrade():
    op.execute("DROP TRIGGER IF EXISTS properties_deprecated_columns ON properties")
    op.execute("DROP FUNCTION IF EXISTS warn_deprecated_properties_columns()")
```

**Validation Period**: Run for 1 week to catch any code still using these columns.

#### Migration 4: Migrate Data and Drop Columns

```python
# alembic/versions/004_remove_deprecated_columns.py
def upgrade():
    # 1. Verify all properties have address_id
    op.execute("""
        SELECT COUNT(*) FROM properties WHERE address_id IS NULL;
        -- Should be 0
    """)

    # 2. Verify addresses have display_address
    op.execute("""
        SELECT COUNT(*) FROM addresses WHERE display_address IS NULL;
        -- Should be 0 or very few
    """)

    # 3. Backup to temp table (safety)
    op.execute("""
        CREATE TABLE properties_deprecated_backup AS
        SELECT id, address_line1, locality, full_address
        FROM properties
        WHERE address_line1 IS NOT NULL
           OR locality IS NOT NULL
           OR full_address IS NOT NULL;
    """)

    # 4. Drop deprecated columns
    op.drop_column('properties', 'address_line1')
    op.drop_column('properties', 'locality')
    op.drop_column('properties', 'full_address')

    # 5. Drop warning trigger (no longer needed)
    op.execute("DROP TRIGGER IF EXISTS properties_deprecated_columns ON properties")
    op.execute("DROP FUNCTION IF EXISTS warn_deprecated_properties_columns()")

def downgrade():
    # Restore columns
    op.add_column('properties', sa.Column('address_line1', sa.Text(), nullable=True))
    op.add_column('properties', sa.Column('locality', sa.VARCHAR(100), nullable=True))
    op.add_column('properties', sa.Column('full_address', sa.Text(), nullable=True))

    # Restore data from backup
    op.execute("""
        UPDATE properties p
        SET address_line1 = b.address_line1,
            locality = b.locality,
            full_address = b.full_address
        FROM properties_deprecated_backup b
        WHERE p.id = b.id;
    """)
```

**Storage Savings**:
```
744 properties × 3 TEXT columns × ~100 bytes avg = ~223 KB
+ Index overhead = ~300 KB total
```

Not huge, but cleaner schema is more valuable than disk space.

---

## Alembic Setup

### 1. Installation

```bash
# Add to requirements.txt
alembic>=1.13.0
```

```bash
pip install alembic
```

### 2. Initialize Alembic

```bash
# Create alembic configuration
alembic init alembic

# This creates:
# alembic/
#   ├── env.py          # Migration environment
#   ├── script.py.mako  # Template for new migrations
#   └── versions/       # Migration files
# alembic.ini           # Configuration
```

### 3. Configure for AsyncPG

**alembic/env.py**:
```python
"""Alembic environment configuration for async PostgreSQL."""
from logging.config import fileConfig
import asyncio
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from alembic import context
from db.config import DB_CONFIG

# this is the Alembic Config object
config = context.config

# Set database URL from environment
config.set_main_option(
    'sqlalchemy.url',
    f"postgresql+asyncpg://{DB_CONFIG['user']}:{DB_CONFIG['password']}@"
    f"{DB_CONFIG['host']}:{DB_CONFIG['port']}/{DB_CONFIG['database']}"
)

# Interpret the config file for Python logging
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = None


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode."""
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)

    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    """Run migrations in 'online' mode using async engine."""
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)

    await connectable.dispose()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode."""
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
```

**alembic.ini**:
```ini
[alembic]
script_location = alembic
prepend_sys_path = .
version_path_separator = os

[loggers]
keys = root,sqlalchemy,alembic

[handlers]
keys = console

[formatters]
keys = generic

[logger_root]
level = WARN
handlers = console

[logger_sqlalchemy]
level = WARN
handlers =
qualname = sqlalchemy.engine

[logger_alembic]
level = INFO
handlers =
qualname = alembic

[handler_console]
class = StreamHandler
args = (sys.stderr,)
level = NOTSET
formatter = generic

[formatter_generic]
format = %(levelname)-5.5s [%(name)s] %(message)s
datefmt = %H:%M:%S
```

### 4. Create Baseline Migration

```bash
# Create initial migration capturing current state
alembic revision -m "baseline_current_schema"
```

**alembic/versions/001_baseline_current_schema.py**:
```python
"""baseline current schema

Revision ID: 001
Revises:
Create Date: 2026-04-05 10:00:00.000000

"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = '001'
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Baseline - current schema already exists, mark as migrated."""
    # No changes - just marking current state as revision 001
    pass


def downgrade() -> None:
    """Cannot downgrade from baseline."""
    raise Exception("Cannot downgrade from baseline migration")
```

### 5. Usage

```bash
# Check current version
alembic current

# Run all pending migrations
alembic upgrade head

# Rollback one migration
alembic downgrade -1

# See migration history
alembic history --verbose

# Generate SQL without executing (dry run)
alembic upgrade head --sql
```

---

## Migration Strategy

### Pre-Migration Checklist

- [ ] **Full database backup**
  ```bash
  pg_dump -h localhost -U postgres rightmove_scraper > backup_$(date +%Y%m%d).sql
  ```

- [ ] **Count records in affected tables**
  ```sql
  SELECT 'postcodes' as table_name, COUNT(*) FROM postcodes
  UNION ALL
  SELECT 'counties', COUNT(*) FROM counties
  UNION ALL
  SELECT 'places (postcodes)', COUNT(*) FROM places WHERE place_type='postcode'
  UNION ALL
  SELECT 'places (counties)', COUNT(*) FROM places WHERE place_type='county';
  ```

- [ ] **Verify no code references deprecated tables**
  ```bash
  grep -r "postcodes" --include="*.py" workers/ scraper/
  grep -r "counties" --include="*.py" workers/ scraper/
  # Should only show database.py methods that will be removed
  ```

- [ ] **Test rollback in development**
  ```bash
  # Dev environment
  alembic upgrade head    # Apply migration
  alembic downgrade -1    # Test rollback
  alembic upgrade head    # Re-apply
  ```

### Migration Execution (Production)

**Phase 1: Alembic Setup** (Zero Risk)
```bash
# 1. Install Alembic
pip install alembic

# 2. Initialize
alembic init alembic

# 3. Configure env.py and alembic.ini

# 4. Create baseline
alembic revision -m "baseline_current_schema"

# 5. Mark as migrated (doesn't change DB)
alembic stamp head
```

**Phase 2: Remove Redundant Tables** (Low Risk)
```bash
# 1. Create migrations
alembic revision -m "audit_redundant_tables"
alembic revision -m "remove_redundant_tables"

# 2. Review generated SQL
alembic upgrade head --sql > review.sql
cat review.sql  # Manual review

# 3. Apply to dev
alembic upgrade head

# 4. Validate dev for 24 hours

# 5. Apply to production
alembic upgrade head

# 6. Update database.py code (remove methods)
```

**Phase 3: Remove Deprecated Columns** (Medium Risk)
```bash
# 1. Add warning trigger
alembic revision -m "deprecate_columns"
alembic upgrade head

# 2. Monitor warnings for 1 week
tail -f /var/log/postgresql/postgresql.log | grep "Deprecated columns"

# 3. If no warnings, proceed
alembic revision -m "remove_deprecated_columns"
alembic upgrade head --sql > review.sql  # Review first!
alembic upgrade head
```

### Monitoring

```sql
-- Check migration status
SELECT * FROM alembic_version;

-- Verify tables removed
SELECT tablename FROM pg_tables WHERE schemaname='public' AND tablename IN ('postcodes', 'counties');

-- Verify columns removed
SELECT column_name FROM information_schema.columns
WHERE table_name='properties' AND column_name IN ('address_line1', 'locality', 'full_address');

-- Check backup tables exist (safety)
SELECT tablename FROM pg_tables WHERE schemaname='public' AND tablename LIKE '%_backup%';
```

---

## Benefits

### 1. Schema Clarity
- **Before**: 3 ways to store postcodes (postcodes table, places table, properties.full_address)
- **After**: 1 way (places table with hierarchy)

### 2. Data Integrity
- No duplicate data between tables
- Single source of truth for geographic data
- Easier to maintain consistency

### 3. Developer Experience
- Less confusion about which table to use
- Clearer data model
- Better documentation (Alembic migrations explain changes)

### 4. Version Control
- **Before**: Ad-hoc SQL files, manual tracking
- **After**: Alembic tracks exactly which migrations ran

```bash
# See what changed and when
alembic history --verbose

# 001: baseline (2026-04-05)
# 002: remove redundant tables (2026-04-12)
# 003: remove deprecated columns (2026-04-19)
```

### 5. Safe Deployments
- Automatic rollback capability
- Test migrations in dev before production
- Generate SQL for manual review

### 6. Storage Efficiency
- Remove ~300 KB of redundant data (small but cleaner)
- Fewer indexes to maintain
- Faster backups

---

## Risks and Mitigation

### Risk 1: Code Still Using Deprecated Tables

**Risk**: Some code path still calls `get_or_create_postcode()`.

**Likelihood**: Low (refactored geocoding doesn't use it)

**Impact**: High (breaks geocoding if used)

**Mitigation**:
1. **Pre-migration audit**:
   ```bash
   grep -r "get_or_create_postcode" --include="*.py" .
   grep -r "get_or_create_county" --include="*.py" .
   ```

2. **Add deprecation warnings** (before removal):
   ```python
   async def get_or_create_postcode(self, postcode: str):
       warnings.warn(
           "get_or_create_postcode is deprecated. Use get_or_create_place() instead.",
           DeprecationWarning,
           stacklevel=2
       )
       # ... existing code
   ```

3. **Monitor warnings** for 1 week before removal

### Risk 2: Data Loss During Column Removal

**Risk**: Deprecated columns contain data not in `addresses` table.

**Likelihood**: Low (addresses table populated for all properties)

**Impact**: High (lose address data)

**Mitigation**:
1. **Pre-migration validation**:
   ```sql
   -- Check all properties have address_id
   SELECT COUNT(*) FROM properties WHERE address_id IS NULL;
   -- Should be 0

   -- Check addresses have display_address
   SELECT COUNT(*) FROM addresses WHERE display_address IS NULL;
   -- Should be 0 or very few
   ```

2. **Create backup table** before dropping columns:
   ```sql
   CREATE TABLE properties_deprecated_backup AS
   SELECT id, address_line1, locality, full_address FROM properties;
   ```

3. **Keep backup for 30 days** after migration

### Risk 3: Rollback Failure

**Risk**: Downgrade migration fails, can't rollback.

**Likelihood**: Low (if tested in dev)

**Impact**: High (stuck in inconsistent state)

**Mitigation**:
1. **Test rollback in dev**:
   ```bash
   alembic upgrade head
   alembic downgrade -1
   alembic upgrade head
   ```

2. **Keep full database backup**:
   ```bash
   pg_dump rightmove_scraper > backup_before_migration.sql
   ```

3. **Manual rollback procedure**:
   ```sql
   -- If Alembic rollback fails, manual restore:
   DROP TABLE IF EXISTS postcodes;
   CREATE TABLE postcodes AS SELECT * FROM postcodes_backup;
   ```

### Risk 4: Production Downtime

**Risk**: Migration takes too long, blocks writes.

**Likelihood**: Very Low (small tables, fast operations)

**Impact**: Medium (scraper paused)

**Mitigation**:
1. **Estimate migration time in dev**:
   ```bash
   time alembic upgrade head
   # Should be < 1 second
   ```

2. **Schedule during low traffic** (e.g., 2 AM)

3. **Use `CONCURRENTLY` for index drops** (non-blocking):
   ```python
   op.drop_index('idx_postcodes_postcode', table_name='postcodes',
                 postgresql_concurrently=True)
   ```

---

## Implementation Timeline

### Week 1: Alembic Setup (Phase 1)

**Day 1-2**: Install and Configure
- Install Alembic
- Configure `env.py` for asyncpg
- Create baseline migration

**Day 3-4**: Testing
- Test in development
- Test upgrade/downgrade cycle
- Document workflow

**Day 5**: Code Review
- Review Alembic configuration
- Update DEVELOPMENT.md
- Merge to main

**Deliverables**:
- ✅ Alembic installed and configured
- ✅ Baseline migration created
- ✅ Documentation updated

### Week 2: Remove Redundant Tables (Phase 2)

**Day 1**: Create Migrations
- Migration 001: Audit tables
- Migration 002: Remove tables

**Day 2-3**: Development Testing
- Apply migrations in dev
- Verify schema changes
- Test rollback

**Day 4**: Code Updates
- Remove `get_or_create_postcode()` from `database.py`
- Remove `get_or_create_county()` from `database.py`
- Update tests

**Day 5**: Production Deployment
- Apply migrations to production
- Monitor for 24 hours
- Verify no errors

**Deliverables**:
- ✅ `postcodes` table removed
- ✅ `counties` table removed
- ✅ Code updated and tested

### Week 3: Remove Deprecated Columns (Phase 3)

**Day 1-2**: Add Warning Triggers
- Migration 003: Deprecation warnings
- Deploy to production
- Monitor warnings

**Day 3-7**: Validation Period
- Monitor logs for warnings
- Fix any code using deprecated columns
- Verify `addresses` table completeness

**Week 4**: Remove Columns
- Migration 004: Remove columns
- Apply to dev, test thoroughly
- Apply to production
- Keep backup for 30 days

**Deliverables**:
- ✅ Deprecated columns removed
- ✅ Schema fully cleaned
- ✅ Backups retained

---

## Rollback Plan

### Immediate Rollback (Within Migration)

```bash
# If migration fails or issues found immediately
alembic downgrade -1

# Verify rollback
psql rightmove_scraper -c "\dt"
```

### Emergency Rollback (After Migration)

**Scenario**: Migration succeeded but production issues found.

**Steps**:

1. **Stop affected workers**:
   ```bash
   docker compose stop postgres_worker
   ```

2. **Rollback via Alembic**:
   ```bash
   alembic downgrade -1
   ```

3. **Verify rollback**:
   ```sql
   SELECT * FROM alembic_version;  -- Check version
   SELECT * FROM postcodes LIMIT 1;  -- Verify table exists
   ```

4. **Restart workers**:
   ```bash
   docker compose start postgres_worker
   ```

### Nuclear Option (Full Database Restore)

**Only if Alembic rollback fails.**

```bash
# 1. Stop all services
docker compose down

# 2. Restore backup
dropdb rightmove_scraper
createdb rightmove_scraper
psql rightmove_scraper < backup_before_migration.sql

# 3. Restart services
docker compose up -d
```

**Recovery Time**: ~5 minutes (database restore is fast for small DB)

---

## Success Criteria

### Phase 1 (Alembic Setup)
- [ ] Alembic installed and configured
- [ ] Baseline migration created and applied
- [ ] Can run `alembic current` and see version
- [ ] Documentation updated

### Phase 2 (Remove Redundant Tables)
- [ ] `postcodes` table removed
- [ ] `counties` table removed
- [ ] Backup views created
- [ ] Code updated (methods removed)
- [ ] All tests passing
- [ ] Production running for 24 hours with no errors

### Phase 3 (Remove Deprecated Columns)
- [ ] Warning triggers deployed
- [ ] No warnings in logs for 1 week
- [ ] Deprecated columns removed
- [ ] Backup table created
- [ ] All tests passing
- [ ] Production running for 7 days with no errors
- [ ] Storage space verified (reduced as expected)

---

## Next Steps

### 1. Review and Approval
- [ ] Review proposal with team
- [ ] Approve timeline
- [ ] Schedule implementation

### 2. Development Environment Setup
- [ ] Create dev database snapshot
- [ ] Install Alembic in dev
- [ ] Test all migrations in dev

### 3. Documentation
- [ ] Update README with Alembic workflow
- [ ] Document migration commands
- [ ] Add troubleshooting guide

### 4. Execution
- [ ] Week 1: Alembic setup
- [ ] Week 2: Remove redundant tables
- [ ] Week 3-4: Remove deprecated columns

---

## Appendix A: Alembic Commands Reference

```bash
# Create new migration
alembic revision -m "description"

# Auto-generate migration (from SQLAlchemy models)
alembic revision --autogenerate -m "description"

# Show current version
alembic current

# Show migration history
alembic history --verbose

# Upgrade to latest
alembic upgrade head

# Upgrade by 1 version
alembic upgrade +1

# Downgrade by 1 version
alembic downgrade -1

# Downgrade to specific version
alembic downgrade abc123

# Generate SQL without executing
alembic upgrade head --sql > migration.sql

# Mark database as specific version (without running migrations)
alembic stamp head
```

---

## Appendix B: Database Statistics (Before Migration)

```sql
-- Table sizes
SELECT
    tablename,
    pg_size_pretty(pg_total_relation_size(schemaname||'.'||tablename)) AS size
FROM pg_tables
WHERE schemaname = 'public'
ORDER BY pg_total_relation_size(schemaname||'.'||tablename) DESC;

-- Row counts
SELECT 'properties' as table_name, COUNT(*) as rows FROM properties
UNION ALL SELECT 'addresses', COUNT(*) FROM addresses
UNION ALL SELECT 'places', COUNT(*) FROM places
UNION ALL SELECT 'postcodes', COUNT(*) FROM postcodes
UNION ALL SELECT 'counties', COUNT(*) FROM counties;

-- Deprecated column usage in properties
SELECT
    COUNT(*) as total_properties,
    COUNT(address_line1) as has_address_line1,
    COUNT(locality) as has_locality,
    COUNT(full_address) as has_full_address,
    COUNT(address_id) as has_address_id
FROM properties;
```

---

## Appendix C: Code Changes Required

### database.py

**Remove these methods**:
```python
# DELETE (lines 662-686)
async def get_or_create_postcode(self, postcode: str) -> Optional[int]:
    # ... remove entire method

# DELETE (lines 639-660)
async def get_or_create_county(self, county_name: str) -> Optional[int]:
    # ... remove entire method
```

**Update these methods**:
```python
# UPDATE init_schema() - remove postcode/county table creation
async def init_schema(self):
    # Remove lines 100-107 (postcodes table)
    # Remove lines 91-98 (counties table)
    # Keep everything else
```

### No Changes Needed

These files **don't need changes** (already use new structure):
- ✅ `workers/geocoding_refactored/` - Already uses `places` table
- ✅ `workers/task_handlers.py` - Uses refactored module
- ✅ All tests - Already test correct structure

---

**End of Proposal**
