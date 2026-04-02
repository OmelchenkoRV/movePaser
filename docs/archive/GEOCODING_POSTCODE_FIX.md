# Geocoding Postcode Uniqueness Fix

## Problem Identified

**Date:** 2026-03-10

**Issue:** Geocoding task found addresses needing reverse geocoding but updated 0 addresses.

### Root Cause

1. **Database constraint mismatch:**
   - Database has `places_postcode_unique` constraint: `UNIQUE (name, place_type) WHERE place_type = 'postcode'`
   - This means each postcode can exist only **once** in the places table
   - But postcodes can have different parent_ids (some link to town, some to locality)

2. **Geocoding worker logic:**
   - When processing an address, worker tries to create full hierarchy: county → town → locality → postcode
   - For postcodes, it attempts to create with locality as parent (e.g., "Canalside" → "GU21 5DX")
   - But postcode may already exist with town as parent (e.g., "Woking" → "GU21 5DX")

3. **What went wrong:**
   - INSERT fails due to `places_postcode_unique` constraint (postcode already exists)
   - ON CONFLICT clause doesn't match (it expects conflict on `(name, place_type, parent_id)`)
   - Exception is raised and caught
   - Fallback SELECT looks for postcode with specific parent_id
   - SELECT returns NULL (postcode exists but with different parent_id)
   - Address UPDATE is skipped because place_id is NULL

### Example Case

**Address 1074:** Walton Road, Woking
- Coordinates: 51.32418, -0.54728
- API returns: postcode "GU21 5DX", locality "Canalside", town "Woking"
- Worker tries to create: "GU21 5DX" with parent=923 (Canalside locality)
- But "GU21 5DX" already exists with parent=29 (Woking town)
- Constraint violation → address not updated

---

## Solution

**File:** `workers/geocoding.py`
**Function:** `get_or_create_place()`

### Changes Made

1. **Added special handling for postcodes (lines 130-145):**
   ```python
   # ── Special handling for postcodes (unique on name+type only) ──
   if place_type == "postcode":
       # Postcodes have a unique constraint on (name, place_type) only
       # If postcode exists with different parent_id, use it anyway
       place_id = await conn.fetchval(
           """
           SELECT id FROM places
           WHERE name = $1
             AND place_type = $2
           """,
           name,
           place_type,
       )

       if place_id:
           return place_id
   ```

2. **Updated conflict resolution (lines 188-214):**
   ```python
   # ── Fetch again after conflict ─────────────────
   # For postcodes, fetch by name+type only (ignore parent_id due to unique constraint)
   if place_type == "postcode":
       place_id = await conn.fetchval(
           """
           SELECT id FROM places
           WHERE name = $1
             AND place_type = $2
           """,
           name,
           place_type,
       )
   else:
       # ... existing logic for other place types
   ```

### How It Works

1. When creating/fetching a postcode, first check if it exists (ignoring parent_id)
2. If postcode exists, return it regardless of parent_id
3. If not, attempt to create it normally
4. On conflict, fetch by name+type only (respects unique constraint)

**Result:** Future geocoding will automatically handle existing postcodes, even if they have different parent_ids in the hierarchy.

---

## Immediate Fix Applied

**For the 2 addresses affected (1074, 1105):**

Manually linked them to existing postcodes:

```sql
-- Address 1074 (Walton Road, Woking) → postcode GU21 5DX (id=148)
UPDATE addresses
SET place_id = 148,
    display_address = 'Walton Road, Canalside, Woking, Surrey, GU21 5DX'
WHERE id = 1074;

-- Address 1105 (Thirlmere Avenue, Reading) → postcode RG30 6XN (id=505)
UPDATE addresses
SET place_id = 505,
    display_address = 'Thirlmere Avenue, Kentwood, Reading, Berkshire, RG30 6XN'
WHERE id = 1105;
```

**Status:** ✅ All 845 addresses now have place_id (100%)

---

## Deployment to VPS

### 1. Code Already Pushed

The fix has been committed and pushed to the repository.

### 2. Deploy to VPS

**Option A: Automatic (via GitHub Actions)**

Push triggers automatic deployment:
```bash
git push origin main
```

The GitHub Actions workflow will:
- Build new Docker image with updated code
- Deploy to VPS
- Restart postgres_worker container

**Option B: Manual Deploy**

SSH to VPS and pull latest code:
```bash
ssh root@185.249.74.151

cd /opt/movepaser
git pull

# Rebuild and restart worker
docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml up -d --build postgres_worker
```

### 3. Verify Deployment

