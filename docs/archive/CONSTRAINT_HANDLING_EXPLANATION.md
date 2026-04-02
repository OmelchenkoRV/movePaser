# How Migration Avoids Constraint Violations

## Your Question

**"How will constraints in the DB be avoided? Does it mean there will be postcodes linked to locality and town at the same time?"**

Great question! Let me explain exactly how constraints are handled.

---

## The Constraint

```sql
places_postcode_unique: UNIQUE (name, place_type) WHERE place_type = 'postcode'
```

**What it means:**
- Each postcode (e.g., "GU21 5DX") can exist **only once** in the places table
- You CANNOT have two rows with the same (name, place_type)
- Regardless of parent_id

**Example of what's NOT allowed:**
```
❌ Row 1: (name='GU21 5DX', place_type='postcode', parent_id=29)   # town parent
❌ Row 2: (name='GU21 5DX', place_type='postcode', parent_id=923)  # locality parent
                                                                    ^^^ CONSTRAINT VIOLATION
```

---

## How Migration Works (No Duplicates Created)

### Approach: UPDATE parent_id (Not INSERT)

The migration **modifies** the existing postcode row instead of creating a new one.

**Before migration:**
```sql
places table:
┌────┬──────────┬────────────┬───────────┐
│ id │   name   │ place_type │ parent_id │
├────┼──────────┼────────────┼───────────┤
│148 │ GU21 5DX │ postcode   │ 29        │  ← town parent (Woking)
└────┴──────────┴────────────┴───────────┘
```

**Migration runs:**
```sql
UPDATE places
SET parent_id = 923  -- Change to locality (Canalside)
WHERE id = 148;
```

**After migration:**
```sql
places table:
┌────┬──────────┬────────────┬───────────┐
│ id │   name   │ place_type │ parent_id │
├────┼──────────┼────────────┼───────────┤
│148 │ GU21 5DX │ postcode   │ 923       │  ← locality parent (Canalside)
└────┴──────────┴────────────┴───────────┘
```

**Result:**
- ✅ Same row (id=148)
- ✅ Same postcode name ("GU21 5DX")
- ✅ Only parent_id changed (29 → 923)
- ✅ No constraint violation
- ✅ No duplicate created

---

## Visual Comparison

### ❌ WRONG Approach (Would Violate Constraint)

```
Step 1: Insert new postcode with locality parent
INSERT INTO places (name, place_type, parent_id)
VALUES ('GU21 5DX', 'postcode', 923);  -- ❌ ERROR: Duplicate!

ERROR: duplicate key value violates unique constraint "places_postcode_unique"
DETAIL: Key (name, place_type)=(GU21 5DX, postcode) already exists.
```

### ✅ CORRECT Approach (Our Migration)

```
Step 1: Update existing postcode's parent_id
UPDATE places
SET parent_id = 923  -- Change from town to locality
WHERE id = 148;      -- Same row, just modify parent_id

✓ Success: 1 row updated
```

---

## Detailed Migration Flow

### Phase 1: Create Missing Localities

```sql
-- Create locality "Canalside" if it doesn't exist
INSERT INTO places (name, place_type, parent_id)
VALUES ('Canalside', 'locality', 29)  -- parent is Woking town
ON CONFLICT DO NOTHING;
-- Result: locality id=923
```

**places table after Phase 1:**
```
┌─────┬────────────┬────────────┬───────────┐
│  id │    name    │ place_type │ parent_id │
├─────┼────────────┼────────────┼───────────┤
│  29 │ Woking     │ town       │ 4         │
│ 923 │ Canalside  │ locality   │ 29        │  ← newly created
│ 148 │ GU21 5DX   │ postcode   │ 29        │  ← still town parent
└─────┴────────────┴────────────┴───────────┘
```

### Phase 2: Update Postcode Parent

```sql
-- Change postcode parent from town → locality
UPDATE places
SET parent_id = 923
WHERE id = 148;
```

**places table after Phase 2:**
```
┌─────┬────────────┬────────────┬───────────┐
│  id │    name    │ place_type │ parent_id │
├─────┼────────────┼────────────┼───────────┤
│  29 │ Woking     │ town       │ 4         │
│ 923 │ Canalside  │ locality   │ 29        │
│ 148 │ GU21 5DX   │ postcode   │ 923       │  ← parent updated!
└─────┴────────────┴────────────┴───────────┘
```

### Phase 3: Addresses Remain Linked

```sql
-- Addresses table is NOT modified
-- Still references places.id=148
```

**addresses table (unchanged):**
```
┌──────┬────────────┬──────────────────────┬──────────┐
│  id  │  building  │  display_address     │ place_id │
├──────┼────────────┼──────────────────────┼──────────┤
│ 1074 │ Walton Rd  │ Walton Rd, Canalside │ 148      │  ← still links to same postcode
└──────┴────────────┴──────────────────────┴──────────┘
```

---

## Final Hierarchy

**Before:**
```
Surrey (county, id=4)
  └─ Woking (town, id=29)
       └─ GU21 5DX (postcode, id=148)  ← postcode directly under town
```

**After:**
```
Surrey (county, id=4)
  └─ Woking (town, id=29)
       └─ Canalside (locality, id=923)
            └─ GU21 5DX (postcode, id=148)  ← postcode now under locality
```

---

## Why No Duplicates?

| Scenario | What Happens | Constraint Safe? |
|----------|--------------|------------------|
| **UPDATE parent_id** | Modify existing row | ✅ Yes - same (name, place_type) |
| **INSERT new postcode** | Create duplicate row | ❌ No - violates unique constraint |
| **DELETE + INSERT** | Remove old, create new | ✅ Yes - but risky (foreign keys) |

**Our approach:** UPDATE only (safest)

---

## Alternative Approach: DELETE + Recreate

If we wanted to delete and recreate:

```sql
-- Step 1: Unlink addresses
UPDATE addresses SET place_id = NULL WHERE place_id = 148;

-- Step 2: Delete old postcode
DELETE FROM places WHERE id = 148;

-- Step 3: Re-geocode creates new postcode with locality parent
INSERT INTO places (name, place_type, parent_id)
VALUES ('GU21 5DX', 'postcode', 923)
RETURNING id;  -- Returns new id, e.g., 1500

-- Step 4: Link addresses to new postcode
UPDATE addresses SET place_id = 1500 WHERE ...;
```

**Problems with this approach:**
- ❌ Breaks referential integrity temporarily
- ❌ Changes postcode IDs (148 → 1500)
- ❌ Requires careful transaction management
- ❌ Risk of data loss if geocoding fails

**Our approach is better:**
- ✅ UPDATE preserves IDs
- ✅ No broken foreign keys
- ✅ Atomic operation
- ✅ Rollback-safe

---

## Summary

**Q: Will there be postcodes linked to locality and town at the same time?**

**A: No.** Each postcode exists as **one row** in the database. Migration changes that row's `parent_id` from town → locality. There are never two rows for the same postcode.

**Constraint handling:**
- ✅ No duplicates created
- ✅ Constraint always satisfied
- ✅ Only `parent_id` column changes
- ✅ Same postcode ID preserved
- ✅ Addresses remain linked correctly

**The key:** We **UPDATE** existing rows, not **INSERT** new ones.

---

**Created:** 2026-03-10
**Constraint:** `places_postcode_unique` fully respected throughout migration
