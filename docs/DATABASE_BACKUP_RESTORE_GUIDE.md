# Database Backup & Restore Guide

Complete guide for backing up local database and restoring to VPS production.

> **Backing up and restoring the production database** is done with two scripts
> on the VPS, from `/opt/movepaser`:
>
> - `./backup_database.sh` writes a compressed dump to `backups/` and keeps
>   the newest 10. Every deploy runs it before it changes anything.
> - `./restore_database.sh` lists the backups; with a file, it backs up the
>   database as it is, restores the dump, runs the migrations and restarts the
>   worker and the API.
>
> This guide covers the one-off move of a local database to the VPS. The password
> in its commands is `DB_PASSWORD` in `.env.prod` on the VPS.

---

## Manual Process

### Step 1: Create Backup on Local Machine

**Windows Command Prompt:**

```cmd
cd C:\Users\Rostyslav\PycharmProjects\movePaser

set PGPASSWORD=your_local_postgres_password

"C:\Program Files\PostgreSQL\18\bin\pg_dump.exe" -h localhost -U postgres -d rightmove_scraper > rightmove_backup.sql

dir rightmove_backup.sql
```

**Expected:** File created with size > 0 bytes

---

### Step 2: Transfer Backup to VPS

**Option A: Using Git**

```cmd
git add rightmove_backup.sql
git commit -m "database backup - %date% %time%"
git push origin main
```

**Option B: Using SCP (if available)**

```cmd
scp rightmove_backup.sql root@your_vps_ip:/opt/movepaser/
```

---

### Step 3: Restore on VPS

**SSH to VPS and run:**

```bash
cd /opt/movepaser

# If using Git, pull the backup
git pull

# Stop containers
docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml down

# Drop and recreate database
PGPASSWORD="<DB_PASSWORD from .env.prod>" psql -h localhost -U postgres << EOF
DROP DATABASE IF EXISTS rightmove_scraper;
CREATE DATABASE rightmove_scraper;
\q
EOF

# Restore from backup
PGPASSWORD="<DB_PASSWORD from .env.prod>" psql -h localhost -U postgres -d rightmove_scraper < rightmove_backup.sql

# Verify
PGPASSWORD="<DB_PASSWORD from .env.prod>" psql -h localhost -U postgres -d rightmove_scraper -c "SELECT COUNT(*) FROM properties;"

# Start containers
docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml up -d

# Check logs
docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml logs postgres_worker --tail=50
```

---

## Automated Process

### Script 1: Local Backup (Windows)

**File:** `backup_local_db.bat`

```batch
@echo off
echo ================================================
echo  Database Backup - Local to VPS
echo ================================================
echo.

cd /d C:\Users\Rostyslav\PycharmProjects\movePaser

set PGPASSWORD=your_local_postgres_password
set BACKUP_FILE=rightmove_backup_%date:~-4,4%%date:~-7,2%%date:~-10,2%_%time:~0,2%%time:~3,2%.sql

echo [1/4] Creating backup from local database...
"C:\Program Files\PostgreSQL\18\bin\pg_dump.exe" -h localhost -U postgres -d rightmove_scraper > %BACKUP_FILE%

if errorlevel 1 (
    echo ERROR: Backup failed!
    pause
    exit /b 1
)

echo [2/4] Backup created: %BACKUP_FILE%
dir %BACKUP_FILE%

echo.
echo [3/4] Copying backup to VPS...
echo You can use one of these methods:
echo.
echo Option A - Git:
echo   git add %BACKUP_FILE%
echo   git commit -m "database backup"
echo   git push origin main
echo.
echo Option B - SCP:
echo   scp %BACKUP_FILE% root@your_vps_ip:/opt/movepaser/rightmove_backup.sql
echo.

pause
```

---

### Script 2: VPS Restore (Linux)

**File:** `restore_database.sh`

