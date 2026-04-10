# Rightmove Property Scraper

A comprehensive property scraping and monitoring system for Rightmove.co.uk with automated geocoding, email notifications, and hierarchical location data.

## Features

- **Multi-URL Scraping**: Process multiple search criteria simultaneously with individual enable/disable flags
- **Crash-Safe Scraper V2**: Automatic browser restart every 75 properties, hash-based change detection, atomic property claiming
- **Snapshot-Based Tracking**: Historical price and status change tracking with content hashing
- **OFF THE MARKET Handling**: Distinguishes between completely removed properties and temporarily off-market properties
- **Automated Reverse Geocoding**: Convert coordinates to UK postcodes, counties, and localities using Postcodes.io API
- **Email Notifications**: Automated alerts for new properties via SMTP (Outlook, Gmail, Yahoo)
- **Hierarchical Places**: Normalized geographic data structure (County → Town → Locality → Postcode)
- **Worker System**: PostgreSQL LISTEN/NOTIFY queue with background task processing
- **Image Storage**: MinIO S3-compatible storage for property images with download utility
- **Property State Tracking**: Retry logic with exponential backoff, automatic crash recovery
- **Complete Audit Trail**: SHA-256 content hashing, every scrape attempt recorded

## Documentation

### Operational Guides
- **[Deployment Guide](docs/IONOS_DEPLOYMENT.md)** - Complete IONOS VPS deployment with CI/CD
- **[Scheduler Guide](docs/SCHEDULER_GUIDE.md)** - Task scheduling and automation
- **[Email Configuration](docs/IONOS_EMAIL_CONFIGURATION.md)** - SMTP setup and email notifications
- **[Database Backup & Restore](docs/DATABASE_BACKUP_RESTORE_GUIDE.md)** - Backup strategies and recovery
- **[Secrets Management](docs/SECRETS_MANAGEMENT_GUIDE.md)** - Security and configuration best practices

### Additional Resources
- **[Development History](DEVELOPMENT.md)** - Complete project evolution and phase documentation
- **[Database Documentation](db/README.md)** - Schema details and query examples
- **[Worker Documentation](workers/README.md)** - Worker system and task queue details

## Architecture

### System Overview

```
┌─────────────────┐         ┌──────────────┐         ┌─────────────────┐
│   Playwright    │────────▶│  PostgreSQL  │◀────────│  PG Workers     │
│   Scraper       │         │   Database   │  LISTEN │                 │
│                 │         │              │  NOTIFY │  - Scraper      │
│  - Multi-URL    │         │  - Properties│         │  - Geocoding    │
│  - Browser      │         │  - Snapshots │         │  - Email        │
│    automation   │         │  - Task Queue│         │  - Images       │
└─────────────────┘         └──────────────┘         └─────────────────┘
                                     │                        │
                            ┌──────────────┐                  │
                            │    MinIO     │◀─────────────────┘
                            │   (Images)   │
                            └──────────────┘
```

### Database Schema

#### Core Tables

**properties** - Property snapshots (immutable history)
```sql
- id (UUID, PK)
- property_id (VARCHAR) - Rightmove property ID
- url (TEXT)
- price (BIGINT)
- full_address (TEXT)
- address_line1 (TEXT)
- locality (VARCHAR)
- bedrooms (VARCHAR)
- bathrooms (VARCHAR)
- description (TEXT)
- added_on (VARCHAR) - Date property was listed
- reduced_on (VARCHAR) - Date price was reduced
- size (INTEGER) - Property size in sq ft or sq m (numeric value only)
- council_tax_band (VARCHAR) - UK council tax band (A-H)
- latitude (DECIMAL), longitude (DECIMAL) - Coordinates from Rightmove
- minio_images (JSONB) - Array of image URLs in MinIO
- created_at (TIMESTAMP) - Snapshot timestamp

Foreign keys:
- address_id -> addresses(id)
- town_id -> towns(id)
- county_id -> counties(id)
- postcode_id -> postcodes(id)
- offer_type_id -> offer_types(id)
- property_type_id -> property_types(id)
- status_id -> statuses(id)
- tenure_id -> tenure_types(id)

UNIQUE constraint: None (allows multiple snapshots per property)
Indices: property_id, town_id, created_at
```

