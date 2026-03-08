# NULL place_id in Addresses - Summary

## Results

**Total addresses with NULL place_id**: 14 initially → 9 remaining

### Fixed: 5 addresses

1. **Address 916** - Chertsey Rise, Stevenage, SG2
   - Linked to Stevenage (place_id 27)

2. **Address 927** - Holly Leys, Stevenage, SG2
   - Linked to Stevenage (place_id 27)

3. **Address 928** - Blandford Road, Reading, RG2
   - Linked to Reading (place_id 180)

4. **Address 934** - Kirk Place, Chelmer Village, Chelmsford, CM2
   - Linked to Chelmsford (place_id 154)

5. **Address 936** - Marymead Drive, Stevenage, SG2 8AG
   - Linked to SG2 8AG postcode (place_id 1669)

### Duplicate Found: 1 address

- **Address 921** - Poole Close, Tilehurst, Reading
  - Cannot link to Tilehurst (place_id 756)
  - **Reason**: Address with (building="Poole Close", place_id=756) already exists
  - **Action**: This is likely a duplicate address that can be removed or merged

### Remaining NULL: 9 addresses

These addresses have incomplete display addresses (only town names, no full postcodes):

1. **Address 918** - Ripon Road, Stevenage
2. **Address 920** - Blenheim Road, Reading
3. **Address 924** - Noakes Avenue, Chelmsford
4. **Address 933** - Stablecroft, Chelmsford, Essex, CM1 (partial postcode)
5. **Address 941** - Surrey Road, Reading
6. **Address 943** - Bedwell Crescent, Stevenage
7. **Address 945** - Warwick Road, Stevenage
8. **Address 949** - Elm Lodge Avenue, Reading
9. **Address 921** - Poole Close, Tilehurst, Reading (duplicate)

## Why These Couldn't Be Fixed

The display addresses are incomplete - they only contain:
- Street name + Town (e.g., "Ripon Road, Stevenage")

But no full postcodes are in the places table for partial matches like:
- "Stevenage" (town) exists
- But "Ripon Road" (street) doesn't match any place

## Recommended Actions

### Option 1: Run Geocoding (Recommended)

Run geocoding to get full address details including postcodes:

```bash
python -c "import asyncio; from workers.task_queue import trigger_geocoding; asyncio.run(trigger_geocoding())"
```

This will:
1. Find properties using these addresses
2. Extract full postcodes from properties
3. Geocode postcodes to get place hierarchy
4. Link addresses to proper places

### Option 2: Remove Duplicate Address

Address 921 is a duplicate. Check if it's used by properties:

```sql
SELECT property_id
FROM properties
WHERE address_id = 921;
```

If no properties use it (orphan address):
```sql
DELETE FROM addresses WHERE id = 921;
```

If properties use it, reassign to the existing address:
```sql
-- Find the existing address with same building+place_id
SELECT id FROM addresses WHERE building = 'Poole Close' AND place_id = 756;

-- Reassign properties to the correct address
UPDATE properties
SET address_id = <correct_address_id>
WHERE address_id = 921;

-- Delete the duplicate
DELETE FROM addresses WHERE id = 921;
```

### Option 3: Manual Geocoding for Remaining 8

For each remaining address, manually lookup and create place entries:

1. Find the property using this address
2. Get the full postcode from property
3. Run geocoding for that postcode
4. Link address to the newly created place

## Schema Insight

**addresses Table**:
```sql
CREATE TABLE addresses (
    id SERIAL PRIMARY KEY,
    building TEXT,
    place_id INTEGER REFERENCES places(id),
    display_address TEXT,
    created_at TIMESTAMP,
    UNIQUE(building, place_id)  -- Prevents duplicates!
);
```

**places Table**:
```sql
CREATE TABLE places (
    id SERIAL PRIMARY KEY,
    name TEXT,
    place_type ENUM('county', 'town', 'locality', 'postcode'),
    parent_id INTEGER REFERENCES places(id),
    created_at TIMESTAMP,
    UNIQUE(name, place_type, parent_id)
);
```

The `UNIQUE(building, place_id)` constraint is why address 921 couldn't be updated - it would create a duplicate.

## Next Steps

1. **Run geocoding** to populate missing places:
   ```bash
   python trigger_geocoding.py
   ```

2. **Re-run the fix script** after geocoding:
   ```bash
   python fix_null_place_id_final.py
   ```

3. **Handle duplicate address 921** (merge or delete)

4. **Verify all addresses have place_id**:
   ```sql
   SELECT COUNT(*) FROM addresses WHERE place_id IS NULL;
   -- Should be 0 (or just the duplicate)
   ```

## Status

✅ **Fixed**: 4 addresses
⚠️ **Duplicate**: 1 address (needs manual action)
❌ **Remaining**: 9 addresses (need geocoding)

**Total**: 14 addresses with NULL place_id found
**Progress**: 28% fixed (4/14), 64% need geocoding (9/14), 7% duplicate (1/14)