```bash
#!/bin/bash
# Automated database restore script for VPS

set -e  # Exit on error

echo "================================================"
echo " Database Restore - VPS Production"
echo "================================================"
echo ""

# Configuration
DB_PASSWORD="<DB_PASSWORD from .env.prod>"
DB_NAME="rightmove_scraper"
DB_USER="postgres"
BACKUP_FILE="/opt/movepaser/rightmove_backup.sql"
PROJECT_DIR="/opt/movepaser"

cd "$PROJECT_DIR"

# Check if backup file exists
if [ ! -f "$BACKUP_FILE" ]; then
    echo "ERROR: Backup file not found: $BACKUP_FILE"
    exit 1
fi

echo "[1/6] Backup file found: $BACKUP_FILE"
ls -lh "$BACKUP_FILE"
echo ""

# Pull latest changes if using Git
if [ -d ".git" ]; then
    echo "[2/6] Pulling latest changes from Git..."
    git pull
    echo ""
fi

# Stop Docker containers
echo "[3/6] Stopping Docker containers..."
docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml down
echo ""

# Create backup of current database (just in case)
echo "[4/6] Creating safety backup of current database..."
PGPASSWORD="$DB_PASSWORD" pg_dump -h localhost -U "$DB_USER" -d "$DB_NAME" > "${DB_NAME}_backup_before_restore_$(date +%Y%m%d_%H%M%S).sql" 2>/dev/null || echo "No existing database to backup"
echo ""

# Drop and recreate database
echo "[5/6] Dropping and recreating database..."
PGPASSWORD="$DB_PASSWORD" psql -h localhost -U "$DB_USER" << EOF
DROP DATABASE IF EXISTS $DB_NAME;
CREATE DATABASE $DB_NAME;
\q
EOF
echo ""

# Restore from backup
echo "[6/6] Restoring database from backup..."
PGPASSWORD="$DB_PASSWORD" psql -h localhost -U "$DB_USER" -d "$DB_NAME" < "$BACKUP_FILE"

# Verify restoration
echo ""
echo "Verifying restoration..."
PROPERTY_COUNT=$(PGPASSWORD="$DB_PASSWORD" psql -h localhost -U "$DB_USER" -d "$DB_NAME" -t -c "SELECT COUNT(*) FROM properties;")
SCHEDULED_TASKS=$(PGPASSWORD="$DB_PASSWORD" psql -h localhost -U "$DB_USER" -d "$DB_NAME" -t -c "SELECT COUNT(*) FROM scheduled_tasks;")

echo "✓ Properties: $PROPERTY_COUNT"
echo "✓ Scheduled tasks: $SCHEDULED_TASKS"
echo ""

# Start Docker containers
echo "Starting Docker containers..."
docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml up -d

echo ""
echo "Waiting for services to start..."
sleep 10

# Check container status
echo ""
echo "Container status:"
docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml ps

echo ""
echo "Recent worker logs:"
docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml logs postgres_worker --tail=30

echo ""
echo "================================================"
echo " ✓ Database Restore Complete!"
echo "================================================"
echo ""
echo "Summary:"
echo "  - Database: $DB_NAME"
echo "  - Properties: $PROPERTY_COUNT"
echo "  - Scheduled tasks: $SCHEDULED_TASKS"
echo "  - Containers: Running"
echo ""
echo "Next steps:"
echo "  1. Verify worker logs: docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml logs -f postgres_worker"
echo "  2. Check scheduled tasks will run: Check next_run_at times"
echo ""
```

Make it executable:
```bash
chmod +x /opt/movepaser/restore_database.sh
```

---

### Script 3: Complete Automated Backup & Restore

**File:** `sync_database_to_vps.sh` (for VPS)

```bash
#!/bin/bash
# Complete automated backup sync from local to VPS
# Run this on VPS after pushing backup via Git

set -e

echo "================================================"
echo " Automated Database Sync"
echo "================================================"
echo ""

cd /opt/movepaser

# Pull latest backup from Git
echo "[1/4] Pulling latest backup from Git..."
git pull

# Find the most recent backup file
LATEST_BACKUP=$(ls -t rightmove_backup*.sql 2>/dev/null | head -1)

if [ -z "$LATEST_BACKUP" ]; then
    echo "ERROR: No backup files found!"
    exit 1
fi

echo "Found latest backup: $LATEST_BACKUP"
echo ""

# Run restore script with the latest backup
export BACKUP_FILE="/opt/movepaser/$LATEST_BACKUP"

# Execute the restore
./restore_database.sh

echo ""
echo "✓ Sync complete!"
```

