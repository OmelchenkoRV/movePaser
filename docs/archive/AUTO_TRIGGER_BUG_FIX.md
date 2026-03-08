# Auto-Trigger Email Notification - Bug Fix

## Problem Summary

Email notifications were not being sent automatically after scraping and geocoding completed.

## Root Cause Analysis

### Investigation Path

1. **Initial suspicion**: Checked `trigger_scraper()` and `trigger_geocoding()` functions
   - Fixed these to pass explicit flags in payloads
   - ✅ This fixed scraper → geocoding chain

2. **Deeper issue found**: Scraper handler was bypassing the fix
   - **workers/task_handlers.py:48** was calling `enqueue_task()` directly with empty payload `{}`
   - This bypassed the `trigger_geocoding()` function entirely
   - ❌ Geocoding task had no `auto_trigger_email` flag

## The Bug

### workers/task_handlers.py (Line 48)

**Before (BROKEN)**:
```python
if auto_trigger:
    from workers.task_queue import enqueue_task
    geocoding_task_id = await enqueue_task('geocoding', {})  # ❌ Empty payload!
    print(f"[SCRAPER HANDLER] ✓ Triggered geocoding task #{geocoding_task_id}")
```

**After (FIXED)**:
```python
if auto_trigger:
    from workers.task_queue import enqueue_task
    geocoding_task_id = await enqueue_task('geocoding', {'auto_trigger_email': True})  # ✅ Flag added
    print(f"[SCRAPER HANDLER] ✓ Triggered geocoding task #{geocoding_task_id}")
```

## Evidence

### Task #50 (Geocoding) - Empty Payload
```python
python check_geocoding_payload.py
```

**Output**:
```
Geocoding Task #50:
  Status: completed
  Created: 2026-02-16 16:13:42.061245+00:00
  Payload: {}  # ❌ No auto_trigger_email flag!

  Parsed payload:
  # Empty - no keys found
```

### Expected Payload (After Fix)
```json
{
  "auto_trigger_email": true
}
```

## Complete Fix Summary

### Files Modified

1. **workers/task_queue.py** (Lines 362, 386)
   - `trigger_scraper()`: Added `{'auto_trigger_geocoding': True}` to payload
   - `trigger_geocoding()`: Added `{'auto_trigger_email': True}` to payload

2. **workers/task_handlers.py** (Line 48)
   - Scraper handler: Changed `enqueue_task('geocoding', {})`
   - To: `enqueue_task('geocoding', {'auto_trigger_email': True})`

## Task Chain Flow (After Fix)

```
User Triggers Scraper
       ↓
┌──────────────────────────────────────────────────────────────┐
│ Task #1: Scraper                                              │
│ Payload: {'auto_trigger_geocoding': True}                    │
│                                                               │
│ → scraper_handler() runs                                     │
│ → Checks auto_trigger = payload.get('auto_trigger_geocoding')│
│ → auto_trigger = True ✓                                      │
│ → Calls enqueue_task('geocoding', {'auto_trigger_email': True})│
└──────────────────────────────────────────────────────────────┘
       ↓
┌──────────────────────────────────────────────────────────────┐
│ Task #2: Geocoding                                            │
│ Payload: {'auto_trigger_email': True}  ✅ Flag present!     │
│                                                               │
│ → geocoding_handler() runs                                   │
│ → Checks auto_trigger = payload.get('auto_trigger_email')    │
│ → auto_trigger = True ✓                                      │
│ → Calls enqueue_task('email', {'minutes': 1440}, priority=5) │
└──────────────────────────────────────────────────────────────┘
       ↓
┌──────────────────────────────────────────────────────────────┐
│ Task #3: Email                                                │
│ Payload: {'minutes': 1440}                                   │
│                                                               │
│ → email_handler() runs                                       │
│ → Sends email notification with properties from last 24h     │
│ → ✅ Email sent!                                             │
└──────────────────────────────────────────────────────────────┘
```

## How to Test

### 1. Trigger a New Scraper Run
```bash
python trigger_scraper.py
```

### 2. Monitor Logs
```bash
docker-compose logs -f postgres_worker | findstr /C:"SCRAPER HANDLER" /C:"GEOCODING HANDLER" /C:"EMAIL HANDLER" /C:"Triggered"
```

### 3. Expected Output
```
[SCRAPER HANDLER] Starting Rightmove scraper...
[SCRAPER HANDLER] ✓ Scraping completed successfully
[SCRAPER HANDLER] ✓ Triggered geocoding task #51

[GEOCODING HANDLER] Starting reverse geocoding...
[GEOCODING HANDLER] ✓ Geocoding completed
[GEOCODING HANDLER] ✓ Triggered email notification task #52

[EMAIL HANDLER] Sending email for properties from last 1440 minutes...
[EMAIL HANDLER] ✓ Email sent
```

### 4. Verify Email Task in Database
```bash
python check_all_tasks.py
```

You should see:
```
Task #51: geocoding    - completed    (timestamp)
Task #52: email        - completed    (timestamp)
```

### 5. Check Email Received
Check your inbox for email with subject like:
"24 New Properties on Rightmove"

## Why This Bug Happened

The handler was calling `enqueue_task()` directly instead of using the convenience wrapper `trigger_geocoding()`. This created two code paths:

1. **Manual trigger** (via `trigger_geocoding()`) → ✅ Had the flag
2. **Auto-trigger** (via handler's `enqueue_task()` call) → ❌ Missing the flag

The fix ensures both paths include the necessary payload flag.

## Status

✅ **Fixed and deployed** (2026-02-16 16:30 UTC)
- Worker restarted with updated code
- Ready to test on next scraper run

---

**Next scraper run will automatically trigger geocoding → email chain** 🎉