**addresses** - Normalized address storage
```sql
- id (SERIAL, PK)
- building (TEXT) - Building name/number
- street (TEXT)
- display_address (TEXT) - Full formatted address
- created_at (TIMESTAMP)

Foreign keys:
- place_id -> places(id) - Links to town/locality in hierarchy
- postcode_id -> postcodes(id)

UNIQUE constraint: (building, place_id, postcode_id)
Purpose: Deduplicates addresses across properties
```

**places** - Hierarchical geographic structure
```sql
- id (SERIAL, PK)
- name (TEXT)
- place_type (TEXT) - CHECK: county|town|locality|postcode
- parent_id (INTEGER) - Self-reference, REFERENCES places(id) ON DELETE CASCADE
- created_at (TIMESTAMP)

UNIQUE constraint: (name, place_type, parent_id)

Example hierarchy:
  Surrey (county, parent_id=NULL)
    ├── Guildford (town, parent_id=4)
    │   ├── Park Barn (locality, parent_id=1) [optional]
    │   │   └── GU2 8DD (postcode, parent_id=locality_id)
    │   └── GU1 1HZ (postcode, parent_id=1)
    └── Epsom (town, parent_id=4)
        └── KT19 9HL (postcode, parent_id=24)

Note: Hierarchy is automatically maintained by geocoding worker
Constraint ensures no duplicate places at same level
```

**postcodes** - Normalized postcode storage
```sql
- id (SERIAL, PK)
- postcode (VARCHAR, UNIQUE)
- created_at (TIMESTAMP)
```

**towns** - Town normalization
```sql
- id (SERIAL, PK)
- name (VARCHAR, UNIQUE)
- created_at (TIMESTAMP)
```

**counties** - County normalization
```sql
- id (SERIAL, PK)
- name (VARCHAR, UNIQUE)
- created_at (TIMESTAMP)
```

**tenure_types** - Tenure normalization (Freehold/Leasehold)
```sql
- id (SERIAL, PK)
- name (VARCHAR, UNIQUE)
- created_at (TIMESTAMP)
```

**offer_types** - Price qualifiers (e.g., "Offers in Region of")
```sql
- id (SERIAL, PK)
- name (VARCHAR, UNIQUE)
- created_at (TIMESTAMP)
```

**property_types** - Property type normalization
```sql
- id (SERIAL, PK)
- name (VARCHAR, UNIQUE) - e.g., "Detached", "Semi-Detached", "Terraced"
- created_at (TIMESTAMP)
```

**statuses** - Status normalization
```sql
- id (SERIAL, PK)
- name (VARCHAR, UNIQUE) - e.g., "For Sale", "SOLD STC", "Under Offer"
- created_at (TIMESTAMP)
```

#### Snapshot Approach

Each scrape creates a new record **only if data changed**:

```
Property 169356884:
  Snapshot 1 (2026-01-30): £300,000, status=NULL, reduced_on=NULL
  Snapshot 2 (2026-01-31): £290,000, status=NULL, reduced_on=31/01/2026  ← Price dropped & reduced_on changed
  Snapshot 3 (2026-02-01): £290,000, status=SOLD STC, reduced_on=31/01/2026  ← Status changed
```

**Tracked fields** (trigger new snapshot):
- Price changes
- Status changes (e.g., "For Sale" → "SOLD STC")
- Offer type changes (e.g., "Guide Price" → "Offers Over")
- Reduced on date changes (price reduction tracking)

Benefits:
- Complete audit trail of all changes
- Price history tracking
- Price reduction tracking
- No data loss from updates
- Efficient (only saves when data changes)

### Worker System

**PostgreSQL LISTEN/NOTIFY** queue handles background tasks:

1. **Scraper Worker** (`workers/task_handlers.py`)
   - Runs scraping as background task in Docker container
   - Uses Playwright in headless mode (no GUI required)
   - Automatically triggers geocoding after completion
   - Parallel image downloads to MinIO

2. **Geocoding Worker** (`workers/task_handlers.py`)
   - Reverse geocoding using Postcodes.io API
   - Converts coordinates → full postcode + county + locality
   - Handles partial postcodes and unitary authorities
   - Deduplicates by coordinates (one API call per location)
   - **Automatically maintains hierarchical places table**

3. **Email Worker** (`workers/task_handlers.py`)
   - Sends notifications for new properties
   - Supports SMTP (Outlook, Gmail, Yahoo, Office 365)
   - HTML email templates with property details

**Task Queue Features**:
- PostgreSQL LISTEN/NOTIFY for real-time task notifications
- Atomic task claiming with `FOR UPDATE SKIP LOCKED`
- Exponential backoff retry logic (5, 10, 20 minutes)
- Complete audit trail in `processed_events` table
- Priority queue support

