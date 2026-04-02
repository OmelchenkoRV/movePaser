## Postcode Parent Migration - Corrected Strategy

## Why Previous Approach Was Wrong ❌

### Initial Flawed Approach

**What I tried:**
```sql
-- Extract locality from display_address
split_part(a.display_address, ', ', 2) as locality_name
```

**Why this is WRONG:**

1. **display_address comes from property site (Rightmove)**
   - Not administrative data
   - Marketing names, not official localities
   - Often incomplete or missing locality
   - Example: "Walton Road, Woking, Surrey" (no locality!)

2. **Not the source of truth**
   - You already decided: **postcodes.io is the authoritative source**
   - display_address is for display purposes only
   - Should not be used to build administrative hierarchy

3. **Inconsistent formatting**
   - Sometimes: "Building, Locality, Town, County, Postcode"
   - Sometimes: "Building, Town, County, Postcode" (locality missing!)
   - Sometimes: "Building, Neighborhood, Town" (neighborhood ≠ admin_ward)

---

## Correct Approach ✅

### Source of Truth: postcodes.io API

**The ONLY authoritative source for administrative hierarchy:**

```
postcodes.io response:
{
  "postcode": "GU21 5DX",
  "admin_county": "Surrey",          // County
  "admin_district": "Woking",        // Town
  "admin_ward": "Canalside",         // Locality ← THIS IS THE SOURCE OF TRUTH
  "latitude": 51.324343,
  "longitude": -0.547154
}
```

### Migration Strategy

**Leverage existing geocoding worker:**

1. **Unlink addresses** from postcodes with town parent
   ```sql
   UPDATE addresses SET place_id = NULL WHERE ...
   ```

2. **Geocoding worker processes them:**
   - Finds addresses with NULL place_id
   - Gets coordinates from properties table
   - Calls postcodes.io API
   - Extracts **admin_ward** (locality)
   - Creates locality if doesn't exist
   - Finds existing postcode (our fix handles this!)
   - Links address to postcode

3. **Postcode parent_id updated:**
   - Worker's `get_or_create_place()` finds existing postcode
   - Returns existing postcode ID
   - Address gets linked
   - **But how does parent_id change?**

---

## Wait... Does This Actually Work?

### The Issue

You're right to question this! Let me trace through what actually happens:

**Current geocoding code** (`workers/geocoding.py:388-394`):
```python
parent_for_postcode = locality_place_id or town_place_id or county_place_id
postcode_place_id = await get_or_create_place(
    conn,
    postcode_value.strip().upper(),
    'postcode',
    parent_id=parent_for_postcode
)
```

**With our fix** (`workers/geocoding.py:130-145`):
```python
if place_type == "postcode":
    # Find existing postcode (ignore parent_id)
    place_id = await conn.fetchval(
        "SELECT id FROM places WHERE name = $1 AND place_type = $2",
        name, place_type
    )
    if place_id:
        return place_id  # Returns existing postcode
```

**Problem:**
- Worker finds postcode "GU21 5DX" (id=148, parent=29 town)
- Returns id=148
- Links address to id=148
- **Parent_id is STILL 29!** ❌

---

## The REAL Solution

### We Need to Update parent_id Too!

The geocoding worker fix allows it to **find** existing postcodes, but doesn't **update** their parent_id.

**Two options:**

### Option A: Enhance Geocoding Worker ✅ BEST

Update `get_or_create_place()` to also update parent_id for postcodes:

```python
if place_type == "postcode":
    # Find existing postcode
    existing_postcode = await conn.fetchrow(
        "SELECT id, parent_id FROM places WHERE name = $1 AND place_type = $2",
        name, place_type
    )

    if existing_postcode:
        # If parent_id is different, update it
        if existing_postcode['parent_id'] != parent_id:
            await conn.execute(
                "UPDATE places SET parent_id = $1, updated_at = NOW() WHERE id = $2",
                parent_id, existing_postcode['id']
            )
            print(f"[GEOCODING] Updated postcode {name} parent: {existing_postcode['parent_id']} → {parent_id}")

        return existing_postcode['id']
```

### Option B: Manual Migration Script

Simply UPDATE parent_id directly using coordinates:

```python
# Python script to migrate
import asyncpg
import aiohttp

async def migrate():
    conn = await asyncpg.connect(...)

    # Get postcodes with town parent
    postcodes = await conn.fetch("""
        SELECT pc.id, pc.name, a.id as address_id, p.latitude, p.longitude
        FROM places pc
        JOIN places parent ON pc.parent_id = parent.id AND parent.place_type = 'town'
        JOIN addresses a ON a.place_id = pc.id
        JOIN properties p ON p.address_id = a.id
        WHERE pc.place_type = 'postcode'
    """)

    for row in postcodes:
        # Call postcodes.io API
        url = f"https://api.postcodes.io/postcodes?lat={row['latitude']}&lon={row['longitude']}"
        async with aiohttp.ClientSession() as session:
            async with session.get(url) as response:
                data = await response.json()
                admin_ward = data['result'][0]['admin_ward']
                admin_district = data['result'][0]['admin_district']

                # Get or create locality
                locality_id = await get_or_create_place(conn, admin_ward, 'locality', town_id)

                # UPDATE postcode parent_id
                await conn.execute(
                    "UPDATE places SET parent_id = $1 WHERE id = $2",
                    locality_id, row['id']
                )
```

---

## Recommended Solution

### Implement Option A: Enhance Geocoding Worker

**File:** `workers/geocoding.py`

**Change `get_or_create_place()` function:**

1. For postcodes, check if existing
2. If exists with different parent_id → UPDATE it
3. Return postcode ID

**Benefits:**
- ✅ Future-proof - all future geocoding will update parent_id
- ✅ Fixes migration automatically
- ✅ No separate migration script needed
- ✅ Uses postcodes.io as source of truth

**Migration process:**
1. Deploy enhanced geocoding worker
2. Run: `UPDATE addresses SET place_id = NULL WHERE ...`
3. Queue geocoding task
4. Worker re-processes addresses
5. Worker updates postcode parent_id automatically
6. Done!

---

## Updated Migration Script

The corrected script (`db/migrate_postcode_parents_CORRECT.sql`):

1. Unlinks addresses from town-parent postcodes
2. Queues geocoding task
3. **Relies on enhanced geocoding worker** to update parent_id

**This only works if we enhance the worker first!**

---

## Summary

**Problem:** display_address is NOT the source of truth
**Solution:** Use postcodes.io API via geocoding worker
**Required:** Enhance `get_or_create_place()` to update postcode parent_id

**Next step:** Update geocoding worker to handle parent_id updates

---

**Created:** 2026-03-10
**Status:** Requires geocoding worker enhancement
