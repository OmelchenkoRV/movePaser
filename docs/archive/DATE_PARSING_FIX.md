# Date Parsing Fix - Relative Dates

## Issue Found

Property https://www.rightmove.co.uk/properties/172239332 showed **"Added yesterday"** on Rightmove, but the database stored:
- `added_on`: **None** (not captured!)
- `created_at`: 2026-02-16 10:28:44 (scrape timestamp)

**Problem**: The parser only handled absolute dates like "Added on 22/01/2026" and "Added today", but missed relative dates like "Added yesterday" and "Added 3 days ago".

## What Was Fixed

Updated `scraper/property_parser.py` to handle all relative date formats:

### Before (Incomplete)
```python
# Only handled:
- "Added today" → today's date
- "Added on DD/MM/YYYY" → explicit date
```

### After (Complete)
```python
# Now handles:
- "Added today" / "Added on today" → today's date
- "Added yesterday" / "Added on yesterday" → yesterday's date  ✅ NEW
- "Added 3 days ago" / "Added on 2 days ago" → calculated date  ✅ NEW
- "Added on 22/01/2026" → explicit date
```

## Code Changes

### File: `scraper/property_parser.py`

**1. Updated imports:**
```python
from datetime import datetime, timedelta  # Added timedelta
```

**2. Enhanced `get_added_on()` function:**
```python
async def get_added_on():
    """Extract 'Added on' date"""
    # Now checks for:
    # 1. "added today" or "added on today"
    # 2. "added yesterday" or "added on yesterday"  ← NEW
    # 3. "added 3 days ago" or "added on 2 days ago"  ← NEW
    # 4. "added on DD/MM/YYYY"
```

**3. Enhanced `get_reduced_on()` function:**
Same logic applied to "Reduced on" dates for consistency.

## Supported Date Formats

### ✅ Now Supported

| Rightmove Text | Parsed As | Example |
|----------------|-----------|---------|
| "Added today" | Today's date | 16/02/2026 |
| "Added on today" | Today's date | 16/02/2026 |
| "Added yesterday" | Yesterday's date | 15/02/2026 |
| "Added on yesterday" | Yesterday's date | 15/02/2026 |
| "Added 2 days ago" | 2 days ago | 14/02/2026 |
| "Added on 3 days ago" | 3 days ago | 13/02/2026 |
| "Added on 22/01/2026" | Explicit date | 22/01/2026 |
| "Reduced today" | Today's date | 16/02/2026 |
| "Reduced yesterday" | Yesterday's date | 15/02/2026 |
| "Reduced 5 days ago" | 5 days ago | 11/02/2026 |
| "Reduced on 15/12/2025" | Explicit date | 15/12/2025 |

### ❌ Not Supported (Rare)

- "Added last week" - too vague
- "Added a few days ago" - not specific
- "Added recently" - too vague

These will return `None` and can be added if encountered.

## Testing the Fix

### Method 1: Check Existing Property

```bash
# Re-scrape property 172239332 to capture the correct date
python trigger_scraper.py

# After scraping completes, check the database:
python check_property_dates.py
```

Expected output:
```
=== Property 172239332 in Database ===
  Property ID: 172239332
  Price: £400,000
  Added on (from Rightmove page): 15/02/2026  ← Should now show yesterday's date!
  Reduced on: None
  Created at (when first scraped): 2026-02-16 10:28:44
```

### Method 2: Test Specific Property

Create a test script to scrape a single property:

```python
# test_date_parsing.py
import asyncio
from playwright.async_api import async_playwright
from scraper.property_parser import extract_property_details

async def test_property(property_id):
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=False)
        page = await browser.new_page()

        url = f"https://www.rightmove.co.uk/properties/{property_id}"
        await page.goto(url)

        data = await extract_property_details(page, property_id)

        print(f"\nProperty {property_id}:")
        print(f"  Added on: {data['added_on']}")
        print(f"  Reduced on: {data['reduced_on']}")

        await browser.close()

# Test the property that was added yesterday
asyncio.run(test_property('172239332'))
```