**Docker Configuration** (`Dockerfile`):
- Based on Python 3.11-slim for efficiency
- Includes Playwright browser (Chromium) and dependencies
- Pre-installed system libraries for headless browser operation
- PYTHONPATH configured for module imports

### Image Storage

**MinIO** (S3-compatible) stores property images:
- Organized by property ID
- Automatic deduplication
- Public access via presigned URLs
- Docker-based deployment

### Task Scheduler

**PostgreSQL-based scheduler** automates recurring tasks:
- Cron-style scheduling (minute, hour, day, month, weekday)
- Interval-based scheduling (every N seconds)
- Task chains (scraper → geocoding → email)
- No external dependencies (no cron needed)

**Default Schedule**:
- **Daily at 14:00**: Runs scraper
- **Auto-triggers**: Geocoding after scraper
- **Auto-triggers**: Email notification after geocoding
- **Fully automated**: No manual intervention needed

**Management**:
```bash
# List schedules
python manage_scheduler.py list

# Show schedule details
python manage_scheduler.py show daily_scraper_14:00

# Enable/disable
python manage_scheduler.py enable <name>
python manage_scheduler.py disable <name>

# Create custom daily schedule
python manage_scheduler.py create-daily morning_scraper 9 0 scraper --next-task geocoding
```

See [Scheduler Guide](docs/SCHEDULER_GUIDE.md) for detailed documentation.

## Key Features Explained

### Crash-Safe Scraper V2

The scraper includes advanced reliability features:

**Automatic Browser Restart**
- Restarts browser every 75 properties
- Prevents memory crashes on large scrapes (252+ properties)
- Minimal overhead (~2-3 seconds per restart)
- Expected 100% success rate vs 62% before

**Hash-Based Change Detection**
- Only scrapes when property data actually changed
- 10x faster than always scraping
- SHA-256 content hashing
- Reduces unnecessary database writes

**Atomic Property Claiming**
- Multiple workers won't scrape same property
- Prevents duplicate scraping
- Database-level locking
- Safe for parallel execution

**Auto-Recovery**
- Stuck scrapes auto-reset after 30 minutes
- Retry logic with exponential backoff (max 5 retries)
- Complete audit trail in `property_scrapes` table
- Failure pattern detection

### OFF THE MARKET Handling

The system distinguishes between two types of property removal:

**State 1: "removed"** - Property completely gone
- No details available
- Returns NULL for all fields
- Stops monitoring (no point continuing)
- Database: `status = "removed"`, `removed = True`

**State 2: "OFF THE MARKET"** - Details still present
- Has removal banner BUT full data available
- Scrapes all details (price, address, images)
- Continues monitoring (may return to market)
- Database: `status = "OFF THE MARKET"`, `removed = False`

**Why This Matters:**
- Preserve valuable data even when off market
- Track when properties go off/on market
- Understand market dynamics
- No data loss

### Deduplication System

**Content Hashing**
- Checks entire snapshot history (not just latest)
- Prevents duplicate snapshots from overlapping searches
- Works across multiple search URLs
- SHA-256 for integrity

**Example:**
```
Search URL 1: Guildford 3+ beds → finds property 169356884
Search URL 2: Surrey £300k-£400k → finds same property 169356884
Result: Only ONE snapshot created (hash matches)
```

### Property State Tracking

Manages scraping lifecycle for each property:

**States:**
- `idle` - Ready to scrape
- `pending` - Currently being scraped
- `completed` - Successfully scraped
- `failed` - Scrape failed (will retry)

**Features:**
- Exponential backoff (5 retries max)
- Automatic crash recovery (30 min timeout)
- Full history tracking
- Retry count tracking

### Property Scrapes Audit Trail

Complete record of every scrape attempt:

**Stored Data:**
- SHA-256 content hash
- Success/failure status
- Error messages
- Timestamp
- Full property data (for successful scrapes)

**Use Cases:**
- Change timeline analysis
- Failure pattern detection
- Data integrity verification
- Historical tracking

### Image Downloader Utility

Download property images from MinIO storage:

```bash
# List all properties with images
python download_property_images.py --list

# Download specific property
python download_property_images.py 146888285

# Custom output directory
python download_property_images.py 146888285 --output ./my_images
```

**Features:**
- Organized by property ID
- Creates directory structure automatically
- Shows download progress
- Handles missing images gracefully

