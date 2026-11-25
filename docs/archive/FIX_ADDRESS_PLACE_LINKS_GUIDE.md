# Fix Address Place Links - Deployment Guide

This guide explains how to fix NULL `place_id` values in the addresses table.

---

## Problem

**Symptoms:**
- Addresses have `latitude` and `longitude` (geocoded) ✅
- But `place_id` is NULL ❌
- Cannot link addresses to places hierarchy

**Why this happens:**
1. Geocoding adds coordinates to addresses
2. But doesn't automatically link addresses to places table
3. The `place_id` foreign key remains NULL

**Impact:**
- Cannot query properties by place hierarchy
- Cannot group by town/locality
- Incomplete data relationships

---

## Solution Overview

**The fix involves 3 steps:**

1. **Create missing postcodes** in places table
2. **Link addresses to postcodes** via place_id
3. **Build place hierarchy** via geocoding (county → town → locality → postcode)

---

## Deployment Methods

### Method 1: Automated Script (Recommended)

**On VPS:**

```bash
# 1. SSH to VPS
ssh root@your_vps_ip

# 2. Navigate to project
cd /opt/movepaser

# 3. Pull latest code (with fix script)
git pull

# 4. Make script executable
chmod +x fix_address_place_links.sh

# 5. Run the script
./fix_address_place_links.sh
```

**The script will:**
- ✅ Show current status
- ✅ Ask for confirmation
- ✅ Create missing postcodes
- ✅ Link addresses to places
- ✅ Queue geocoding task
- ✅ Show results

**Expected output:**
```
================================================
 Fix Address Place Links
================================================

[1/5] Checking current status

 total_addresses | with_coordinates | linked_to_place | missing_place_link
-----------------+------------------+-----------------+-------------------
            1268 |             1268 |               0 |               1268

Continue with fix? (y/n) y

[2/5] Creating missing postcodes in places table
✓ Postcodes created

[3/5] Linking addresses to postcodes
✓ Addresses linked to postcodes

[4/5] Verifying results

 total_addresses | with_coordinates | linked_to_place | link_percentage
-----------------+------------------+-----------------+----------------
            1268 |             1268 |            1268 |          100.00

[5/5] Queuing geocoding task to build place hierarchy
✓ Geocoding task queued

================================================
 ✓ Fix Complete!
================================================
```

---

### Method 2: SQL Migration

**Alternative approach using SQL directly:**

```bash
# SSH to VPS
ssh root@your_vps_ip

cd /opt/movepaser

# Run migration
PGPASSWORD="<DB_PASSWORD from .env.prod>" psql -h localhost -U postgres -d rightmove_scraper -f db/migrate_fix_address_place_links.sql

# Queue geocoding manually
PGPASSWORD="<DB_PASSWORD from .env.prod>" psql -h localhost -U postgres -d rightmove_scraper << EOF
INSERT INTO task_queue (channel, payload, status, created_at)
VALUES ('task_geocoding', '{"action": "build_hierarchy"}', 'pending', NOW());
NOTIFY task_geocoding;
EOF
```

---

### Method 3: Manual SQL Commands

**Step-by-step SQL approach:**

```bash
PGPASSWORD="<DB_PASSWORD from .env.prod>" psql -h localhost -U postgres -d rightmove_scraper << 'EOF'

-- 1. Check current status
SELECT
    COUNT(*) as total,
    COUNT(place_id) as linked,
    COUNT(*) - COUNT(place_id) as unlinked
FROM addresses;

-- 2. Create missing postcodes
INSERT INTO places (name, place_type, parent_id)
SELECT DISTINCT postcode, 'postcode', NULL
FROM addresses
WHERE postcode IS NOT NULL
  AND postcode NOT IN (SELECT name FROM places WHERE place_type = 'postcode')
ON CONFLICT (name, place_type) DO NOTHING;

-- 3. Link addresses to postcodes
UPDATE addresses a
SET place_id = p.id
FROM places p
WHERE a.postcode = p.name
  AND p.place_type = 'postcode'
  AND a.place_id IS NULL;

-- 4. Verify
SELECT
    COUNT(*) as total,
    COUNT(place_id) as linked,
    ROUND(100.0 * COUNT(place_id) / COUNT(*), 2) as percentage
FROM addresses;

EOF
```

---

## Verification

### Check Results

