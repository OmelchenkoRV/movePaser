#!/bin/bash
# ================================================
# Fix Address Place Links Script
# ================================================
# This script links addresses to places hierarchy
# Run on VPS after geocoding completes

set -e  # Exit on error

# Colors
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
NC='\033[0m' # No Color

echo "================================================"
echo " Fix Address Place Links"
echo "================================================"
echo ""

# Configuration
DB_PASSWORD="Rostik_1980*"
DB_NAME="rightmove_scraper"
DB_USER="postgres"
DB_HOST="localhost"

# Check current status
echo -e "${GREEN}[1/5] Checking current status${NC}"
echo ""

PGPASSWORD="$DB_PASSWORD" psql -h "$DB_HOST" -U "$DB_USER" -d "$DB_NAME" << 'EOF'
SELECT
    COUNT(*) as total_addresses,
    COUNT(latitude) as with_coordinates,
    COUNT(place_id) as linked_to_place,
    COUNT(*) - COUNT(place_id) as missing_place_link
FROM addresses;
EOF

echo ""
read -p "Continue with fix? (y/n) " -n 1 -r
echo
if [[ ! $REPLY =~ ^[Yy]$ ]]; then
    echo "Aborted by user"
    exit 0
fi

# Create missing postcodes in places table
echo ""
echo -e "${GREEN}[2/5] Creating missing postcodes in places table${NC}"

PGPASSWORD="$DB_PASSWORD" psql -h "$DB_HOST" -U "$DB_USER" -d "$DB_NAME" << 'EOF'
-- Insert missing postcodes
INSERT INTO places (name, place_type, parent_id, created_at)
SELECT DISTINCT
    a.postcode,
    'postcode',
    NULL,
    NOW()
FROM addresses a
WHERE a.postcode IS NOT NULL
  AND a.postcode != ''
  AND NOT EXISTS (
    SELECT 1 FROM places p
    WHERE p.name = a.postcode
      AND p.place_type = 'postcode'
  )
ON CONFLICT (name, place_type) DO NOTHING;

-- Show how many postcodes were added
SELECT
    (SELECT COUNT(*) FROM places WHERE place_type = 'postcode') as total_postcodes,
    (SELECT COUNT(DISTINCT postcode) FROM addresses WHERE postcode IS NOT NULL) as unique_postcodes_in_addresses;
EOF

echo -e "${YELLOW}✓ Postcodes created${NC}"

# Link addresses to postcodes
echo ""
echo -e "${GREEN}[3/5] Linking addresses to postcodes${NC}"

PGPASSWORD="$DB_PASSWORD" psql -h "$DB_HOST" -U "$DB_USER" -d "$DB_NAME" << 'EOF'
-- Update addresses to link to places by postcode
UPDATE addresses a
SET place_id = p.id,
    updated_at = NOW()
FROM places p
WHERE a.postcode = p.name
  AND p.place_type = 'postcode'
  AND a.place_id IS NULL;

-- Show update count
SELECT COUNT(*) as addresses_now_linked
FROM addresses
WHERE place_id IS NOT NULL;
EOF

echo -e "${YELLOW}✓ Addresses linked to postcodes${NC}"

# Verify results
echo ""
echo -e "${GREEN}[4/5] Verifying results${NC}"
echo ""

PGPASSWORD="$DB_PASSWORD" psql -h "$DB_HOST" -U "$DB_USER" -d "$DB_NAME" << 'EOF'
-- Overall status
SELECT
    COUNT(*) as total_addresses,
    COUNT(latitude) as with_coordinates,
    COUNT(place_id) as linked_to_place,
    ROUND(100.0 * COUNT(place_id) / COUNT(*), 2) as link_percentage
FROM addresses;

-- Places breakdown
SELECT
    place_type,
    COUNT(*) as count,
    COUNT(parent_id) as with_parent,
    COUNT(*) - COUNT(parent_id) as orphaned
FROM places
GROUP BY place_type
ORDER BY
    CASE place_type
        WHEN 'county' THEN 1
        WHEN 'town' THEN 2
        WHEN 'locality' THEN 3
        WHEN 'postcode' THEN 4
    END;
EOF

# Queue geocoding task to build place hierarchy
echo ""
echo -e "${GREEN}[5/5] Queuing geocoding task to build place hierarchy${NC}"

PGPASSWORD="$DB_PASSWORD" psql -h "$DB_HOST" -U "$DB_USER" -d "$DB_NAME" << 'EOF'
-- Queue task to build full hierarchy (county → town → locality → postcode)
INSERT INTO task_queue (channel, payload, status, created_at)
VALUES (
  'task_geocoding',
  '{"action": "build_place_hierarchy", "fill_parent_ids": true}',
  'pending',
  NOW()
);

-- Notify worker
NOTIFY task_geocoding;

SELECT 'Geocoding task queued' as status;
EOF

echo -e "${YELLOW}✓ Geocoding task queued${NC}"

# Final summary
echo ""
echo "================================================"
echo -e "${GREEN} ✓ Fix Complete!${NC}"
echo "================================================"
echo ""
echo "Summary:"
echo "  1. Missing postcodes created in places table"
echo "  2. Addresses linked to postcodes via place_id"
echo "  3. Geocoding task queued to build full hierarchy"
echo ""
echo "Next steps:"
echo "  1. Watch worker logs:"
echo "     docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml logs -f postgres_worker"
echo ""
echo "  2. After geocoding completes, verify hierarchy:"
echo "     PGPASSWORD=\"$DB_PASSWORD\" psql -h localhost -U postgres -d $DB_NAME -c \"SELECT place_type, COUNT(*), COUNT(parent_id) FROM places GROUP BY place_type;\""
echo ""
echo "  3. Check sample addresses:"
echo "     PGPASSWORD=\"$DB_PASSWORD\" psql -h localhost -U postgres -d $DB_NAME -c \"SELECT a.full_address, a.postcode, p.name, p.place_type FROM addresses a JOIN places p ON a.place_id = p.id LIMIT 5;\""
echo ""
