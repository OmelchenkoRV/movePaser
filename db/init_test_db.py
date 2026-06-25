#!/usr/bin/env python3
"""
Initialize test database with schema and seed data for CI.

Usage:
    python db/init_test_db.py

Environment variables:
    DB_HOST, DB_PORT, DB_NAME, DB_USER, DB_PASSWORD

Schema is owned by Alembic - the previous direct call to
DatabaseConnector.init_schema() was removed (Alembic 012 captures the
full baseline). The script:
  1. Marks the empty DB as "already at revision 011" via `alembic stamp`,
     so the chain of migrations 001-011 (which only ADD/ALTER/DROP and
     would all fail against an empty DB) is skipped.
  2. Runs `alembic upgrade head`, which applies 012 - the comprehensive
     CREATE TABLE / CREATE INDEX / function / trigger / seed-row
     baseline (idempotent, uses IF NOT EXISTS / OR REPLACE / ON CONFLICT).
  3. Seeds the test data needed by email integration tests.

Implementation note: Alembic's Python API (`command.stamp`,
`command.upgrade`) is SYNC, but our alembic/env.py wraps the migration
run in `asyncio.run(...)`. If init_test_db.py itself runs inside an
event loop (e.g. via `asyncio.run(main())`), Alembic's inner
`asyncio.run` raises "cannot be called from a running event loop". So
the Alembic calls happen synchronously here, then asyncio is started
only for the asyncpg seed step at the end.
"""
import asyncio
import asyncpg
import sys
from pathlib import Path

# Add project root to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent))

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402

from db.config import DB_CONFIG  # noqa: E402


def _alembic_config() -> Config:
    """Build an Alembic Config pointed at the repo's alembic.ini."""
    ini = Path(__file__).parent.parent / "alembic.ini"
    cfg = Config(str(ini))
    # alembic/env.py reads DB_CONFIG from db.config, so no URL override
    # needed here - the same env vars CI sets for asyncpg cover Alembic.
    return cfg


async def _seed(seed_file: Path) -> None:
    """Apply seed_test_data.sql via asyncpg."""
    conn = await asyncpg.connect(**DB_CONFIG)
    try:
        sql = seed_file.read_text(encoding="utf-8")
        await conn.execute(sql)
    finally:
        await conn.close()


def main() -> None:
    print("Initializing test database via Alembic...")
    print(f"Database: {DB_CONFIG['database']}")
    print(f"Host:     {DB_CONFIG['host']}:{DB_CONFIG['port']}")
    print(f"User:     {DB_CONFIG['user']}")
    print()

    cfg = _alembic_config()

    # Step 1: mark the empty DB as "already at 011" so the chain of
    # migrations 001-011 (which ALTER/ADD/DROP and would fail on an
    # empty database) is skipped. Migration 012 then runs on top and
    # creates the entire baseline schema.
    print("[1/3] alembic stamp 011 (skip the pre-baseline migration chain)")
    command.stamp(cfg, "011")
    print("    [OK]")
    print()

    # Step 2: alembic upgrade head - runs the consolidated baseline 012
    # (idempotent CREATE TABLE IF NOT EXISTS / OR REPLACE / ON CONFLICT).
    print("[2/3] alembic upgrade head (apply baseline schema)")
    command.upgrade(cfg, "head")
    print("    [OK]")
    print()

    # Step 3: seed test data for email integration tests. Wraps the
    # asyncpg call in its own event loop so it doesn't collide with
    # the one Alembic's env.py uses internally.
    print("[3/3] Seeding test data...")
    seed_file = Path(__file__).parent / "seed_test_data.sql"
    if not seed_file.exists():
        raise FileNotFoundError(f"Seed file not found: {seed_file}")
    asyncio.run(_seed(seed_file))
    print("    [OK]")
    print()

    print("[OK] Test database initialized successfully")
    print()


if __name__ == "__main__":
    main()
