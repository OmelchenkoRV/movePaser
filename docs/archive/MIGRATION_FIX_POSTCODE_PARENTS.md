# Migration: Fix Postcode Parent IDs

## Context

**Problem:** 127 postcodes have **town** as parent instead of **locality** due to early development before localities were implemented.

**Goal:** Migrate old postcodes to use administrative hierarchy (postcodes.io) consistently.

**Architecture Decision:**
- Use administrative data (postcodes.io) as source of truth
- Create separate views for property site display rules
- Ensure all postcodes follow: county → town → locality → postcode

---

## Analysis

**Current state (127 postcodes with town parent):**

```sql
-- Check distribution
SELECT
    CASE
        WHEN parent.place_type = 'town' THEN 'town'
        WHEN parent.place_type = 'locality' THEN 'locality'
        ELSE 'other'
    END as parent_type,
    COUNT(*) as count
FROM places pc
JOIN places parent ON pc.parent_id = parent.id
WHERE pc.place_type = 'postcode'
GROUP BY parent_type;
```

**Result:**
- 127 postcodes → parent is town (needs migration)
- 853 postcodes → parent is locality (already correct)

**Challenge:**
- `places_postcode_unique` constraint prevents duplicate postcodes
- Cannot simply UPDATE parent_id if it creates a conflict
- Many localities don't exist yet in database

---

## Migration Options

### Option 1: Targeted Update (Safe, Partial Fix) ✅ RECOMMENDED

**What it does:**
- Only update postcodes where matching locality already exists
- Safe - no constraint violations
- Leaves some postcodes with town parent (until localities are created)

**Pros:**
- Safe, no risk of constraint violations
- Can run immediately
- Idempotent (can re-run safely)

**Cons:**
- Partial fix (only ~10% of problem postcodes)
- Needs follow-up re-geocoding for complete fix

**Script:**

```sql
-- Migration: Update postcodes to use locality parent where locality exists

BEGIN;

-- 1. Update postcodes where we can extract locality from display_address
WITH postcode_locality_mapping AS (
    SELECT DISTINCT
        pc.id as postcode_id,
        pc.name as postcode,
        loc.id as new_parent_id,
        loc.name as locality_name
    FROM places pc
    JOIN places town ON pc.parent_id = town.id AND town.place_type = 'town'
    JOIN addresses a ON a.place_id = pc.id
    JOIN places loc ON
        -- Extract locality from display_address (second component)
        split_part(a.display_address, ', ', 2) = loc.name
        AND loc.place_type = 'locality'
    WHERE pc.place_type = 'postcode'
      AND pc.parent_id != loc.id  -- Only update if different
)
UPDATE places
SET parent_id = plm.new_parent_id,
    updated_at = NOW()
FROM postcode_locality_mapping plm
WHERE places.id = plm.postcode_id;

-- 2. Show results
SELECT
    'Updated' as status,
    COUNT(*) as postcode_count
FROM places pc
JOIN places parent ON pc.parent_id = parent.id
WHERE pc.place_type = 'postcode'
  AND parent.place_type = 'locality'
  AND pc.updated_at > NOW() - INTERVAL '1 minute';

-- 3. Show remaining with town parent
SELECT
    'Still town parent' as status,
    COUNT(*) as postcode_count
FROM places pc
JOIN places parent ON pc.parent_id = parent.id
WHERE pc.place_type = 'postcode'
  AND parent.place_type = 'town';

COMMIT;
```

---

### Option 2: Full Re-geocoding (Complete Fix) 🎯 BEST LONG-TERM

**What it does:**
- Re-geocode ALL addresses using coordinates
- Creates missing localities from postcodes.io API
- Rebuilds entire place hierarchy from scratch
- Links addresses to correct postcodes with locality parents

**Pros:**
- Complete fix - all postcodes will have correct hierarchy
- Creates missing localities automatically
- Uses authoritative source (postcodes.io)
- Future-proof

**Cons:**
- Takes longer (API rate limits)
- More complex migration

**Process:**

1. **Backup database first**
2. **Queue re-geocoding task for all addresses**
3. **Worker processes each address:**
   - Fetches fresh data from postcodes.io
   - Creates county → town → locality → postcode hierarchy
   - Links address to postcode (with locality parent)

**Script:**

