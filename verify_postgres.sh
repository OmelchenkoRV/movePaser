#!/bin/bash
# Verify PostgreSQL is running and listening

echo "=== Checking PostgreSQL Status ==="
echo ""

# Method 1: Using ss (socket statistics)
echo "1. Checking with ss command:"
if command -v ss &> /dev/null; then
    sudo ss -tlnp | grep 5432
else
    echo "  ss command not found"
fi

echo ""

# Method 2: Using lsof
echo "2. Checking with lsof:"
if command -v lsof &> /dev/null; then
    sudo lsof -i :5432
else
    echo "  lsof command not found"
fi

echo ""

# Method 3: Using pg_isready
echo "3. Using PostgreSQL's pg_isready:"
if command -v pg_isready &> /dev/null; then
    pg_isready -h localhost -U postgres
    echo "  Exit code: $?"
else
    echo "  pg_isready not found"
fi

echo ""

# Method 4: Check systemctl status
echo "4. PostgreSQL service status:"
sudo systemctl status postgresql --no-pager

echo ""
echo "=== Check Complete ==="