---

## Usage Examples

### Method 1: Manual (Step-by-Step)

**On Windows:**
1. Run backup command
2. Push to Git
3. SSH to VPS
4. Run restore commands

**Time:** ~5 minutes

---

### Method 2: Semi-Automated

**On Windows:**
```cmd
backup_local_db.bat
git add rightmove_backup*.sql
git commit -m "db backup"
git push
```

**On VPS:**
```bash
cd /opt/movepaser
./restore_database.sh
```

**Time:** ~2 minutes

---

### Method 3: Fully Automated

**Step 1: One-time setup on VPS**
```bash
cd /opt/movepaser
chmod +x restore_database.sh sync_database_to_vps.sh
```

**Step 2: Create backup locally and push**
```cmd
cd C:\Users\Rostyslav\PycharmProjects\movePaser
backup_local_db.bat
git add rightmove_backup*.sql
git commit -m "db backup"
git push
```

**Step 3: Sync on VPS (single command)**
```bash
cd /opt/movepaser && ./sync_database_to_vps.sh
```

**Time:** ~1 minute

---

## Troubleshooting

### Backup file encoding issues

**Problem:** PowerShell creates UTF-16 files

**Solution:** Use Command Prompt (cmd), not PowerShell

---

### "Database does not exist" after restore

**Problem:** Wrong database name in .env.prod

**Solution:**
```bash
nano /opt/movepaser/.env.prod
# Ensure: DB_NAME=rightmove_scraper
```

---

### Containers won't start after restore

**Problem:** Database connection issues

**Solution:**
```bash
# Check PostgreSQL is running
sudo systemctl status postgresql

# Check database exists
PGPASSWORD="<DB_PASSWORD from .env.prod>" psql -h localhost -U postgres -c "\l" | grep rightmove_scraper

# Restart containers
docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml restart
```

---

### Scheduler not running after restore

**Problem:** Worker cached old error state

**Solution:**
```bash
# Full restart (down + up, not just restart)
docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml down
docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml up -d
```

---

## Best Practices

1. **Always test locally first** - Run scraper locally, verify data, then sync to VPS

2. **Use dated backups** - Keep multiple backups with timestamps:
   ```
   rightmove_backup_20260309.sql
   rightmove_backup_20260308.sql
   ```

3. **Verify after restore** - Always check property counts and scheduled tasks

4. **Check logs immediately** - Watch worker logs for errors after restore

5. **Backup before restore** - The script creates a safety backup automatically

6. **Clean old backups** - Remove old backup files from Git to keep repo size manageable:
   ```bash
   git rm rightmove_backup_old*.sql
   ```

---

## Quick Reference Commands

### Local Backup
```cmd
cd C:\Users\Rostyslav\PycharmProjects\movePaser
set PGPASSWORD=your_password
"C:\Program Files\PostgreSQL\18\bin\pg_dump.exe" -h localhost -U postgres -d rightmove_scraper > backup.sql
```

### VPS Restore
```bash
cd /opt/movepaser
./restore_database.sh
```

### Check Everything Works
```bash
# Database
PGPASSWORD="<DB_PASSWORD from .env.prod>" psql -h localhost -U postgres -d rightmove_scraper -c "SELECT COUNT(*) FROM properties;"

# Containers
docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml ps

# Logs
docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml logs postgres_worker --tail=50
```

---

## Automation Recommendations

**For regular syncs (multiple times per day):**
- Use Method 3 (Fully Automated)
- Keep backup files out of Git (too large)
- Use SCP or rsync instead

**For occasional syncs (weekly):**
- Use Method 2 (Semi-Automated)
- Commit backup files to Git for history
- Manual verification steps

**For production deployments:**
- Always backup VPS database before restore
- Test backup/restore process in staging first
- Monitor logs for 5-10 minutes after restore

---

**Current Setup:**
- Local DB: `rightmove_scraper` on Windows (PostgreSQL 18)
- VPS DB: `rightmove_scraper` on Ubuntu (PostgreSQL 17)
- Transfer: Git repository
- Automation: Bash scripts on VPS

---

**Last Updated:** 2026-03-09
