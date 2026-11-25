# Postcode Parent Migration - Complete Guide

## Context

**Problem:** 127 postcodes have town as parent instead of locality due to early development.

**Root Cause:** `display_address` from property sites (Rightmove) is NOT administrative data - it's for display only.

**Source of Truth:** **postcodes.io API** - authoritative administrative hierarchy.

---

## Solution Overview

### Geocoding Worker Enhancement ✅

**File:** `workers/geocoding.py`

**What we changed:**

```python
# OLD: Just return existing postcode (parent_id unchanged)
if existing_postcode:
    return existing_postcode['id']

# NEW: Update parent_id if different
if existing_postcode:
    if existing_postcode['parent_id'] != parent_id:
        await conn.execute(
            "UPDATE places SET parent_id = $1, updated_at = NOW() WHERE id = $2",
            parent_id, existing_postcode['id']
        )
        print(f"[GEOCODING] Updated postcode {name} parent: {old} → {new}")

    return existing_postcode['id']
```

**What this does:**
- Finds existing postcode "GU21 5DX" (id=148, parent=29 town)
- Postcodes.io says parent should be 923 (Canalside locality)
- **UPDATEs** places.parent_id from 29 → 923
- Returns id=148 (same postcode, correct parent!)

---

## Migration Process

### Step 1: Deploy Enhanced Worker

```bash
# Local: Commit and push
git add workers/geocoding.py
git commit -m "Enhance geocoding to update postcode parent_id from postcodes.io"
git push origin main

# VPS: Deploy (automatic via GitHub Actions, or manual)
ssh root@185.249.74.151
cd /opt/movepaser
git pull
docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml up -d --build postgres_worker
```

### Step 2: Run Migration

```bash
ssh root@185.249.74.151
cd /opt/movepaser

# Make script executable
chmod +x migrate_postcode_parents.sh

# Run migration
./migrate_postcode_parents.sh
# Select Option 1
# Create backup: y
# Continue: y
```

### Step 3: Monitor Progress

```bash
# Watch worker logs
docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml logs -f postgres_worker | grep -i geocod
```

**Expected logs:**
```
[GEOCODING] Found 13 addresses needing reverse geocoding
[GEOCODING] Updated postcode GU21 5DX parent: 29 → 923
[GEOCODING] Updated postcode RG30 6XN parent: 180 → 760
[GEOCODING] Created locality: Chelmer Village (parent_id=154)
[GEOCODING] Updated postcode CM2 6TN parent: 154 → 1025
...
[GEOCODING] Complete: 13 locations geocoded, 13 addresses updated
```

### Step 4: Verify Results

```bash
PGPASSWORD="<DB_PASSWORD from .env.prod>" psql -h localhost -U postgres -d rightmove_scraper << 'EOF'
-- Check parent distribution
SELECT
    parent.place_type,
    COUNT(*) as count,
    ROUND(100.0 * COUNT(*) / (SELECT COUNT(*) FROM places WHERE place_type = 'postcode'), 1) as percentage
FROM places pc
JOIN places parent ON pc.parent_id = parent.id
WHERE pc.place_type = 'postcode'
GROUP BY parent.place_type;
EOF
```

**Expected:**
```
 place_type | count | percentage
------------+-------+------------
 locality   |   981 |      100.0
```

---

## How It Works (Step by Step)

### Before Migration

```sql
-- places table
┌─────┬────────────┬────────────┬───────────┐
│  id │    name    │ place_type │ parent_id │
├─────┼────────────┼────────────┼───────────┤
│  29 │ Woking     │ town       │ 4         │
│ 148 │ GU21 5DX   │ postcode   │ 29        │  ← town parent
└─────┴────────────┴────────────┴───────────┘

-- addresses table
┌──────┬─────────────┬──────────┐
│  id  │   building  │ place_id │
├──────┼─────────────┼──────────┤
│ 1074 │ Walton Road │ 148      │
└──────┴─────────────┴──────────┘
```

### Migration Step 1: Unlink Addresses

```sql
UPDATE addresses SET place_id = NULL WHERE place_id = 148;
```

```sql
-- addresses table after
┌──────┬─────────────┬──────────┐
│  id  │   building  │ place_id │
├──────┼─────────────┼──────────┤
│ 1074 │ Walton Road │ NULL     │  ← unlinked
└──────┴─────────────┴──────────┘
```

### Migration Step 2: Geocoding Runs

**Worker finds address 1074:**
- Gets coordinates: 51.32418, -0.54728
- Calls postcodes.io: `GET /postcodes?lat=51.32418&lon=-0.54728`

**API Response:**
```json
{
  "postcode": "GU21 5DX",
  "admin_county": "Surrey",
  "admin_district": "Woking",
  "admin_ward": "Canalside"  ← Source of truth!
}
```

**Worker processes:**
1. Creates county "Surrey" (already exists, id=4)
2. Creates town "Woking" (already exists, id=29)
3. Creates locality "Canalside" → id=923 (may already exist)
4. Calls `get_or_create_place('GU21 5DX', 'postcode', parent_id=923)`