```sql
-- Queue re-geocoding for all addresses with town-parent postcodes

BEGIN;

-- Find all addresses linked to postcodes with town parent
WITH addresses_to_reprocess AS (
    SELECT a.id
    FROM addresses a
    JOIN places pc ON a.place_id = pc.id
    JOIN places parent ON pc.parent_id = parent.id
    WHERE pc.place_type = 'postcode'
      AND parent.place_type = 'town'
)
-- Queue geocoding tasks (in batches of 100 to avoid overload)
INSERT INTO task_queue (task_type, task_payload, status, created_at)
SELECT
    'geocoding',
    jsonb_build_object(
        'action', 'reverse_geocode',
        'address_ids', array_agg(id)
    ),
    'pending',
    NOW()
FROM (
    SELECT id, (ROW_NUMBER() OVER ()) / 100 as batch
    FROM addresses_to_reprocess
) batched
GROUP BY batch;

-- Notify worker
NOTIFY task_geocoding;

COMMIT;

-- Monitor progress
SELECT
    task_type,
    status,
    COUNT(*) as count
FROM task_queue
WHERE task_type = 'geocoding'
  AND created_at > NOW() - INTERVAL '1 hour'
GROUP BY task_type, status;
```

**Monitor progress:**

```bash
# Watch geocoding logs
docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml logs -f postgres_worker | grep -i geocod

# Check completion
PGPASSWORD="<DB_PASSWORD from .env.prod>" psql -h localhost -U postgres -d rightmove_scraper << EOF
SELECT
    CASE
        WHEN parent.place_type = 'town' THEN 'town'
        WHEN parent.place_type = 'locality' THEN 'locality'
    END as parent_type,
    COUNT(*) as count
FROM places pc
JOIN places parent ON pc.parent_id = parent.id
WHERE pc.place_type = 'postcode'
GROUP BY parent_type;
EOF
```

---

### Option 3: Manual Locality Creation + Update (Hybrid)

**What it does:**
- Manually create missing localities
- Then update postcodes to use them

**Steps:**

1. **Extract unique localities from display_address:**

```sql
-- Find missing localities
SELECT DISTINCT
    split_part(a.display_address, ', ', 2) as locality_name,
    town.id as town_id,
    town.name as town_name
FROM addresses a
JOIN places pc ON a.place_id = pc.id
JOIN places town ON pc.parent_id = town.id AND town.place_type = 'town'
WHERE pc.place_type = 'postcode'
  AND split_part(a.display_address, ', ', 2) != town.name  -- Not same as town
  AND NOT EXISTS (
      SELECT 1 FROM places loc
      WHERE loc.name = split_part(a.display_address, ', ', 2)
        AND loc.place_type = 'locality'
  )
ORDER BY town_name, locality_name;
```

2. **Create missing localities:**

```sql
-- Insert missing localities
INSERT INTO places (name, place_type, parent_id, created_at)
SELECT DISTINCT
    split_part(a.display_address, ', ', 2),
    'locality',
    town.id,
    NOW()
FROM addresses a
JOIN places pc ON a.place_id = pc.id
JOIN places town ON pc.parent_id = town.id AND town.place_type = 'town'
WHERE pc.place_type = 'postcode'
  AND split_part(a.display_address, ', ', 2) != ''
  AND split_part(a.display_address, ', ', 2) != town.name
  AND NOT EXISTS (
      SELECT 1 FROM places loc
      WHERE loc.name = split_part(a.display_address, ', ', 2)
        AND loc.place_type = 'locality'
  )
ON CONFLICT (name, place_type, parent_id) DO NOTHING;
```

3. **Then run Option 1 script to update postcodes**

**Pros:**
- Fills in missing localities
- More complete than Option 1

**Cons:**
- Relies on display_address being correctly formatted
- Might create incorrect localities if display_address has errors
- Less authoritative than postcodes.io API

---

## Recommended Approach

### Phase 1: Immediate (Option 1) ✅

Run targeted update now - safe and immediate improvement:

```bash
ssh root@185.249.74.151

PGPASSWORD="<DB_PASSWORD from .env.prod>" psql -h localhost -U postgres -d rightmove_scraper << 'EOF'
-- Run Option 1 migration script here
EOF
```

### Phase 2: Complete Fix (Option 2) 🎯

Queue re-geocoding task to fix remaining postcodes:

```bash
ssh root@185.249.74.151

# Backup first
PGPASSWORD="<DB_PASSWORD from .env.prod>" pg_dump -h localhost -U postgres rightmove_scraper > backup_before_regeocoding.sql

# Queue re-geocoding
PGPASSWORD="<DB_PASSWORD from .env.prod>" psql -h localhost -U postgres -d rightmove_scraper << 'EOF'
-- Run Option 2 script here
EOF
```

---

## Deployment Steps

### 1. Pre-Migration Checks

```bash
ssh root@185.249.74.151

# Check current state
PGPASSWORD="<DB_PASSWORD from .env.prod>" psql -h localhost -U postgres -d rightmove_scraper << 'EOF'
SELECT
    parent.place_type as parent_type,
    COUNT(*) as postcode_count
FROM places pc
JOIN places parent ON pc.parent_id = parent.id
WHERE pc.place_type = 'postcode'
GROUP BY parent.place_type;

SELECT COUNT(*) as total_localities FROM places WHERE place_type = 'locality';
EOF
```

