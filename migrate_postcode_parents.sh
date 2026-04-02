#!/bin/bash
# ================================================
# Migrate Postcode Parents - Deployment Script
# ================================================
# Uses postcodes.io API as source of truth
# Fixes postcodes that have town parent instead of locality parent

set -e  # Exit on error

# Colors
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

# Configuration
DB_PASSWORD="Rostik_1980*"
DB_NAME="rightmove_scraper"
DB_USER="postgres"
DB_HOST="localhost"

echo -e "${BLUE}================================================${NC}"
echo -e "${BLUE} Postcode Parent Migration${NC}"
echo -e "${BLUE} (Using postcodes.io as source of truth)${NC}"
echo -e "${BLUE}================================================${NC}"
echo ""

# Check current state
echo -e "${GREEN}Current state:${NC}"
PGPASSWORD="$DB_PASSWORD" psql -h "$DB_HOST" -U "$DB_USER" -d "$DB_NAME" << 'EOF'
SELECT
    parent.place_type,
    COUNT(*) as count,
    ROUND(100.0 * COUNT(*) / (SELECT COUNT(*) FROM places WHERE place_type = 'postcode'), 1) as percentage
FROM places pc
JOIN places parent ON pc.parent_id = parent.id
WHERE pc.place_type = 'postcode'
GROUP BY parent.place_type
ORDER BY count DESC;
EOF

echo ""
echo -e "${YELLOW}Migration options:${NC}"
echo "  1. Run migration (re-geocode using postcodes.io API)"
echo "  2. Show analysis only (no changes)"
echo "  3. Exit"
echo ""

read -p "Select option (1-3): " -n 1 -r
echo ""

case $REPLY in
    1)
        echo ""
        echo -e "${GREEN}Migration: Re-geocoding${NC}"
        echo -e "${YELLOW}Uses postcodes.io API as source of truth${NC}"
        echo -e "${YELLOW}This will unlink addresses temporarily and queue geocoding${NC}"
        echo ""
        read -p "Create backup first? (y/n) " -n 1 -r
        echo ""

        if [[ $REPLY =~ ^[Yy]$ ]]; then
            BACKUP_FILE="backup_before_migration_$(date +%Y%m%d_%H%M%S).sql"
            echo -e "${GREEN}Creating backup: $BACKUP_FILE${NC}"
            PGPASSWORD="$DB_PASSWORD" pg_dump -h "$DB_HOST" -U "$DB_USER" "$DB_NAME" > "$BACKUP_FILE"
            echo -e "${GREEN}✓ Backup created${NC}"
            echo ""
        fi

        echo -e "${YELLOW}Are you sure? This will queue geocoding tasks.${NC}"
        read -p "Continue? (y/n) " -n 1 -r
        echo ""

        if [[ $REPLY =~ ^[Yy]$ ]]; then
            echo -e "${GREEN}Running migration...${NC}"
            PGPASSWORD="$DB_PASSWORD" psql -h "$DB_HOST" -U "$DB_USER" -d "$DB_NAME" -f db/migrate_postcode_parents_CORRECT.sql

            echo ""
            echo -e "${GREEN}Monitor progress with:${NC}"
            echo "  docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml logs -f postgres_worker | grep geocod"
        else
            echo "Aborted by user"
        fi
        ;;

    2)
        echo ""
        echo -e "${GREEN}Analysis: Postcodes needing migration${NC}"
        echo ""

        PGPASSWORD="$DB_PASSWORD" psql -h "$DB_HOST" -U "$DB_USER" -d "$DB_NAME" << 'EOF'
-- Show postcodes with town parent
SELECT
    pc.name as postcode,
    town.name as current_parent,
    COUNT(a.id) as address_count
FROM places pc
JOIN places town ON pc.parent_id = town.id AND town.place_type = 'town'
LEFT JOIN addresses a ON a.place_id = pc.id
WHERE pc.place_type = 'postcode'
GROUP BY pc.id, pc.name, town.name
ORDER BY address_count DESC, postcode
LIMIT 20;

-- Summary
SELECT
    CASE
        WHEN parent.place_type = 'town' THEN 'Needs migration'
        WHEN parent.place_type = 'locality' THEN 'Already correct'
        ELSE 'Other'
    END as status,
    COUNT(*) as postcode_count
FROM places pc
JOIN places parent ON pc.parent_id = parent.id
WHERE pc.place_type = 'postcode'
GROUP BY status;
EOF
        ;;

    3)
        echo "Exiting"
        exit 0
        ;;

    *)
        echo -e "${RED}Invalid option${NC}"
        exit 1
        ;;
esac

echo ""
echo -e "${BLUE}================================================${NC}"
echo -e "${GREEN} ✓ Complete${NC}"
echo -e "${BLUE}================================================${NC}"
