#!/usr/bin/env python3
"""
Initialize test database with schema and seed data for CI

Usage:
    python db/init_test_db.py

Environment variables:
    DB_HOST, DB_PORT, DB_NAME, DB_USER, DB_PASSWORD
"""
import asyncio
import asyncpg
import sys
from pathlib import Path

# Add project root to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent))

from db.database import DatabaseConnector  # noqa: E402
from db.config import DB_CONFIG  # noqa: E402


async def run_sql_file(conn: asyncpg.Connection, file_path: Path, description: str):
    """Run SQL file"""
    print(f"  ▶ {description}")
    try:
        sql = file_path.read_text(encoding='utf-8')
        await conn.execute(sql)
        print("    ✓ Success")
    except Exception as e:
        print(f"    ❌ Failed: {e}")
        raise


async def main():
    """Initialize test database"""
    print("🔧 Initializing test database...")
    print(f"Database: {DB_CONFIG['database']}")
    print(f"Host: {DB_CONFIG['host']}:{DB_CONFIG['port']}")
    print(f"User: {DB_CONFIG['user']}")
    print()

    # Connect to database
    db = DatabaseConnector()
    await db.connect()

    try:
        # Initialize schema (creates all tables)
        print("📦 Creating database schema...")
        await db.init_schema()
        print("  ✓ Schema initialized")
        print()

        # Run migrations
        print("📦 Running migrations...")
        db_dir = Path(__file__).parent

        async with db.pool.acquire() as conn:
            # Run required migrations for email tests (in dependency order)
            migrations = [
                (db_dir / "migrate_add_users.sql", "Creating users table"),
                (db_dir / "migrate_add_send_notification.sql", "Adding send_notification column to users"),
                (db_dir / "migrate_add_user_notifications.sql", "Creating user_notifications table"),
                (db_dir / "migrate_add_email_batches.sql", "Creating email_batches table"),
            ]

            for migration_file, description in migrations:
                if migration_file.exists():
                    await run_sql_file(conn, migration_file, description)
                else:
                    print(f"  ⚠ Skipping (not found): {migration_file.name}")

            print()

            # Seed test data
            print("🌱 Seeding test data...")
            seed_file = db_dir / "seed_test_data.sql"
            if seed_file.exists():
                await run_sql_file(conn, seed_file, "Inserting test data for email tests")
            else:
                print(f"  ❌ Seed file not found: {seed_file}")
                raise FileNotFoundError(f"Seed file not found: {seed_file}")

        print()
        print("✅ Test database initialized successfully!")
        print()

    finally:
        await db.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
