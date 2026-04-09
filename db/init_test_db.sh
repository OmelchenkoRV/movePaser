#!/bin/bash
# Initialize test database with schema and seed data
# Usage: ./db/init_test_db.sh
#
# Environment variables:
#   DB_HOST, DB_PORT, DB_NAME, DB_USER, DB_PASSWORD

set -e  # Exit on error

echo "🔧 Initializing test database..."

# Database connection parameters
PGHOST="${DB_HOST:-localhost}"
PGPORT="${DB_PORT:-5432}"
PGDATABASE="${DB_NAME:-rightmove_test}"
PGUSER="${DB_USER:-postgres}"
PGPASSWORD="${DB_PASSWORD:-test_password}"

export PGHOST PGPORT PGDATABASE PGUSER PGPASSWORD

# Function to run SQL file
run_sql() {
    local file=$1
    local description=$2
    echo "  ▶ $description"
    psql -f "$file" -q || {
        echo "    ❌ Failed to run: $file"
        exit 1
    }
}

echo ""
echo "📦 Running migrations..."

# Run migrations in order (based on dependencies)
run_sql "db/migrate_add_users.sql" "Creating users table"
run_sql "db/migrate_add_user_notifications.sql" "Creating user_notifications table"

# Note: Add other required migrations here as needed
# Example:
# run_sql "db/migrate_add_property_state.sql" "Creating property_state table"
# run_sql "db/migrate_add_property_scrapes.sql" "Creating property_scrapes table"

echo ""
echo "🌱 Seeding test data..."
run_sql "db/seed_test_data.sql" "Inserting test data for email tests"

echo ""
echo "✅ Test database initialized successfully!"
echo ""
echo "Database: $PGDATABASE"
echo "Host: $PGHOST:$PGPORT"
echo "User: $PGUSER"
echo ""