## Quick Start

### 5-Minute Setup

1. **Start Services**
```bash
docker-compose up -d
```

2. **Run Scraper**
```bash
python trigger_scraper.py
```

3. **Check Status**
```bash
docker logs rightmove_worker --follow
```

### Quick Commands Reference

```bash
# Worker Management
python run_postgres_worker.py                # Start worker + scheduler
docker logs rightmove_worker --tail 50       # Check worker logs
docker-compose restart postgres_worker       # Restart worker

# Manual Task Triggers
python trigger_scraper.py                    # Run scraper now
python trigger_geocoding.py                  # Reverse geocode addresses
python trigger_email_notification.py --minutes 1440  # Email last 24hrs

# Scheduled Tasks (Automated)
python manage_scheduler.py list              # List all schedules
python manage_scheduler.py show daily_scraper_14:00  # Show schedule details
python manage_scheduler.py enable <name>     # Enable schedule
python manage_scheduler.py disable <name>    # Disable schedule

# Database
python show_final_state.py                   # Show latest properties
python check_coordinates_db.py               # Check coordinates

# Images
python download_property_images.py --list    # List all properties with images
python download_property_images.py 146888285 # Download images for property
```

### Quick Troubleshooting

**Code changes not applying in Docker?**
```bash
docker-compose build postgres_worker
docker-compose restart postgres_worker
```

**Worker not responding?**
```bash
docker logs rightmove_worker --tail 50
docker-compose restart postgres_worker
```

### Prerequisites

- Python 3.8+
- PostgreSQL 12+
- Docker & Docker Compose

### Installation

1. **Clone repository**
```bash
git clone <repository-url>
cd movePaser
```

2. **Install Python dependencies**
```bash
pip install -r requirements.txt
playwright install chromium
```

3. **Configure environment**
```bash
cp .env.example .env
# Edit .env with your settings
```

4. **Start Docker services**
```bash
docker-compose up -d
```

This starts:
- MinIO (port 9000)
- PostgreSQL worker

5. **Initialize database**
```bash
python -c "import asyncio; from db.database import DatabaseConnector; from db.config import DB_CONFIG; async def init(): db = DatabaseConnector(); await db.connect(**DB_CONFIG); await db.init_schema(); await db.disconnect(); asyncio.run(init())"
```

### Configuration

#### Search URLs

Edit `scraper/search_urls.py`:

```python
SEARCH_URLS = [
    {
        "url": "https://www.rightmove.co.uk/property-for-sale/find.html?...",
        "enabled": True,
        "description": "Guildford - 3+ beds, max £400k"
    },
    {
        "url": "https://www.rightmove.co.uk/property-to-rent/find.html?...",
        "enabled": True,
        "description": "Reading - Rentals"
    },
]

MAX_PAGES = 50  # Maximum pages per search
```

#### Email (Optional)

Edit `.env`:

```bash
# Gmail (recommended - requires App Password)
SMTP_HOST=smtp.gmail.com
SMTP_PORT=587
SMTP_USERNAME=your.email@gmail.com
SMTP_PASSWORD=your_gmail_app_password  # 16-character App Password
SMTP_USE_TLS=true
FROM_NAME=Rightmove Property Scraper
NOTIFICATION_EMAILS=recipient@gmail.com

# Alternative: Outlook/Hotmail (no App Password needed)
# SMTP_HOST=smtp-mail.outlook.com
# SMTP_PORT=587
# SMTP_USERNAME=your.email@outlook.com
# SMTP_PASSWORD=your_regular_password
```

**To get Gmail App Password:**
1. Enable 2-Step Verification: https://myaccount.google.com/security
2. Generate App Password: https://myaccount.google.com/apppasswords
3. Copy the 16-character password (no spaces)

## Usage

### Run Scraper Manually

```bash
python -m scraper.run_v2_pom
```

This will:
1. Scrape all enabled URLs using Page Object Model architecture
2. Save properties to database
3. Download images to MinIO
4. Show statistics

### Run Scraper via Worker (Recommended)

```bash
# Trigger scraper (auto-triggers geocoding)
python trigger_scraper.py

# Check status
python trigger_scraper.py --status <task_id>

# Monitor logs
docker logs rightmove_worker --follow
```

Automated workflow:
```
1. Scraper runs → Saves properties
2. Auto-triggers reverse geocoding
3. Updates postcodes, counties, localities
4. All done automatically!
```

### Reverse Geocoding

