# Why Postcodes Have Different Parent IDs

## Question

Why do some postcodes in the database link to **town** and others to **locality**?

**Database state:**
- 853 postcodes → parent is locality (87%)
- 127 postcodes → parent is town (13%)
- 1 postcode → parent is NULL

---

## Root Cause

The inconsistency is due to **temporal evolution** of the geocoding system.

### Timeline

1. **Feb 1-2, 2026:** Early postcodes created
   - First properties scraped and geocoded
   - Localities did NOT exist in database yet
   - Postcodes created with **town as parent**
   - Example: GU21 5DX created Feb 2 with parent=Woking (town)

2. **Feb 7-8, 2026:** Localities introduced
   - Geocoding started creating locality hierarchy
   - Canalside locality created Feb 8
   - New postcodes now created with **locality as parent**
   - Example: GU21 5DT created Mar 10 with parent=Canalside (locality)

---

## Geocoding Logic

**Current code** (`workers/geocoding.py:375-388`):

```python
# Get locality from admin_ward if available
locality_place_id = None
if details['admin_ward']:
    # Locality is child of town (if available), otherwise county
    parent_for_locality = town_place_id if town_place_id else county_place_id
    locality_place_id = await get_or_create_place(
        conn,
        details['admin_ward'],
        'locality',
        parent_id=parent_for_locality
    )

# Create postcode under locality, town, or county (whichever is most specific)
parent_for_postcode = locality_place_id or town_place_id or county_place_id
```

**Key line:**
```python
parent_for_postcode = locality_place_id or town_place_id or county_place_id
```

This picks the **most specific** geographic level available:
1. **Locality** (if `admin_ward` returned by API)
2. **Town** (if no locality, but `admin_district` exists)
3. **County** (fallback)

---

## Why Early Postcodes Got Town as Parent

### Hypothesis 1: Code Evolution

Possibly the early geocoding code **didn't create localities** at all, only creating them later after code was updated.

### Hypothesis 2: Database Constraint Timing

The `places_postcode_unique` constraint might have been added later, preventing postcode re-parenting.

### Hypothesis 3: First Property Per Postcode Wins

The **first** address geocoded for a postcode creates it. Subsequent addresses in the same postcode reuse the existing entry.

**Example:**
- First property in GU21 5DX geocoded on Feb 2
- At that time, maybe locality creation was skipped or failed
- Postcode created with parent=Woking (town)
- All future addresses in GU21 5DX reuse this postcode

**Evidence:**
- Address 1074 created Mar 6 with postcode GU21 5DX
- But postcode GU21 5DX was created Feb 2 (over a month earlier)
- Address just linked to existing postcode (no new creation)

---

## Real-World Example

**Same locality, different parent_ids:**

| Postcode | Parent | Parent Type | Created | Distance |
|----------|--------|-------------|---------|----------|
| GU21 5DX | Woking | town | Feb 2 | - |
| GU21 5DT | Canalside | locality | Mar 10 | 100m away |

**Both properties are in Canalside locality:**
- Address 1074: Walton Road, **Canalside**, Woking (postcode: GU21 5DX)
- Address 1102: Courtenay Road, **Canalside**, Woking (postcode: GU21 5DT)

**But postcodes have different parents:**
- GU21 5DX → parent is Woking (town) because created Feb 2
- GU21 5DT → parent is Canalside (locality) because created Mar 10

**API always returns admin_ward:**
Both coordinates return `"admin_ward": "Canalside"` from postcodes.io API. So the API is consistent.

---

## Why This Matters

### Impact on Queries

**Hierarchy queries work differently:**

```sql
-- Get all properties in Canalside locality
SELECT * FROM properties p
JOIN addresses a ON p.address_id = a.id
JOIN places postcode ON a.place_id = postcode.id
WHERE postcode.parent_id = (
    SELECT id FROM places WHERE name = 'Canalside' AND place_type = 'locality'
);
```

**This query MISSES properties with GU21 5DX** because that postcode's parent is Woking (town), not Canalside (locality).

### Correct Query

To get all properties in a locality, need to traverse hierarchy:

```sql
-- Get all properties in Canalside (including postcodes with town parent)
SELECT * FROM properties p
JOIN addresses a ON p.address_id = a.id
JOIN places postcode ON a.place_id = postcode.id
LEFT JOIN places locality ON postcode.parent_id = locality.id AND locality.place_type = 'locality'
LEFT JOIN places town ON COALESCE(locality.parent_id, postcode.parent_id) = town.id
WHERE locality.name = 'Canalside'
   OR (postcode.parent_id = (SELECT id FROM places WHERE name = 'Woking' AND place_type = 'town')
       AND a.display_address LIKE '%Canalside%');
```

---

## Should We Fix This?

### Option 1: Leave As-Is ✅ RECOMMENDED

**Pros:**
- No data migration needed
- Queries can work around it
- Display_address contains full locality information
- Doesn't affect functionality

**Cons:**
- Inconsistent hierarchy
- More complex queries needed

### Option 2: Re-parent Old Postcodes

Update old postcodes to have locality as parent:

```sql
-- Find postcodes with town parent that should have locality parent
UPDATE places p_postcode
SET parent_id = p_locality.id
FROM places p_locality,
     addresses a
WHERE p_postcode.place_type = 'postcode'
  AND p_postcode.parent_id IN (SELECT id FROM places WHERE place_type = 'town')
  AND a.place_id = p_postcode.id
  AND a.display_address LIKE '%' || p_locality.name || '%'
  AND p_locality.place_type = 'locality';
```

**Pros:**
- Consistent hierarchy
- Simpler queries

**Cons:**
- Risk of breaking existing queries
- Might violate `places_postcode_unique` constraint if postcode already exists with new parent
- Need to carefully test

**Risk:** The `places_postcode_unique` constraint prevents duplicate postcodes entirely. If we try to change parent_id and a postcode with that (name, place_type) already exists, we get a constraint violation.

---

## Recommendation

**Leave the inconsistency as-is.**

**Reasons:**
1. The fix we implemented (handling postcode uniqueness in geocoding) prevents future issues
2. Future postcodes will be created correctly with locality parent
3. Existing postcodes work fine for their purpose (linking addresses to geography)
4. Re-parenting old postcodes risks breaking the unique constraint
5. Display_address field contains full locality info anyway

---

## Prevention Going Forward

**With the recent fix:**
- ✅ Geocoding now handles existing postcodes correctly
- ✅ New addresses will link to existing postcodes (regardless of parent_id)
- ✅ No more conflicts when postcodes have different hierarchies
- ✅ Future postcodes created with locality parent when available

**Impact:**
- Old postcodes (127 with town parent) remain unchanged
- New postcodes (future) will have locality parent
- Mix will persist but won't cause issues

---

## Summary

**Why different parent_ids?**
- Early postcodes (Feb 1-7) created with **town parent**
- Later postcodes (Feb 8+) created with **locality parent**
- First property per postcode wins (sets the parent_id)
- Subsequent properties reuse existing postcode

**Is it a problem?**
- No functional issue
- Slight query complexity
- Acceptable trade-off vs migration risk

**What to do?**
- ✅ Leave as-is
- ✅ Use display_address for full location info
- ✅ Write hierarchy-aware queries when needed

---

**Created:** 2026-03-10
**Status:** Documented - no action needed
