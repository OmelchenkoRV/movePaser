#!/bin/bash
# Configure PostgreSQL to accept connections from Docker containers
# Run this on your VPS after installing PostgreSQL

set -e

echo "=== Configuring PostgreSQL for Docker Access ==="
echo ""

# Find PostgreSQL version
PG_VERSION=$(psql --version | grep -oP '\d+' | head -1)
echo "Detected PostgreSQL version: $PG_VERSION"

# Configuration file paths
PG_CONF="/etc/postgresql/${PG_VERSION}/main/postgresql.conf"
PG_HBA="/etc/postgresql/${PG_VERSION}/main/pg_hba.conf"

echo ""
echo "Step 1: Configuring postgresql.conf..."
echo "========================================"

# Check if listen_addresses is already set
if grep -q "^listen_addresses = '\*'" "$PG_CONF"; then
    echo "✓ listen_addresses already set to '*'"
else
    # Comment out any existing listen_addresses
    sudo sed -i "s/^listen_addresses/#listen_addresses/" "$PG_CONF"

    # Add new listen_addresses at the end
    echo "listen_addresses = '*'" | sudo tee -a "$PG_CONF" > /dev/null
    echo "✓ Set listen_addresses = '*'"
fi

echo ""
echo "Step 2: Configuring pg_hba.conf..."
echo "==================================="

# Add Docker bridge network access (172.17.0.0/16 is Docker's default network)
if grep -q "172.17.0.0/16" "$PG_HBA"; then
    echo "✓ Docker network already allowed in pg_hba.conf"
else
    # Add before the "# IPv6 local connections:" line
    sudo sed -i "/# IPv6 local connections:/i # Allow Docker containers\nhost    all             all             172.17.0.0/16           md5" "$PG_HBA"
    echo "✓ Added Docker network (172.17.0.0/16) to pg_hba.conf"
fi

# Ensure localhost is allowed
if grep -q "host.*all.*all.*127.0.0.1/32.*md5" "$PG_HBA"; then
    echo "✓ Localhost already allowed in pg_hba.conf"
else
    # Add localhost access if missing
    sudo sed -i "/# IPv4 local connections:/a host    all             all             127.0.0.1/32            md5" "$PG_HBA"
    echo "✓ Added localhost (127.0.0.1/32) to pg_hba.conf"
fi

echo ""
echo "Step 3: Restarting PostgreSQL..."
echo "================================="

sudo systemctl restart postgresql

# Wait for PostgreSQL to start
sleep 2

# Check if PostgreSQL is running
if sudo systemctl is-active --quiet postgresql; then
    echo "✓ PostgreSQL restarted successfully"
else
    echo "✗ PostgreSQL failed to start!"
    echo "Check logs: sudo tail -f /var/log/postgresql/postgresql-${PG_VERSION}-main.log"
    exit 1
fi

echo ""
echo "Step 4: Verifying configuration..."
echo "==================================="

# Check PostgreSQL is listening
if sudo netstat -tlnp | grep -q :5432; then
    echo "✓ PostgreSQL is listening on port 5432"
    sudo netstat -tlnp | grep :5432
else
    echo "✗ PostgreSQL is not listening on port 5432"
    exit 1
fi

echo ""
echo "Step 5: Testing connections..."
echo "==============================="

# Test localhost connection
if PGPASSWORD="${DB_PASSWORD:-postgres}" psql -h localhost -U postgres -d postgres -c "SELECT 1" > /dev/null 2>&1; then
    echo "✓ Localhost connection works"
else
    echo "✗ Localhost connection failed"
    echo "Check password or pg_hba.conf settings"
fi

echo ""
echo "=== Configuration Complete ==="
echo ""
echo "PostgreSQL is now configured to accept Docker connections."
echo ""
echo "Configuration changes made:"
echo "  1. postgresql.conf: listen_addresses = '*'"
echo "  2. pg_hba.conf: Added Docker network (172.17.0.0/16)"
echo "  3. PostgreSQL restarted"
echo ""
echo "Next steps:"
echo "  1. Redeploy your application: git push origin main"
echo "  2. Check worker logs: docker compose logs -f postgres_worker"
echo ""
