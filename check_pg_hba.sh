#!/bin/bash
# Check pg_hba.conf for Docker network access

PG_VERSION=$(psql --version | grep -oP '\d+' | head -1)
PG_HBA="/etc/postgresql/${PG_VERSION}/main/pg_hba.conf"

echo "=== Checking pg_hba.conf ==="
echo "File: $PG_HBA"
echo ""

# Check for Docker network
if grep -q "172.17.0.0/16" "$PG_HBA"; then
    echo "✓ Docker network (172.17.0.0/16) is allowed"
else
    echo "✗ Docker network (172.17.0.0/16) NOT found"
    echo ""
    echo "Run this to add it:"
    echo "sudo sed -i '/# IPv4 local connections:/a host    all             all             172.17.0.0/16           md5' $PG_HBA"
    echo "sudo systemctl restart postgresql"
fi

echo ""
echo "Current pg_hba.conf rules:"
sudo grep -v "^#" "$PG_HBA" | grep -v "^$"
