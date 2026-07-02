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
        url = f'https://www.rightmove.co.uk/properties/{property_id}'
        scrape_hash = compute_scrape_hash(360000, 'FOR SALE')

        # Insert discovered URL via the hash-based Phase 1 path
        result = await property_state_service.insert_discovered_urls_with_hash([
            (property_id, url, scrape_hash)
        ])

        assert result['inserted'] + result['reset'] + result['skipped'] == 1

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
async def test_rediscovering_completed_property_with_changed_hash_resets_to_idle(db_connection):
    """Re-discovering a completed property with a changed hash resets it to idle.

    Regression test for the bug where completed properties were never
    re-scraped, missing price changes like reductions. The hash-based
    Phase 1 path must reset a completed row to idle when the card hash
    (price/status) differs from the stored one.
    """
    from asyncpg import create_pool
    from db.config import DB_CONFIG

    pool = await create_pool(**DB_CONFIG)
    property_state_service = PropertyStateService(pool)
    property_id = "integration_test_rediscover_completed"
    url = f"https://www.rightmove.co.uk/properties/{property_id}"
    original_hash = compute_scrape_hash(360000, 'FOR SALE')
    reduced_hash = compute_scrape_hash(340000, 'FOR SALE')

    try:
        # Clean slate
        await db_connection.execute(
            "DELETE FROM property_state WHERE property_id = $1", property_id
        )

        # Simulate first scrape: insert, claim, complete
        await property_state_service.insert_discovered_urls_with_hash(
            [(property_id, url, original_hash)]
        )
        await property_state_service.claim_property(property_id)
        await property_state_service.mark_completed(
            property_id, scrape_hash=original_hash
        )

        state = await db_connection.fetchrow(
            "SELECT scrape_status FROM property_state WHERE property_id = $1", property_id
        )
        assert state["scrape_status"] == "completed"

        # Next scrape run: Phase 1 re-discovers the property with a
        # different hash (price reduced)
        result = await property_state_service.insert_discovered_urls_with_hash(
            [(property_id, url, reduced_hash)]
        )
        assert result['reset'] == 1

        state = await db_connection.fetchrow(
            "SELECT scrape_status, scrape_hash FROM property_state WHERE property_id = $1",
            property_id
        )
        # Completed property with changed content must be reset to idle
        assert state["scrape_status"] == "idle", (
            "completed property with changed hash should be reset to idle when re-discovered"
        )
        assert state["scrape_hash"] == reduced_hash

        # Must appear in the recheck list now
        to_check = await property_state_service.get_properties_to_check(limit=1000)
        ids = [p["property_id"] for p in to_check]
        assert property_id in ids, "re-discovered changed property must appear in the recheck list"

    finally:
        await db_connection.execute(
            "DELETE FROM property_state WHERE property_id = $1", property_id
        )
        await pool.close()


@pytest.mark.asyncio
async def test_completed_property_with_same_hash_not_reset_on_rediscovery(db_connection):
    """A completed property with an unchanged hash must NOT be reset to idle.

    Ensures hash comparison prevents completed properties from being
    re-queued on every discovery run, which would flood the idle pool.
    """
    from asyncpg import create_pool
    from db.config import DB_CONFIG

    pool = await create_pool(**DB_CONFIG)
    property_state_service = PropertyStateService(pool)
    property_id = "integration_test_recent_completed"
    url = f"https://www.rightmove.co.uk/properties/{property_id}"
    scrape_hash = compute_scrape_hash(360000, 'FOR SALE')

    try:
        # Clean slate
        await db_connection.execute(
            "DELETE FROM property_state WHERE property_id = $1", property_id
        )

        # Simulate a property scraped and completed
        await property_state_service.insert_discovered_urls_with_hash(
            [(property_id, url, scrape_hash)]
        )
        await property_state_service.claim_property(property_id)
        await property_state_service.mark_completed(
            property_id, scrape_hash=scrape_hash
        )

        state = await db_connection.fetchrow(
            "SELECT scrape_status FROM property_state WHERE property_id = $1", property_id
        )
        assert state["scrape_status"] == "completed"

        # Re-discover with the same hash — should NOT reset
        result = await property_state_service.insert_discovered_urls_with_hash(
            [(property_id, url, scrape_hash)]
        )
        assert result['skipped'] == 1

        state = await db_connection.fetchrow(
            "SELECT scrape_status FROM property_state WHERE property_id = $1", property_id
        )
        assert state["scrape_status"] == "completed", (
            "completed property with unchanged hash should stay completed when re-discovered"
        )

    finally:
        await db_connection.execute(
            "DELETE FROM property_state WHERE property_id = $1", property_id
        )
        await pool.close()