**After running the fix:**

```bash
PGPASSWORD="<DB_PASSWORD from .env.prod>" psql -h localhost -U postgres -d rightmove_scraper << EOF

-- Overall status
SELECT
    COUNT(*) as total_addresses,
    COUNT(place_id) as linked_to_place,
    COUNT(*) - COUNT(place_id) as still_null,
    ROUND(100.0 * COUNT(place_id) / COUNT(*), 2) as link_percentage
FROM addresses;

-- Places breakdown
SELECT
    place_type,
    COUNT(*) as count,
    COUNT(parent_id) as with_parent
FROM places
GROUP BY place_type
ORDER BY place_type;

-- Sample linked addresses
SELECT
    a.full_address,
    a.postcode,
    p.name as place_name,
    p.place_type,
    p.parent_id IS NOT NULL as has_parent_hierarchy
FROM addresses a
JOIN places p ON a.place_id = p.id
LIMIT 10;

EOF
```

**Expected results:**
```
 total_addresses | linked_to_place | still_null | link_percentage
-----------------+-----------------+------------+----------------
            1268 |            1268 |          0 |          100.00

 place_type | count | with_parent
------------+-------+-------------
 county     |     3 |           0
 locality   |    45 |          45
 postcode   |   234 |           0  ← Will be filled by geocoding
 town       |    23 |          23
```

**Note:** Postcodes will have `with_parent = 0` initially. The geocoding task will fill in parent_id values.

---

### Watch Geocoding Build Hierarchy

**Monitor the geocoding worker:**

```bash
docker compose \
  --env-file .env.prod \
  -f docker-compose.yml \
  -f docker-compose.prod.yml \
  logs -f postgres_worker | grep -i geocod
```

**Expected logs:**
```
[postgres_worker_1] Received notification on channel: task_geocoding
[geocoding_worker] Building place hierarchy...
[geocoding_worker] Processing postcodes...
[geocoding_worker] Linking postcodes to localities/towns...
[geocoding_worker] Hierarchy complete
```

---

### Verify Hierarchy After Geocoding

**Check that postcodes now have parent_id:**

```bash
PGPASSWORD="<DB_PASSWORD from .env.prod>" psql -h localhost -U postgres -d rightmove_scraper << EOF

-- Check hierarchy completeness
SELECT
    place_type,
    COUNT(*) as total,
    COUNT(parent_id) as with_parent,
    COUNT(*) - COUNT(parent_id) as orphaned,
    ROUND(100.0 * COUNT(parent_id) / COUNT(*), 2) as parent_percentage
FROM places
GROUP BY place_type
ORDER BY
    CASE place_type
        WHEN 'county' THEN 1
        WHEN 'town' THEN 2
        WHEN 'locality' THEN 3
        WHEN 'postcode' THEN 4
    END;

-- Sample full hierarchy
SELECT
    a.full_address,
    county.name as county,
    town.name as town,
    locality.name as locality,
    postcode.name as postcode
FROM addresses a
JOIN places postcode ON a.place_id = postcode.id
LEFT JOIN places locality ON postcode.parent_id = locality.id AND locality.place_type = 'locality'
LEFT JOIN places town ON COALESCE(locality.parent_id, postcode.parent_id) = town.id AND town.place_type = 'town'
LEFT JOIN places county ON town.parent_id = county.id AND county.place_type = 'county'
WHERE postcode.place_type = 'postcode'
LIMIT 10;

EOF
```

---

## Troubleshooting

### Issue 1: Still Have NULL place_id After Running Script

**Check:**

```bash
# Find addresses with NULL place_id
PGPASSWORD="<DB_PASSWORD from .env.prod>" psql -h localhost -U postgres -d rightmove_scraper << EOF
SELECT
    id,
    full_address,
    postcode,
    place_id
FROM addresses
WHERE place_id IS NULL
LIMIT 10;
EOF
```

**Causes:**
1. Postcode is NULL or empty in addresses
2. Postcode format mismatch (spaces, case)
3. Constraint prevented postcode creation

**Solution:**
```bash
# Fix postcode formatting and retry
PGPASSWORD="<DB_PASSWORD from .env.prod>" psql -h localhost -U postgres -d rightmove_scraper << EOF

-- Standardize postcodes (uppercase, trim spaces)
UPDATE addresses
SET postcode = UPPER(TRIM(postcode))
WHERE postcode IS NOT NULL;

-- Retry linking
UPDATE addresses a
SET place_id = p.id
FROM places p
WHERE a.postcode = p.name
  AND p.place_type = 'postcode'
  AND a.place_id IS NULL;

EOF
```