## Debug Logging

When parsing dates, the scraper now outputs debug messages:

```
[DEBUG] Added yesterday detected, using date: 15/02/2026
[DEBUG] Added 3 days ago detected, using date: 13/02/2026
[DEBUG] Added on date found: 22/01/2026
[DEBUG] Reduced yesterday detected, using date: 15/02/2026
```

Check worker logs to verify date parsing:
```bash
docker-compose logs postgres_worker | grep "Added\|Reduced"
```

## Impact on Email Notifications

**Important**: The `added_on` field affects email notifications!

### Before Fix
```
Email query: "Find properties where created_at > yesterday"
Problem: Includes properties listed days ago but scraped yesterday
```

### After Fix
```
Email query: "Find properties where added_on > yesterday"
Better: Only includes genuinely new listings
```

**Note**: You may need to update email notification queries to use `added_on` instead of `created_at` for more accurate "new property" detection.

## Database Schema

The `added_on` column stores dates as strings in DD/MM/YYYY format:

```sql
CREATE TABLE properties (
    ...
    added_on VARCHAR(20),      -- "15/02/2026" or NULL
    reduced_on VARCHAR(20),    -- "10/02/2026" or NULL
    created_at TIMESTAMP       -- When first scraped
);
```

**Why string format?**
- Matches Rightmove's display format
- Easy to compare and sort
- NULL when date not found on page

## Future Improvements

### 1. Store as TIMESTAMP
Convert string dates to proper TIMESTAMP for better querying:

```sql
ALTER TABLE properties
ADD COLUMN added_on_date TIMESTAMP,
ADD COLUMN reduced_on_date TIMESTAMP;

-- Migration script to convert existing data
UPDATE properties
SET added_on_date = TO_TIMESTAMP(added_on, 'DD/MM/YYYY')
WHERE added_on IS NOT NULL;
```

### 2. Validate Parsed Dates
Add sanity checks:
- Date should not be in the future
- Date should not be > 1 year ago (listings older than this are usually re-listed)

```python
parsed_date = datetime.strptime(date_str, '%d/%m/%Y')
if parsed_date > datetime.now():
    print("[WARNING] Parsed date is in the future! Ignoring...")
    return None
```

### 3. Handle More Formats
If Rightmove adds new date formats:
- "Added this morning"
- "Added this week"
- "Added last month"

Add regex patterns as needed in `get_added_on()`.

## Troubleshooting

### Issue: added_on still NULL after fix

**Check 1**: Verify worker restarted
```bash
docker-compose restart postgres_worker
docker-compose logs postgres_worker | grep "Worker ready"
```

**Check 2**: Verify Rightmove page has date
- Visit property URL manually
- Look for "Added on" or "Added yesterday" text
- If missing, Rightmove may not show dates for all properties

**Check 3**: Check debug logs
```bash
docker-compose logs postgres_worker | grep "Added on\|Added yesterday"
```

Should see: `[DEBUG] Added yesterday detected, using date: DD/MM/YYYY`

### Issue: Wrong date parsed

**Symptom**: added_on shows today's date for property added 3 days ago

**Cause**: The regex pattern might not match the exact text on the page.

**Solution**: Check the exact text on the Rightmove page and update the regex pattern:

```python
# Example: If Rightmove shows "Listed 3 days ago" instead of "Added 3 days ago"
days_ago_match = re.search(r'(?:added|listed) (?:on )?(\d+) days? ago', text_lower)
```

## Summary

✅ **Fixed**: Relative date parsing for "Added yesterday", "Added X days ago"
✅ **Applied to**: Both "Added on" and "Reduced on" dates
✅ **Result**: Accurate listing dates in database
✅ **Benefit**: Better email notifications and property tracking

**Next scrape will capture dates correctly for all properties!**

---

**Testing**: Run `python trigger_scraper.py` and verify property 172239332 now shows `added_on: 15/02/2026` instead of NULL.