### 2. Backup Database

```bash
PGPASSWORD="<DB_PASSWORD from .env.prod>" pg_dump -h localhost -U postgres rightmove_scraper > backup_before_migration_$(date +%Y%m%d_%H%M%S).sql
```

### 3. Run Migration (Option 1)

Create migration script on VPS:

```bash
cat > /opt/movepaser/migrate_postcode_parents.sql << 'EOF'
-- Your Option 1 SQL here
EOF

# Execute
PGPASSWORD="<DB_PASSWORD from .env.prod>" psql -h localhost -U postgres -d rightmove_scraper -f /opt/movepaser/migrate_postcode_parents.sql
```

### 4. Verify Results

```bash
PGPASSWORD="<DB_PASSWORD from .env.prod>" psql -h localhost -U postgres -d rightmove_scraper << 'EOF'
-- Check how many were updated
SELECT
    parent.place_type,
    COUNT(*) as count
FROM places pc
JOIN places parent ON pc.parent_id = parent.id
WHERE pc.place_type = 'postcode'
GROUP BY parent.place_type;

-- Check sample updated postcodes
SELECT
    pc.name as postcode,
    parent.name as parent_name,
    parent.place_type
FROM places pc
JOIN places parent ON pc.parent_id = parent.id
WHERE pc.place_type = 'postcode'
  AND pc.updated_at > NOW() - INTERVAL '1 hour'
LIMIT 10;
EOF
```

### 5. Queue Re-geocoding (Option 2)

```bash
PGPASSWORD="<DB_PASSWORD from .env.prod>" psql -h localhost -U postgres -d rightmove_scraper << 'EOF'
-- Run Option 2 script
EOF

# Monitor
docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml logs -f postgres_worker | grep geocod
```

---

## Rollback Plan

If migration causes issues:

```bash
ssh root@185.249.74.151

# Restore from backup
PGPASSWORD="<DB_PASSWORD from .env.prod>" psql -h localhost -U postgres << EOF
DROP DATABASE rightmove_scraper;
CREATE DATABASE rightmove_scraper;
\q
EOF

PGPASSWORD="<DB_PASSWORD from .env.prod>" psql -h localhost -U postgres -d rightmove_scraper < backup_before_migration_YYYYMMDD_HHMMSS.sql
```

---

## Testing

### Test 1: Check Hierarchy Consistency

```sql
-- All postcodes should have locality or town parent
SELECT
    pc.name as postcode,
    CASE
        WHEN parent.place_type = 'locality' THEN '✓ Correct'
        WHEN parent.place_type = 'town' THEN '⚠ Needs migration'
        ELSE '❌ Invalid'
    END as status,
    parent.name as parent_name,
    parent.place_type
FROM places pc
JOIN places parent ON pc.parent_id = parent.id
WHERE pc.place_type = 'postcode'
ORDER BY status, postcode
LIMIT 20;
```

### Test 2: Verify Address Links

```sql
-- Check that addresses still link correctly
SELECT
    a.id,
    a.display_address,
    pc.name as postcode,
    loc.name as locality,
    town.name as town,
    county.name as county
FROM addresses a
JOIN places pc ON a.place_id = pc.id
LEFT JOIN places loc ON pc.parent_id = loc.id AND loc.place_type = 'locality'
LEFT JOIN places town ON COALESCE(loc.parent_id, pc.parent_id) = town.id AND town.place_type = 'town'
LEFT JOIN places county ON town.parent_id = county.id AND county.place_type = 'county'
WHERE a.updated_at > NOW() - INTERVAL '1 day'
LIMIT 10;
```

---

## Expected Results

**After Option 1 (Targeted):**
- ~10-20 postcodes updated to locality parent
- Remaining ~107-117 still have town parent (waiting for Option 2)

**After Option 2 (Full Re-geocoding):**
- All 127 postcodes updated to locality parent
- Missing localities created from postcodes.io
- Complete administrative hierarchy: county → town → locality → postcode

---

## Monitoring

**Check progress:**

```sql
-- Postcodes by parent type
SELECT
    parent.place_type,
    COUNT(*) as count,
    ROUND(100.0 * COUNT(*) / (SELECT COUNT(*) FROM places WHERE place_type = 'postcode'), 2) as percentage
FROM places pc
JOIN places parent ON pc.parent_id = parent.id
WHERE pc.place_type = 'postcode'
GROUP BY parent.place_type;

-- Recently updated
SELECT COUNT(*) as updated_today
FROM places
WHERE place_type = 'postcode'
  AND updated_at::date = CURRENT_DATE;
```

---

**Created:** 2026-03-10
**Status:** Ready for deployment
**Recommended:** Start with Option 1, then Option 2 for complete fix
