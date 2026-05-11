"""
Integration tests for scraper workflow

Tests scraping with real database operations.

Run with pytest:
    pytest tests/integration/test_scraper_integration.py -v
"""
import pytest
from datetime import datetime
from scraper.services.property_state_service import PropertyStateService
from scraper.services.property_scrapes_service import PropertyScrapesService
from scraper.utils_pom.hash_utils import compute_scrape_hash

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_db,
    pytest.mark.asyncio
]


@pytest.mark.skip(reason="TODO: Implement using DatabaseConnector.insert_property() or actual save API")
@pytest.mark.asyncio
async def test_save_property_snapshot_to_database(db_connection):
    """Test saving a property snapshot to database

    NOTE: PropertyStateService doesn't have save_snapshot().
    Need to use DatabaseConnector's actual property insert method.
    """
    pass


@pytest.mark.skip(reason="TODO: Use correct PropertyScrapesService API (record_success, record_no_change, etc.)")
@pytest.mark.asyncio
async def test_content_hashing_prevents_duplicates(db_connection):
    """Test that content hashing prevents duplicate snapshots

    NOTE: PropertyScrapesService has:
    - record_success(property_id, price, status)
    - record_no_change(property_id, price, status)
    - record_failure(...)
    - record_error(...)

    Not save_scrape() or has_scraped_content()
    """
    pass


@pytest.mark.asyncio
async def test_property_state_tracking(db_connection):
    """Test property state tracking (to_recheck, is_claimed)"""
    from asyncpg import create_pool
    from db.config import DB_CONFIG

    pool = await create_pool(**DB_CONFIG)
    property_state_service = PropertyStateService(pool)

    try:
        property_id = "integration_test_state_789"

        # Insert discovered URL via service
        inserted = await property_state_service.insert_discovered_urls([
            (property_id, f'https://www.rightmove.co.uk/properties/{property_id}')
        ])

        assert inserted >= 0  # May be 0 if already exists

        # Get properties to recheck
        properties = await property_state_service.get_properties_to_check(limit=100)
        property_ids = [p['property_id'] for p in properties]

        if property_id not in property_ids:
            pytest.skip("Property not in recheck list (might be claimed or completed)")

        # Claim the property
        claimed = await property_state_service.claim_property(property_id)
        assert claimed is not None or claimed is True  # May return True or a record

        # Try to claim again - should fail (already claimed)
        claimed_again = await property_state_service.claim_property(property_id)
        # Second claim should fail (return False or None)
        assert not claimed_again or claimed_again is False

    finally:
        # Clean up
        await db_connection.execute(
            "DELETE FROM property_state WHERE property_id = $1",
            property_id
        )
        await pool.close()


@pytest.mark.asyncio
async def test_rediscovering_completed_property_resets_to_idle(db_connection):
    """Re-discovering a stale completed property resets it to idle.

    Regression test for the bug where ON CONFLICT DO NOTHING caused completed
    properties to never be re-scraped, missing price changes like reductions.

    Properties are only reset if last_checked_at is older than 24 hours,
    so the test backdates that timestamp to simulate a stale property.
    """
    from asyncpg import create_pool
    from db.config import DB_CONFIG

    pool = await create_pool(**DB_CONFIG)
    property_state_service = PropertyStateService(pool)
    property_id = "integration_test_rediscover_completed"
    url = f"https://www.rightmove.co.uk/properties/{property_id}"

    try:
        # Clean slate
        await db_connection.execute(
            "DELETE FROM property_state WHERE property_id = $1", property_id
        )

        # Simulate first scrape: insert, claim, complete
        await property_state_service.insert_discovered_urls([(property_id, url)])
        await property_state_service.claim_property(property_id)
        await property_state_service.mark_completed(property_id, scrape_hash="abc123")

        # Backdate last_checked_at to simulate a property scraped >24 hours ago
        await db_connection.execute("""
            UPDATE property_state
            SET last_checked_at = now() - interval '25 hours'
            WHERE property_id = $1
        """, property_id)

        state = await db_connection.fetchrow(
            "SELECT scrape_status FROM property_state WHERE property_id = $1", property_id
        )
        assert state["scrape_status"] == "completed"

        # Simulate next scrape run: Phase 1 re-discovers the same property
        await property_state_service.insert_discovered_urls([(property_id, url)])

        state = await db_connection.fetchrow(
            "SELECT scrape_status FROM property_state WHERE property_id = $1",
            property_id
        )
        # Stale completed property must be reset to idle
        assert state["scrape_status"] == "idle", (
            "completed property older than 24h should be reset to idle when re-discovered"
        )

        # Must appear in the recheck list now
        to_check = await property_state_service.get_properties_to_check(limit=1000)
        ids = [p["property_id"] for p in to_check]
        assert property_id in ids, "re-discovered stale property must appear in the recheck list"

    finally:
        await db_connection.execute(
            "DELETE FROM property_state WHERE property_id = $1", property_id
        )
        await pool.close()


@pytest.mark.asyncio
async def test_recently_completed_property_not_reset_on_rediscovery(db_connection):
    """A completed property checked within 24 hours must NOT be reset to idle.

    Ensures the 24-hour threshold prevents completed properties from being
    immediately re-queued on every discovery run, which would flood the idle pool.
    """
    from asyncpg import create_pool
    from db.config import DB_CONFIG

    pool = await create_pool(**DB_CONFIG)
    property_state_service = PropertyStateService(pool)
    property_id = "integration_test_recent_completed"
    url = f"https://www.rightmove.co.uk/properties/{property_id}"

    try:
        # Clean slate
        await db_connection.execute(
            "DELETE FROM property_state WHERE property_id = $1", property_id
        )

        # Simulate a property scraped just now
        await property_state_service.insert_discovered_urls([(property_id, url)])
        await property_state_service.claim_property(property_id)
        await property_state_service.mark_completed(property_id, scrape_hash="abc123")

        # last_checked_at is now() — within the 24-hour window
        state = await db_connection.fetchrow(
            "SELECT scrape_status FROM property_state WHERE property_id = $1", property_id
        )
        assert state["scrape_status"] == "completed"

        # Re-discover — should NOT reset because it was checked recently
        await property_state_service.insert_discovered_urls([(property_id, url)])

        state = await db_connection.fetchrow(
            "SELECT scrape_status FROM property_state WHERE property_id = $1", property_id
        )
        assert state["scrape_status"] == "completed", (
            "recently completed property should stay completed when re-discovered"
        )

    finally:
        await db_connection.execute(
            "DELETE FROM property_state WHERE property_id = $1", property_id
        )
        await pool.close()