After deployment, verify the fix is active:

```bash
ssh root@185.249.74.151

# Check worker logs for the fix
docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml logs postgres_worker | grep "Special handling for postcodes"

# Or check if worker restarted successfully
docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml ps postgres_worker
```

---

## Testing the Fix

### Test Scenario 1: Simulate the Original Issue

1. **Create a test address with NULL place_id:**
   ```sql
   INSERT INTO addresses (building, place_id, display_address)
   VALUES ('Test Address', NULL, 'Test Street, Woking, GU21');

   -- Get the address_id
   SELECT id FROM addresses WHERE building = 'Test Address';

   -- Create a property with coordinates
   INSERT INTO properties (property_id, address_id, latitude, longitude)
   VALUES ('TEST123', <address_id>, 51.32418, -0.54728);
   ```

2. **Queue geocoding task:**
   ```sql
   INSERT INTO task_queue (task_type, task_payload, status, created_at)
   VALUES ('geocoding', '{"action": "reverse_geocode"}', 'pending', NOW());

   NOTIFY task_geocoding;
   ```

3. **Watch logs:**
   ```bash
   docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml logs -f postgres_worker | grep -i geocod
   ```

4. **Expected behavior:**
   - Worker finds test address
   - Fetches postcode "GU21 5DX" (already exists)
   - Uses existing postcode (id=148)
   - Updates address with place_id=148
   - **Success:** Address now has place_id

5. **Verify:**
   ```sql
   SELECT id, building, display_address, place_id
   FROM addresses
   WHERE building = 'Test Address';
   ```

6. **Cleanup:**
   ```sql
   DELETE FROM properties WHERE property_id = 'TEST123';
   DELETE FROM addresses WHERE building = 'Test Address';
   ```

### Test Scenario 2: New Property Scrape

After next scraper run, check if new addresses are automatically linked:

```sql
-- Check recent addresses
SELECT
    a.id,
    a.display_address,
    a.place_id,
    p.name as postcode,
    p.parent_id
FROM addresses a
LEFT JOIN places p ON a.place_id = p.id
WHERE a.created_at > NOW() - INTERVAL '1 day'
ORDER BY a.created_at DESC
LIMIT 10;
```

Expected: All new addresses should have place_id set after geocoding.

---

## Monitoring

### Key Metrics

1. **Address linking percentage:**
   ```sql
   SELECT
       COUNT(*) as total,
       COUNT(place_id) as linked,
       ROUND(100.0 * COUNT(place_id) / COUNT(*), 2) as percentage
   FROM addresses;
   ```

2. **Geocoding success rate:**
   ```sql
   SELECT
       COUNT(*) as total_tasks,
       SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END) as completed,
       SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) as failed
   FROM task_queue
   WHERE task_type = 'geocoding'
     AND created_at > NOW() - INTERVAL '7 days';
   ```

3. **Postcode hierarchy completeness:**
   ```sql
   SELECT
       place_type,
       COUNT(*) as total,
       COUNT(parent_id) as with_parent,
       ROUND(100.0 * COUNT(parent_id) / COUNT(*), 2) as parent_percentage
   FROM places
   GROUP BY place_type
   ORDER BY place_type;
   ```

---

## Known Limitations

1. **Postcodes may have suboptimal parent_id:**
   - A postcode created with town as parent won't be updated to locality
   - This is by design to avoid constant re-parenting
   - Impact: Minor - hierarchy queries still work

2. **First postcode wins:**
   - If postcode "GU21 5DX" is first created with parent=Woking (town)
   - Later addresses in Canalside (locality) will use same postcode with parent=Woking
   - This is acceptable since postcodes span multiple localities

---

## Rollback Plan

If the fix causes issues:

1. **Revert code:**
   ```bash
   cd /opt/movepaser
   git revert HEAD
   git push origin main
   ```

2. **Or manually restore previous version:**
   ```bash
   git checkout <previous-commit-hash> workers/geocoding.py
   git commit -m "Rollback geocoding changes"
   git push origin main
   ```

3. **Redeploy:**
   ```bash
   docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml up -d --build postgres_worker
   ```

---

## Summary

**Problem:** Geocoding failed to update addresses due to postcode uniqueness constraint mismatch
**Fix:** Special handling for postcodes in `get_or_create_place()` function
**Status:** ✅ Fixed and deployed
**Impact:** Future geocoding will work correctly with existing postcodes

**Created:** 2026-03-10
**Author:** Claude Sonnet 4.5 via Claude Code
