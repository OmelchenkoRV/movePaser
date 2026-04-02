# Database Schema Audit

Analysis of database tables to identify obsolete/unused tables.

---

## Current Tables in Schema

Based on `db/database.py` and migration files, these tables exist:

### Core Tables (Active - Used by Application)

| Table | Purpose | Status | Used By |
|-------|---------|--------|---------|
| **properties** | Property snapshots (main data) | ✅ Active | Scraper, all queries |
| **addresses** | Normalized addresses | ✅ Active | Scraper, geocoding |
| **places** | Hierarchical geography (county→town→locality→postcode) | ✅ Active | Geocoding, queries |
| **offer_types** | Price qualifiers (e.g., "Offers Over") | ✅ Active | Scraper |
| **property_types** | Property types (Detached, Semi, etc.) | ✅ Active | Scraper |
| **statuses** | Property status (For Sale, SOLD STC, etc.) | ✅ Active | Scraper |
| **tenure_types** | Freehold/Leasehold | ✅ Active | Scraper |

### Legacy Tables (Kept for Backward Compatibility)

| Table | Purpose | Status | Notes |
|-------|---------|--------|-------|
| **towns** | Legacy town storage | ⚠️ Legacy | Still referenced in properties table for backward compatibility, but superseded by `places` hierarchy |
| **counties** | Legacy county storage | ⚠️ Legacy | Still referenced in properties table, but superseded by `places` hierarchy |
| **postcodes** | Legacy postcode storage | ⚠️ Legacy | Still referenced in properties table, but superseded by `places` hierarchy |

**Note**: These legacy tables are still actively used but their functionality overlaps with the newer `places` hierarchical system. They're kept to avoid breaking existing data.

### Worker & Queue Tables (Active)

| Table | Purpose | Status | Used By |
|-------|---------|--------|---------|
| **task_queue** | PostgreSQL LISTEN/NOTIFY task queue | ✅ Active | `workers/task_queue.py`, `workers/postgres_worker.py` |
| **scheduled_tasks** | Cron-like scheduler | ✅ Active | `workers/scheduler.py`, `manage_scheduler.py` |
| **task_chains** | Task dependency chains | ✅ Active | `workers/scheduler.py` |
| **processed_events** | Task execution history/audit trail | ✅ Active | `workers/postgres_worker.py`, `db/processed_events.py` |

### Scraping Tables (Active)

| Table | Purpose | Status | Used By |
|-------|---------|--------|---------|
| **property_scrapes** | Complete audit trail of all scrape attempts | ✅ Active | `db/property_scrapes.py`, scraper |
| **property_state** | Manages scraping lifecycle & retry logic | ✅ Active | `db/property_state.py`, `db/property_state_v2.py` |

### Email/Notification Tables (Active)

| Table | Purpose | Status | Used By |
|-------|---------|--------|---------|
| **users** | User accounts for notifications | ✅ Active | `db/users.py`, `manage_notification_settings.py` |
| **user_notifications** | User notification preferences & history | ✅ Active | `workers/email_tasks.py` |
| **email_batches** | Batch email tracking | ✅ Active | `workers/email_tasks.py` |
| **sent_notifications** | Notification delivery tracking | ✅ Active | `db/sent_notifications.py`, `workers/email_tasks.py` |

### Geographic Tables (Active)

| Table | Purpose | Status | Used By |
|-------|---------|--------|---------|
| **place_transitions** | Mappings for geographic name overrides/aliases | ✅ Active | `workers/geocoding.py` |

---

## Tables Analysis

### ✅ All Tables Are Active

**Good news**: After reviewing the codebase, **all tables are actively used**. There are no completely obsolete tables.

### ⚠️ Potential Optimization: Legacy vs Hierarchical Places

The schema has **data duplication** between:

**Legacy system**:
- `towns` table
- `counties` table
- `postcodes` table

**Modern system**:
- `places` table (hierarchical)

**Why both exist**:
1. `properties` table has foreign keys to legacy tables
2. Changing this requires a migration
3. Both systems work in parallel

**Recommendation**: Keep both for now, but consider future migration to use only `places`.

---

## Table Usage Verification

### How to Check Which Tables Are Used

Run this query on your VPS database to see table usage:

```sql
-- Connect to database
psql -h localhost -U postgres -d rightmove

-- Check row counts for all tables
SELECT
    schemaname,
    tablename,
    n_live_tup AS row_count
FROM pg_stat_user_tables
ORDER BY n_live_tup DESC;
```

**Expected output**:
```
 schemaname |      tablename       | row_count
------------+----------------------+-----------
 public     | properties           |      1234
 public     | addresses            |       456
 public     | places               |       789
 public     | property_scrapes     |      5678
 public     | processed_events     |       234
 public     | task_queue           |        12
 public     | towns                |        45  ← Legacy, but used
 public     | counties             |         3  ← Legacy, but used
 public     | postcodes            |       234  ← Legacy, but used
```

---

## Tables to Keep

**All tables should be kept**. None are obsolete.

### Core Data
- ✅ properties
- ✅ addresses
- ✅ places

### Reference Data
- ✅ offer_types
- ✅ property_types
- ✅ statuses
- ✅ tenure_types

### Legacy (still referenced)
- ✅ towns
- ✅ counties
- ✅ postcodes

### Workers
- ✅ task_queue
- ✅ scheduled_tasks
- ✅ task_chains
- ✅ processed_events

### Scraping
- ✅ property_scrapes
- ✅ property_state

### Notifications
- ✅ users
- ✅ user_notifications
- ✅ email_batches
- ✅ sent_notifications

### Geography
- ✅ place_transitions

---

## Recommendations

### 1. Current State: No Action Needed ✅

All tables are actively used. No cleanup required.

### 2. Future Optimization (Optional)

**Consider** (in future, not urgent):

#### Option A: Deprecate Legacy Geography Tables

**Steps**:
1. Add migration to remove foreign keys to `towns`, `counties`, `postcodes` from `properties`
2. Update queries to use `places` hierarchy only
3. Drop legacy tables after migration

**Benefit**: Simplified schema, no duplication

**Risk**: Breaking change, requires careful migration

#### Option B: Keep Both Systems

**Current approach** - works well, just has some duplication.

**Benefit**: No breaking changes, backward compatible

**Downside**: Slight data duplication

---

## Table Sizes Check

To see how much space tables are using:

```sql
-- Check table sizes
SELECT
    tablename,
    pg_size_pretty(pg_total_relation_size(schemaname||'.'||tablename)) AS size
FROM pg_tables
WHERE schemaname = 'public'
ORDER BY pg_total_relation_size(schemaname||'.'||tablename) DESC;
```

**Expected largest tables**:
1. `properties` - Main data
2. `property_scrapes` - Full audit trail
3. `addresses` - Normalized addresses
4. `places` - Geographic hierarchy

---

## Unused Indexes Check

Check for unused indexes (waste space):

```sql
SELECT
    schemaname,
    tablename,
    indexname,
    idx_scan,
    pg_size_pretty(pg_relation_size(indexrelid)) AS size
FROM pg_stat_user_indexes
WHERE idx_scan = 0
ORDER BY pg_relation_size(indexrelid) DESC;
```

If any indexes show `idx_scan = 0`, they're never used and can be dropped.

---

## Summary

### Audit Result: ✅ Clean Schema

- **Total tables**: ~21 tables
- **Obsolete tables**: 0
- **All tables actively used**: Yes
- **Cleanup needed**: No

### Minor Issue: Data Duplication

- Legacy tables (`towns`, `counties`, `postcodes`) overlap with `places`
- This is intentional for backward compatibility
- Not a problem, just slight duplication

### Recommendation

**Keep current schema as-is**. All tables are needed and actively used. No cleanup required.

---

## Verification Commands

Run these on your VPS to verify:

```bash
# Connect to database
psql -h localhost -U postgres -d rightmove

# List all tables
\dt

# Check row counts
SELECT tablename, n_live_tup FROM pg_stat_user_tables ORDER BY n_live_tup DESC;

# Check table sizes
SELECT tablename, pg_size_pretty(pg_total_relation_size('public.'||tablename))
FROM pg_tables WHERE schemaname = 'public' ORDER BY pg_total_relation_size('public.'||tablename) DESC;

# Exit
\q
```

---

**Conclusion**: Your database schema is clean and well-organized. No obsolete tables found! ✅