**Automatic** (when using worker):
- Triggered automatically after scraping
- Processes all properties with coordinates
- Updates postcode, county, locality fields

**Manual**:
```bash
python trigger_geocoding.py
```

### Email Notifications

```bash
# Send notification for properties from last 24 hours
python trigger_email_notification.py --minutes 1440

# Check task status
python trigger_email_notification.py --status <task_id>
```

### Query Database

```bash
# Show latest properties
python show_final_state.py

# Check places hierarchy
python check_places.py

# Check coordinates
python check_coordinates_db.py

# Check for duplicate snapshots
python check_snapshots.py

# Clean up duplicate snapshots (if any)
python cleanup_duplicate_snapshots.py
```

## Common Workflows

### Daily Automated Scraping

**Recommended: PostgreSQL Scheduler** (Built-in, no external dependencies)

The system includes a built-in PostgreSQL-based scheduler. By default, it runs scraper daily at 14:00 (2 PM), followed by geocoding and email notifications.

```bash
# Start worker with scheduler (already configured)
python run_postgres_worker.py

# Check current schedule
python manage_scheduler.py list

# Modify schedule time (example: change to 9 AM)
python manage_scheduler.py create-daily morning_scraper 9 0 scraper --next-task geocoding
```

**Alternative: External Scheduler**

If you prefer external scheduling:

**Linux/Mac (crontab)**:
```bash
# Run daily at 9 AM
0 9 * * * cd /path/to/movePaser && python trigger_scraper.py
```

**Windows (Task Scheduler)**:
- Create new task with trigger at 9 AM daily
- Action: `python C:\path\to\movePaser\trigger_scraper.py`

### Price Drop Monitoring

Query properties with price changes:

```sql
WITH ranked AS (
    SELECT property_id, price, created_at, reduced_on,
           LAG(price) OVER (PARTITION BY property_id ORDER BY created_at) as prev_price
    FROM properties
)
SELECT DISTINCT property_id, price, prev_price, reduced_on, created_at
FROM ranked
WHERE price < prev_price
ORDER BY created_at DESC;
```

Query properties by council tax band and size:

```sql
SELECT DISTINCT ON (property_id)
    property_id, full_address, price, bathrooms, bedrooms,
    size, council_tax_band, tenure
FROM properties
WHERE council_tax_band IN ('C', 'D')
  AND size > 1000
ORDER BY property_id, created_at DESC;
```

Query recently added properties:

```sql
SELECT property_id, full_address, price, added_on, reduced_on
FROM properties
WHERE added_on >= '01/02/2026'
ORDER BY added_on DESC;
```

### Geographic Analysis

Find all properties in a county (using hierarchical structure):

```sql
WITH RECURSIVE place_tree AS (
    SELECT id FROM places WHERE name = 'Surrey' AND place_type = 'county'
    UNION ALL
    SELECT p.id FROM places p
    INNER JOIN place_tree pt ON p.parent_id = pt.id
)
SELECT DISTINCT ON (p.property_id) p.*
FROM properties p
WHERE p.postcode_id IN (
    SELECT id FROM places WHERE id IN (SELECT id FROM place_tree) AND place_type = 'postcode'
)
ORDER BY p.property_id, p.created_at DESC;
```

## Data Model

### Hierarchical Places

The system uses a normalized hierarchical structure for geographic data:

```
County (parent_id = NULL)
  └── Town (parent_id = County.id)
      └── Locality (parent_id = Town.id) [optional]
          └── Postcode (parent_id = Town.id or Locality.id)
```

Example:
```
Surrey (county)
  └── Guildford (town)
      ├── GU1 1HZ (postcode)
      ├── GU1 2UN (postcode)
      └── GU2 8DD (postcode)
```

Benefits:
- No data duplication
- Easy hierarchical queries
- Flexible geographic aggregation
- Proper referential integrity

## Project Structure

