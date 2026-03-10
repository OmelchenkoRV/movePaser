#!/bin/bash
# ================================================
# Database Restore Script - VPS Production
# ================================================
# This script restores a PostgreSQL backup on the VPS
# Usage: ./restore_database.sh [backup_file]

set -e  # Exit on error

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m' # No Color

echo "================================================"
echo " Database Restore - VPS Production"
echo "================================================"
echo ""

# Configuration
DB_PASSWORD="Rostik_1980*"
DB_NAME="rightmove_scraper"
DB_USER="postgres"
DB_HOST="localhost"
PROJECT_DIR="/opt/movepaser"

# Use provided backup file or find the latest one
if [ -n "$1" ]; then
    BACKUP_FILE="$1"
else
    # Find the most recent backup file
    cd "$PROJECT_DIR"
    BACKUP_FILE=$(ls -t rightmove_backup*.sql 2>/dev/null | head -1)

    if [ -z "$BACKUP_FILE" ]; then
        echo -e "${RED}ERROR: No backup file specified and none found!${NC}"
        echo ""
        echo "Usage:"
        echo "  $0 [backup_file.sql]"
        echo ""
        echo "Or ensure a backup file exists in: $PROJECT_DIR"
        exit 1
    fi

    BACKUP_FILE="$PROJECT_DIR/$BACKUP_FILE"
fi

# Check if backup file exists
if [ ! -f "$BACKUP_FILE" ]; then
    echo -e "${RED}ERROR: Backup file not found: $BACKUP_FILE${NC}"
    exit 1
fi

echo -e "${GREEN}[1/7] Backup file found${NC}"
echo "  File: $BACKUP_FILE"
ls -lh "$BACKUP_FILE"
echo ""

# Confirm with user (optional - comment out for full automation)
# read -p "Continue with restore? (y/n) " -n 1 -r
# echo
# if [[ ! $REPLY =~ ^[Yy]$ ]]; then
#     echo "Aborted by user"
#     exit 1
# fi

cd "$PROJECT_DIR"

# Pull latest changes if using Git
if [ -d ".git" ]; then
    echo -e "${GREEN}[2/7] Pulling latest changes from Git${NC}"
    git pull || echo "Git pull failed or no changes"
    echo ""
fi

# Stop Docker containers
echo -e "${GREEN}[3/7] Stopping Docker containers${NC}"
docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml down
echo ""

# Create safety backup of current database
echo -e "${GREEN}[4/7] Creating safety backup of current database${NC}"
SAFETY_BACKUP="${DB_NAME}_backup_before_restore_$(date +%Y%m%d_%H%M%S).sql"
PGPASSWORD="$DB_PASSWORD" pg_dump -h "$DB_HOST" -U "$DB_USER" -d "$DB_NAME" > "$SAFETY_BACKUP" 2>/dev/null && \
    echo -e "${YELLOW}  Safety backup created: $SAFETY_BACKUP${NC}" || \
    echo -e "${YELLOW}  No existing database to backup (this is OK for first restore)${NC}"
echo ""

# Drop and recreate database
echo -e "${GREEN}[5/7] Dropping and recreating database${NC}"
PGPASSWORD="$DB_PASSWORD" psql -h "$DB_HOST" -U "$DB_USER" << EOF
DROP DATABASE IF EXISTS $DB_NAME;
CREATE DATABASE $DB_NAME;
\q
EOF
echo ""

# Restore from backup
echo -e "${GREEN}[6/7] Restoring database from backup${NC}"
echo "  This may take a few minutes..."
PGPASSWORD="$DB_PASSWORD" psql -h "$DB_HOST" -U "$DB_USER" -d "$DB_NAME" < "$BACKUP_FILE"
echo ""

# Verify restoration
echo -e "${GREEN}[7/7] Verifying restoration${NC}"
PROPERTY_COUNT=$(PGPASSWORD="$DB_PASSWORD" psql -h "$DB_HOST" -U "$DB_USER" -d "$DB_NAME" -t -c "SELECT COUNT(*) FROM properties;" | xargs)
ADDRESS_COUNT=$(PGPASSWORD="$DB_PASSWORD" psql -h "$DB_HOST" -U "$DB_USER" -d "$DB_NAME" -t -c "SELECT COUNT(*) FROM addresses;" | xargs)
SCHEDULED_TASKS=$(PGPASSWORD="$DB_PASSWORD" psql -h "$DB_HOST" -U "$DB_USER" -d "$DB_NAME" -t -c "SELECT COUNT(*) FROM scheduled_tasks;" | xargs)

echo "  ✓ Properties: $PROPERTY_COUNT"
echo "  ✓ Addresses: $ADDRESS_COUNT"
echo "  ✓ Scheduled tasks: $SCHEDULED_TASKS"
echo ""

# Start Docker containers
echo "Starting Docker containers..."
docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml up -d

echo ""
echo "Waiting for services to start..."
sleep 15

# Check container status
echo ""
echo "Container status:"
docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml ps

echo ""
echo -e "${GREEN}Recent worker logs:${NC}"
docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml logs postgres_worker --tail=30 | grep -E "INFO|ERROR|Scheduler|Worker ready" || \
docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml logs postgres_worker --tail=30

echo ""
echo "================================================"
echo -e "${GREEN} ✓ Database Restore Complete!${NC}"
echo "================================================"
echo ""
echo "Summary:"
echo "  - Database: $DB_NAME"
echo "  - Properties: $PROPERTY_COUNT"
echo "  - Addresses: $ADDRESS_COUNT"
echo "  - Scheduled tasks: $SCHEDULED_TASKS"
echo "  - Containers: Running"
echo ""
echo "Next steps:"
echo "  1. Watch worker logs:"
echo "     docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml logs -f postgres_worker"
echo ""
echo "  2. Verify scheduled tasks:"
echo "     PGPASSWORD=\"$DB_PASSWORD\" psql -h localhost -U postgres -d $DB_NAME -c \"SELECT id, name, enabled, next_run_at FROM scheduled_tasks;\""
echo ""
echo "  3. Check next scraper run time in the output above"
echo ""