**get_or_create_place logic:**
```python
# Find existing postcode
existing = SELECT id, parent_id FROM places WHERE name='GU21 5DX' AND place_type='postcode'
# Returns: {id: 148, parent_id: 29}

# Parent_id different? Update it!
if existing['parent_id'] (29) != parent_id (923):
    UPDATE places SET parent_id = 923 WHERE id = 148
    print("Updated postcode GU21 5DX parent: 29 → 923")

return 148  # Return same ID
```

5. Links address: `UPDATE addresses SET place_id = 148 WHERE id = 1074`

### After Migration

```sql
-- places table
┌─────┬────────────┬────────────┬───────────┐
│  id │    name    │ place_type │ parent_id │
├─────┼────────────┼────────────┼───────────┤
│  29 │ Woking     │ town       │ 4         │
│ 923 │ Canalside  │ locality   │ 29        │  ← created
│ 148 │ GU21 5DX   │ postcode   │ 923       │  ← parent UPDATED!
└─────┴────────────┴────────────┴───────────┘

-- addresses table
┌──────┬─────────────┬──────────┐
│  id  │   building  │ place_id │
├──────┼─────────────┼──────────┤
│ 1074 │ Walton Road │ 148      │  ← re-linked (same ID!)
└──────┴─────────────┴──────────┘
```

**Hierarchy:**
```
Surrey (county, id=4)
  └─ Woking (town, id=29)
       └─ Canalside (locality, id=923)
            └─ GU21 5DX (postcode, id=148)  ✅ Correct!
```

---

## Key Points

### No Duplicates Created ✅

- Postcode id=148 remains the same
- Only `parent_id` column changes
- Constraint `places_postcode_unique` satisfied
- Addresses keep same `place_id`

### Source of Truth ✅

- **postcodes.io API** is authoritative
- `display_address` is ignored for hierarchy
- `admin_ward` → locality
- `admin_district` → town
- `admin_county` → county

### Future-Proof ✅

- All future geocoding automatically uses correct parent_id
- If postcodes.io data changes, next geocoding updates it
- No manual intervention needed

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

# Restart worker
docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml restart postgres_worker
```

---

## Testing

### Local Test (Before Production)

```bash
# Start local environment
docker-compose up -d postgres_worker

# Queue geocoding
psql -U postgres -d rightmove_scraper << 'EOF'
UPDATE addresses SET place_id = NULL WHERE id = 1074;

INSERT INTO task_queue (task_type, task_payload, status, created_at)
VALUES ('geocoding', '{"action": "reverse_geocode"}', 'pending', NOW());

NOTIFY task_geocoding;
EOF

# Watch logs
docker-compose logs -f postgres_worker | grep -i geocod
```

**Expected:**
```
[GEOCODING] Found 1 addresses needing reverse geocoding
[GEOCODING] Updated postcode GU21 5DX parent: 29 → 923
[GEOCODING] Complete: 1 locations geocoded, 1 addresses updated
```

### Verify Update

```bash
psql -U postgres -d rightmove_scraper << 'EOF'
SELECT
    pc.name as postcode,
    parent.name as parent_name,
    parent.place_type as parent_type,
    pc.updated_at
FROM places pc
JOIN places parent ON pc.parent_id = parent.id
WHERE pc.id = 148;
EOF
```

**Expected:**
```
 postcode | parent_name | parent_type |         updated_at
----------+-------------+-------------+----------------------------
 GU21 5DX | Canalside   | locality    | 2026-03-10 15:30:45.123+00
```

---

## Monitoring

### Check Migration Progress

```sql
-- Addresses still waiting for geocoding
SELECT COUNT(*) as pending FROM addresses WHERE place_id IS NULL;

-- Postcodes by parent type
SELECT
    parent.place_type,
    COUNT(*) as count
FROM places pc
JOIN places parent ON pc.parent_id = parent.id
WHERE pc.place_type = 'postcode'
GROUP BY parent.place_type;
```

### Check Localities Created

```sql
-- New localities (created during migration)
SELECT
    name,
    parent.name as town,
    created_at
FROM places loc
JOIN places parent ON loc.parent_id = parent.id
WHERE loc.place_type = 'locality'
  AND loc.created_at::date = CURRENT_DATE
ORDER BY created_at DESC;
```

---

## Summary

**What we did:**
1. ✅ Identified display_address is NOT source of truth
2. ✅ Enhanced geocoding worker to update postcode parent_id
3. ✅ Created migration script using postcodes.io API
4. ✅ Preserves postcode IDs (no duplicates)
5. ✅ Uses administrative hierarchy (county → town → locality → postcode)

**Result:**
- All postcodes have correct locality parent
- Future geocoding maintains correct hierarchy
- No manual intervention needed

---

**Created:** 2026-03-10
**Status:** Ready for deployment
**Dependencies:** Enhanced geocoding worker must be deployed first