```
movePaser/
├── scraper/                 # Scraping logic
│   ├── run_v2_pom.py       # Main scraper entry point (Page Object Model)
│   ├── pages/              # Page Object Model pages
│   ├── services/           # Service layer (state management, scraping logic)
│   ├── utils_pom/          # Utility functions (hash, URL extraction)
│   ├── property_parser.py  # HTML parsing and extraction
│   └── search_urls.py      # Search URL configuration
│
├── db/                      # Database layer
│   ├── database.py         # Connection and queries
│   ├── config.py           # Database configuration
│   ├── setup_database.sql  # Schema definition
│   └── queries.sql         # Useful SQL queries
│
├── workers/                 # PostgreSQL queue workers
│   ├── postgres_worker.py  # Worker implementation
│   ├── task_handlers.py    # Task handler functions
│   ├── task_queue.py       # Queue API
│   ├── geocoding.py        # Geocoding worker (Postcodes.io)
│   └── email_tasks.py      # Email worker (SMTP)
│
├── trigger_scraper.py       # CLI: Enqueue scraper task
├── trigger_geocoding.py     # CLI: Enqueue geocoding task
├── trigger_email_notification.py  # CLI: Enqueue email task
├── run_postgres_worker.py   # Start PostgreSQL worker
│
├── docker-compose.yml       # Docker services
├── Dockerfile               # Worker container
├── requirements.txt         # Python dependencies
└── .env                     # Configuration (not in git)
```

## API Integration

### Postcodes.io (Reverse Geocoding)

**Endpoint**: `https://api.postcodes.io/postcodes`

**Example Request**:
```
GET https://api.postcodes.io/postcodes?lat=51.3687&lon=-0.2757
```

**Response**:
```json
{
  "status": 200,
  "result": [{
    "postcode": "KT19 9PR",
    "admin_county": "Surrey",
    "admin_ward": "West Ewell"
  }]
}
```

**Features**:
- Free, no API key required
- Rate limit: ~600 requests/minute
- Handles unitary authorities (maps to ceremonial counties)
- Fallback for partial postcodes

## Troubleshooting

### Scraper Issues

**No properties found**:
- Check search URLs in `scraper/search_urls.py`
- Verify at least one URL has `enabled: True`
- Check Rightmove website is accessible

**Browser errors**:
```bash
playwright install chromium
```

### Database Issues

**Connection refused**:
```bash
# Check PostgreSQL is running
docker ps | grep postgres

# Check connection settings in .env
DB_HOST=localhost
DB_PORT=5432
```

**Schema not initialized**:
```bash
# Check if tables exist
psql -U postgres -d rightmove_scraper -c "\dt"

# Reinitialize schema
python -c "import asyncio; from db.database import DatabaseConnector; from db.config import DB_CONFIG; async def init(): db = DatabaseConnector(); await db.connect(**DB_CONFIG); await db.init_schema(); await db.disconnect(); asyncio.run(init())"
```

### Worker Issues

**Worker not processing tasks**:
```bash
# Check worker logs
docker logs rightmove_worker --tail 100

# Restart worker (note: use down/up to reload .env changes)
docker-compose down postgres_worker && docker-compose up -d postgres_worker

# Check task queue status
python -c "import asyncio; from workers.task_queue import get_queue_stats; asyncio.run(get_queue_stats())"
```

**Scraper worker fails immediately**:
- Check if Playwright browsers are installed in container:
  ```bash
  docker exec rightmove_worker playwright --version
  ```
- If missing, rebuild container:
  ```bash
  docker-compose build postgres_worker
  docker-compose up -d postgres_worker
  ```
- Check logs for specific errors:
  ```bash
  docker logs rightmove_worker --follow
  ```

**ModuleNotFoundError in worker**:
- Ensure `PYTHONPATH=/app` is set in Dockerfile
- Rebuild container after Dockerfile changes:
  ```bash
  docker-compose build postgres_worker
  docker-compose down postgres_worker && docker-compose up -d postgres_worker
  ```

**Geocoding fails**:
- Check internet connection (Postcodes.io API)
- Verify coordinates exist in database
- Check for partial postcodes (not supported by Postcodes.io)

### Email Issues

**Authentication failed (Gmail)**:
- **Enable 2-Step Verification** first: https://myaccount.google.com/security
- **Generate App Password**: https://myaccount.google.com/apppasswords
- Use the 16-character App Password (NOT your regular password)
- Remove spaces from the App Password when copying to `.env`
- Restart worker after updating: `docker-compose restart postgres_worker`

**Authentication failed (Outlook)**:
- Some Outlook accounts have SMTP disabled by Microsoft
- Use full email as username
- Try `smtp.office365.com` instead of `smtp-mail.outlook.com`
- Or switch to Gmail with App Password

**No emails received**:
- Check spam/junk folder
- Verify `NOTIFICATION_EMAILS` in `.env`
- Check worker logs: `docker logs rightmove_worker --tail 50`
- Look for `[EMAIL-GMAIL] Sent to X recipients` confirmation

## Performance

