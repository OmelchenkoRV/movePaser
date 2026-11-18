"""
Integration test fixtures

Fixtures for tests that use real database connections and external APIs.
"""
import pytest
import asyncpg
from db.config import DB_CONFIG


@pytest.fixture
async def db_connection():
    """Provide a real database connection for integration tests"""
    conn = await asyncpg.connect(**DB_CONFIG)
    try:
        yield conn
    finally:
        await conn.close()


@pytest.fixture
async def email_test_data(db_connection):
    """Load test data for email integration tests"""
    # Query test user
    user = await db_connection.fetchrow(
        "SELECT id, email, name FROM users WHERE email = 'test@example.com'"
    )

    # Query test property snapshots
    snapshots = await db_connection.fetch(
        """
        SELECT
            p.id as snapshot_id,
            p.listing_id,
            p.price,
            p.bedrooms,
            pt.name as property_type,
            ot.name as offer_type,
            s.name as status,
            a.display_address,
            p.description,
            ls.url,
            p.added_on,
            p.reduced_on,
            p.created_at
        FROM listing_snapshots p
        JOIN property_types pt ON p.property_type_id = pt.id
        JOIN offer_types ot ON p.offer_type_id = ot.id
        JOIN statuses s ON p.status_id = s.id
        JOIN addresses a ON p.address_id = a.id
        LEFT JOIN listing_state ls ON ls.listing_id = p.listing_id
        ORDER BY p.created_at DESC
        LIMIT 10
        """
    )

    return {
        'user': dict(user) if user else None,
        'snapshots': [dict(s) for s in snapshots]
    }