---

### Issue 2: Geocoding Task Not Running

**Check task queue:**

```bash
PGPASSWORD="<DB_PASSWORD from .env.prod>" psql -h localhost -U postgres -d rightmove_scraper << EOF
SELECT * FROM task_queue
WHERE channel = 'task_geocoding'
ORDER BY created_at DESC
LIMIT 5;
EOF
```

**If status is 'pending' but not processing:**

```bash
# Check worker is listening
docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml logs postgres_worker | grep "Listening on channel: task_geocoding"

# Manually notify
PGPASSWORD="<DB_PASSWORD from .env.prod>" psql -h localhost -U postgres -d rightmove_scraper -c "NOTIFY task_geocoding;"

# Restart worker
docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml restart postgres_worker
```

---

### Issue 3: Postcodes Not Getting parent_id

**Check if geocoding logic exists:**

Look in `workers/geocoding.py` for hierarchy building logic. If missing, postcodes will remain with `parent_id = NULL`.

**Temporary workaround** (manual hierarchy from existing data):

```bash
PGPASSWORD="<DB_PASSWORD from .env.prod>" psql -h localhost -U postgres -d rightmove_scraper << EOF

-- Link postcodes to existing localities
UPDATE places p_postcode
SET parent_id = p_locality.id
FROM places p_locality
WHERE p_postcode.place_type = 'postcode'
  AND p_locality.place_type = 'locality'
  AND p_postcode.parent_id IS NULL
  AND EXISTS (
    SELECT 1 FROM addresses a
    WHERE a.place_id = p_postcode.id
      AND a.locality = p_locality.name
  );

-- Link remaining postcodes to towns
UPDATE places p_postcode
SET parent_id = p_town.id
FROM places p_town
WHERE p_postcode.place_type = 'postcode'
  AND p_town.place_type = 'town'
  AND p_postcode.parent_id IS NULL
  AND EXISTS (
    SELECT 1 FROM addresses a
    WHERE a.place_id = p_postcode.id
      AND a.town = p_town.name
  );

EOF
```

---

## Production Deployment Checklist

Before deploying to production:

- [ ] Backup database
- [ ] Test fix on local database first
- [ ] Verify worker is running on VPS
- [ ] Check no critical tasks are running
- [ ] Run fix script
- [ ] Verify all addresses have place_id
- [ ] Monitor geocoding task completion
- [ ] Verify place hierarchy is complete
- [ ] Test queries using places joins
- [ ] Check application still works correctly

---

## Rollback Plan

If something goes wrong:

```bash
# Restore from backup
PGPASSWORD="<DB_PASSWORD from .env.prod>" psql -h localhost -U postgres -d rightmove_scraper < backup_before_fix.sql

# Or manually clear place_id
PGPASSWORD="<DB_PASSWORD from .env.prod>" psql -h localhost -U postgres -d rightmove_scraper << EOF
UPDATE addresses SET place_id = NULL;
DELETE FROM places WHERE place_type = 'postcode' AND created_at > '2026-03-09';
EOF
```

---

## Integration with Regular Workflow

**After this fix, future addresses will automatically get place_id:**

1. Scraper creates property → address
2. Geocoding adds coordinates
3. **Place linking** (new step) assigns place_id
4. Done

**Update scraper or geocoding worker to include place linking logic.**

---

## Quick Commands Reference

```bash
# Deploy fix (automated)
./fix_address_place_links.sh

# Deploy fix (SQL)
psql -f db/migrate_fix_address_place_links.sql

# Check status
psql -c "SELECT COUNT(*), COUNT(place_id) FROM addresses;"

# Watch geocoding
docker compose logs -f postgres_worker | grep geocod

# Verify hierarchy
psql -c "SELECT place_type, COUNT(*), COUNT(parent_id) FROM places GROUP BY place_type;"
```

---

**Ready to deploy!** Use Method 1 (automated script) for the safest and easiest deployment.

---

**Created:** 2026-03-09
**Status:** Ready for deployment
**Tested:** Local only - needs VPS testing