### Scraping Speed
- ~2-3 properties/second
- ~100-150 properties/minute
- Parallel image downloads

### Database Queries
- Indexed on property_id, created_at, coordinates
- Snapshot queries use `DISTINCT ON` for latest data
- Hierarchical queries use recursive CTEs

### Worker Throughput
- Geocoding: ~10 locations/second (API rate limit)
- Email: Up to 300/day (Outlook), 500/day (Gmail)

## Extended Guides

### MinIO Image Downloader - Usage Guide

Script to download property images from MinIO object storage and save them locally as image files.

**File**: `download_property_images.py`

#### Quick Start

**List All Available Properties**
```bash
python download_property_images.py --list
```

**Download Images for a Specific Property**
```bash
python download_property_images.py 146888285
```

**Custom Output Directory**
```bash
python download_property_images.py 146888285 --output ./my_images
```

#### Arguments

| Argument | Short | Description | Example |
|----------|-------|-------------|---------|
| `property_id` | - | Property ID to download (required) | `146888285` |
| `--output` | `-o` | Output directory (default: `./property_images`) | `--output ./downloads` |
| `--list` | `-l` | List all available properties | `--list` |
| `--detailed` | `-d` | Show detailed file info (use with `--list`) | `--list --detailed` |
| `--help` | `-h` | Show help message | `--help` |

### Scraping V2 - Quick Reference

**Setup**
```python
from db.property_state_v2 import PropertyStateManager
import asyncpg

pool = await asyncpg.create_pool(**DB_CONFIG)
manager = PropertyStateManager(pool)
```

**Phase 1: URL Discovery**
```python
# Insert single URL (idempotent)
await manager.insert_discovered_url(property_id, url)

# Batch insert (faster)
urls = [("123", "http://..."), ("456", "http://...")]
count = await manager.insert_discovered_urls_batch(urls)
```

**Phase 2: Scraping Loop**
```python
# On startup: Recover crashed scrapes
await manager.recover_crashed_scrapes()

# Main loop
while True:
    properties = await manager.get_properties_to_recheck(limit=50)

    for prop in properties:
        # Atomic claim
        claimed = await manager.claim_property(prop['property_id'])
        if not claimed:
            continue

        try:
            # Fast check
            new_hash = compute_hash(price, status)

            if new_hash == prop['scrape_hash']:
                await manager.mark_completed(prop['property_id'], new_hash)
                continue

            # Full scrape
            data = await full_scrape(prop['url'])
            await save_data(data)
            await manager.mark_completed(prop['property_id'], new_hash)
        except Exception as e:
            await manager.mark_failed(prop['property_id'], str(e))
```

**Status Values:**
- **idle**: Ready to scrape
- **pending**: Currently being scraped
- **completed**: Successfully scraped
- **failed**: Failed (will retry if retry_count < 5)

### Place Transition Rules - Quick Reference

**Which Rule to Use?**

| Scenario | Use This Rule | Why |
|----------|--------------|-----|
| Rightmove shows property in different town | **OVERRIDE** | Matches market expectations |
| Property on border, should appear in both searches | **PROMOTE** | Dual visibility for buyers |
| Want to show admin name + market name | **ALIAS** | Transparency & compliance |
| Analytics/reporting by region | **COLLAPSE** | Group for analysis |

**Current Implementation: OVERRIDE**
```
Canonical: North Hertfordshire
Market:    Stevenage ✓

Query "North Hertfordshire" → Nothing
Query "Stevenage" → Grampian Place ✓
```

**Real-World Example:**
- Great Ashby is in North Hertfordshire district
- Rightmove shows it in Stevenage searches
- Override rule transforms "North Hertfordshire" → "Stevenage" for market searches
- Result: Database matches Rightmove (294 properties)

---

## Security

- `.env` file in `.gitignore` (never committed)
- Database credentials in environment variables
- MinIO with access keys
- SMTP with TLS encryption
- No hardcoded secrets

## License

[MIT License](LICENSE.md)

## Contributing

1. Fork the repository
2. Create feature branch
3. Make changes with tests
4. Submit pull request

## Support

For issues and questions:
- Check documentation in project root
- Review troubleshooting section
- Check Docker logs for errors
- Verify configuration in `.env`


## Testing

### Unit Tests

The project includes comprehensive unit tests for the Page Object Model implementation using pytest.

