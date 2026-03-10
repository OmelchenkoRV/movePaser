#!/bin/bash
# ================================================
# Automated Database Sync - VPS
# ================================================
# This script pulls the latest backup from Git and restores it
# Usage: ./sync_database_to_vps.sh

set -e

# Colors
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'

echo "================================================"
echo " Automated Database Sync from Git"
echo "================================================"
echo ""

cd /opt/movepaser

# Pull latest backup from Git
echo -e "${GREEN}[1/2] Pulling latest backup from Git${NC}"
git pull

# Find the most recent backup file
LATEST_BACKUP=$(ls -t rightmove_backup*.sql 2>/dev/null | head -1)

if [ -z "$LATEST_BACKUP" ]; then
    echo -e "${YELLOW}ERROR: No backup files found!${NC}"
    echo ""
    echo "Make sure you've pushed a backup file to Git:"
    echo "  1. On Windows: Run backup_local_db.bat"
    echo "  2. git add rightmove_backup*.sql"
    echo "  3. git commit -m \"database backup\""
    echo "  4. git push origin main"
    exit 1
fi

echo -e "${GREEN}Found latest backup: $LATEST_BACKUP${NC}"
echo ""

# Run restore script with the latest backup
echo -e "${GREEN}[2/2] Running restore script${NC}"
echo ""

./restore_database.sh "/opt/movepaser/$LATEST_BACKUP"

echo ""
echo -e "${GREEN}✓ Sync complete!${NC}"
