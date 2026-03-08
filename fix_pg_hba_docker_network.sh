#!/bin/bash
# Fix pg_hba.conf to allow actual Docker network

set -e

echo "=== Fixing pg_hba.conf for Docker Network ==="
echo ""

# Find PostgreSQL version
PG_VERSION=$(psql --version | grep -oP '\d+' | head -1)
PG_HBA="/etc/postgresql/${PG_VERSION}/main/pg_hba.conf"

echo "PostgreSQL version: $PG_VERSION"
echo "Config file: $PG_HBA"
echo ""

# Check current Docker network
echo "Checking Docker network..."
DOCKER_NETWORK=$(docker network inspect bridge | grep -oP '"Subnet": "\K[^"]+' | head -1)
echo "Docker bridge subnet: $DOCKER_NETWORK"
echo ""

# Add Docker network if not present
if grep -q "$DOCKER_NETWORK" "$PG_HBA"; then
    echo "✓ Docker network ($DOCKER_NETWORK) already allowed"
else
    echo "Adding Docker network ($DOCKER_NETWORK) to pg_hba.conf..."
    
    # Add before IPv6 section
    sudo sed -i "/# IPv6 local connections:/i # Allow Docker containers\nhost    all             all             $DOCKER_NETWORK           md5" "$PG_HBA"
    
    echo "✓ Added Docker network to pg_hba.conf"
fi

echo ""
echo "Current pg_hba.conf rules:"
sudo grep -v "^#" "$PG_HBA" | grep -v "^$"

echo ""
echo "Reloading PostgreSQL configuration..."
sudo systemctl reload postgresql

echo ""
echo "✅ PostgreSQL configuration updated!"
echo ""
echo "Next step: Restart your Docker containers"
echo "  cd /opt/movepaser"
echo "  docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml restart"