**Test Structure**:
```
tests/
├── conftest.py           # Shared fixtures
├── utils/                # Utility function tests
│   ├── test_hash_utils.py
│   └── test_url_utils.py
├── pages/                # Page object tests
│   ├── test_base_page.py
│   ├── test_search_results_page.py
│   └── test_property_detail_page.py
└── services/             # Service layer tests
    └── test_scraper_service.py
```

**Running Tests**:

```bash
# Install test dependencies
pip install -r requirements-test.txt

# Run all tests
pytest

# Run with coverage report
pytest --cov=scraper --cov-report=html

# Run specific test file
pytest tests/pages/test_base_page.py

# Run specific test
pytest tests/utils/test_hash_utils.py::TestComputeScrapeHash::test_compute_hash_with_valid_data
```

**Test Features**:
- ✅ Async test support with pytest-asyncio
- ✅ Mocked page objects for isolated testing
- ✅ Shared fixtures in conftest.py
- ✅ Coverage reporting with pytest-cov
- ✅ 50+ unit tests covering utilities, pages, and services

**Coverage Goals**:
- Utilities: 100%
- Page Objects: 90%+
- Services: 85%+
- Overall: 85%+

See full testing documentation in `tests/README.md`

---

## Recent Improvements (2026-02)

### Geocoding Enrichment System

**Problem Solved**: Addresses with partial postcodes (e.g., "GU2") are now automatically enriched to full postcodes (e.g., "GU2 8JA") with complete geographic hierarchy.

**Key Features**:
- **Automatic Enrichment**: Partial postcodes → Full postcodes via Postcodes.io API
- **Complete Hierarchy**: Building → Locality → Town → County → Postcode
- **Bulk Processing**: 100 addresses per API request (12k addresses/hour)
- **Data Quality**: place_id now points to most specific level (postcode)

**How It Works**:
```
BEFORE: "Rye Close, Guildford, GU2"
AFTER:  "Rye Close, Worplesdon, Guildford, Surrey, GU2 8JA"
```

**Tools**:
```bash
# Re-geocode all addresses with enrichment
python re_geocode_all_addresses.py

# Mark incomplete addresses for gradual re-geocoding
python mark_for_re_geocoding.py
```

See `RE_GEOCODING_GUIDE.md` for detailed documentation.

---

### Data Integrity: Duplicate Places Prevention

**Problem Solved**: Duplicate postcode places (e.g., multiple "RG1 5QW" entries) caused geocoding failures and NULL place_id errors.

**Solution Implemented**:
1. **Merged 517 duplicate postcode places** into canonical entries
2. **Added UNIQUE constraints** to prevent future duplicates:
   - `UNIQUE(name, place_type) WHERE place_type = 'postcode'`
   - `UNIQUE(name, place_type, parent_id)` for other place types
3. **Database enforcement** at INSERT time - no silent failures

**Benefits**:
- ✅ No more "Would create duplicate" geocoding errors
- ✅ Geocoding success rate: 99.7% (745/747 addresses)
- ✅ Future-proof: Database prevents duplicates automatically
- ✅ Data consistency guaranteed

**Maintenance Tools**:
```bash
# Merge any remaining duplicates (if needed)
python merge_duplicates_safe.py

# Add constraints (one-time, already applied)
python add_postcode_unique_constraint.py
```

---

### Scheduler Bug Fixes

**Problem Solved**: Scheduled scraper was triggering twice (14:00 and 14:01) due to same-day scheduling bug.

**Root Cause**: PostgreSQL function `calculate_next_cron_run()` calculated next_run_at for today instead of tomorrow.

**Fix Applied**:
- Added 2-minute buffer to ensure next_run is always in future
- Updated scheduled task payloads with proper auto-trigger flags
- Verified: Scraper now triggers once at configured time

**Result**: ✅ No duplicate task triggers since fix

---

## Maintenance Commands

### Address Geocoding

```bash
# Check for NULL place_id addresses
python check_null_addresses_now.py

# Re-geocode all addresses (bulk, ~4 mins for 747 addresses)
python re_geocode_all_addresses.py

# Re-trigger geocoding for new properties
python trigger_geocoding.py
```

### Data Quality

```bash
# Check for duplicate postcode places
python check_duplicate_places.py

# Merge duplicates (if any found)
python merge_duplicates_safe.py

# Verify place_id integrity
python verify_place_integrity.py
```

### System Health

```bash
# Check task queue status
python check_task_queue.py

# View scheduler status
python manage_scheduler.py list

# Check worker logs
docker logs rightmove_worker --tail 100 --follow
```

---
