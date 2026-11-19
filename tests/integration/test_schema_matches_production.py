"""
The test database has production's column types and rules (Alembic 027),
so tests fail where production would. Production's tables are older than
the migration baseline and differ from what it creates; revision 026
passed every test and failed on production for that reason.
"""
import asyncpg
import pytest

from db.config import DB_CONFIG

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.asyncio]


@pytest.fixture
async def conn():
    conn = await asyncpg.connect(**DB_CONFIG)
    try:
        yield conn
    finally:
        await conn.close()


@pytest.mark.parametrize("table, column, expected", [
    ("listing_snapshots", "created_at", "timestamp with time zone"),
    ("listing_snapshots", "latitude", "double precision"),
    ("listing_snapshots", "longitude", "double precision"),
    ("places", "created_at", "timestamp with time zone"),
])
async def test_column_types_are_productions(conn, table, column, expected):
    found = await conn.fetchval(
        """SELECT format_type(atttypid, atttypmod) FROM pg_attribute
           WHERE attrelid = $1::regclass AND attname = $2""", table, column)
    assert found == expected


@pytest.mark.parametrize("table, kind, columns", [
    ("listing_snapshots", "c", ["price"]),
    ("listing_snapshots", "c", ["size"]),
    ("listing_snapshots", "c", ["latitude"]),
    ("listing_snapshots", "c", ["longitude"]),
    ("listing_snapshots", "c", ["council_tax_band"]),
    ("listing_snapshots", "u", ["created_at", "listing_id"]),
    ("addresses", "u", ["display_address"]),
])
async def test_productions_rules_are_enforced(conn, table, kind, columns):
    found = await conn.fetchval(
        """SELECT count(*) FROM pg_constraint c
           WHERE c.conrelid = $1::regclass AND c.contype::text = $2
             AND (SELECT array_agg(a.attname::text ORDER BY a.attname::text) FROM pg_attribute a
                  WHERE a.attrelid = c.conrelid AND a.attnum = ANY (c.conkey)) = $3::text[]""",
        table, kind, columns)
    assert found == 1


async def test_a_second_address_with_the_same_display_text_is_refused(conn):
    transaction = conn.transaction()
    await transaction.start()
    try:
        await conn.execute("INSERT INTO addresses (building, display_address) VALUES ('Itest Lane', 'Itest Lane, X')")
        with pytest.raises(asyncpg.UniqueViolationError):
            await conn.execute("INSERT INTO addresses (building, display_address) VALUES ('Itest Lane', 'Itest Lane, X')")
    finally:
        await transaction.rollback()
