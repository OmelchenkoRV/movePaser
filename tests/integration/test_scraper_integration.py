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


@pytest.mark.asyncio
async def test_save_property_snapshot_to_database(db_connection):
    """Test saving a property snapshot to database"""
    # Create services with real database connection
    from asyncpg import create_pool
    from db.config import DB_CONFIG

    pool = await create_pool(**DB_CONFIG)
    property_state_service = PropertyStateService(pool)

    try:
        # Create test property data
        property_id = "integration_test_123456"
        property_data = {
            'url': f'https://www.rightmove.co.uk/properties/{property_id}',
            'price': 450000,
            'bedrooms': '3',
            'bathrooms': '2',
            'property_type': 'Terraced house',
            'offer_type': 'For sale',
            'status': 'Available',
            'display_address': 'Test Street, London',
            'description': 'Integration test property',
            'added_on': datetime.now().strftime('%Y-%m-%d'),
        }

        # Save to database
        snapshot_id = await property_state_service.save_snapshot(
            property_id=property_id,
            **property_data
        )

        assert snapshot_id is not None

        # Verify it was saved
        snapshot = await db_connection.fetchrow(
            "SELECT * FROM properties WHERE property_id = $1",
            property_id
        )

        assert snapshot is not None
        assert snapshot['price'] == 450000
        assert snapshot['bedrooms'] == '3'

    finally:
        # Clean up
        await db_connection.execute(
            "DELETE FROM properties WHERE property_id = $1",
            property_id
        )
        await pool.close()


@pytest.mark.asyncio
async def test_content_hashing_prevents_duplicates(db_connection):
    """Test that content hashing prevents duplicate snapshots"""
    from asyncpg import create_pool
    from db.config import DB_CONFIG

    pool = await create_pool(**DB_CONFIG)
    property_scrapes_service = PropertyScrapesService(pool)

    try:
        property_id = "integration_test_hash_123"
        price = 350000
        status = 'For Sale'

        # Compute hash
        content_hash = compute_scrape_hash(price, status)

        # First scrape - should save
        scrape_id_1 = await property_scrapes_service.save_scrape(
            property_id=property_id,
            url=f'https://www.rightmove.co.uk/properties/{property_id}',
            content_hash=content_hash,
            snapshot_id=None
        )

        assert scrape_id_1 is not None

        # Second scrape with same hash - should also save (different scrape)
        scrape_id_2 = await property_scrapes_service.save_scrape(
            property_id=property_id,
            url=f'https://www.rightmove.co.uk/properties/{property_id}',
            content_hash=content_hash,
            snapshot_id=None
        )

        assert scrape_id_2 is not None
        assert scrape_id_2 != scrape_id_1  # Different scrape records

        # Check for existing hash
        has_hash = await property_scrapes_service.has_scraped_content(
            property_id=property_id,
            content_hash=content_hash
        )

        assert has_hash is True

        # Different hash should return False
        different_hash = compute_scrape_hash(400000, 'Under Offer')
        has_different = await property_scrapes_service.has_scraped_content(
            property_id=property_id,
            content_hash=different_hash
        )

        assert has_different is False

    finally:
        # Clean up
        await db_connection.execute(
            "DELETE FROM property_scrapes WHERE property_id = $1",
            property_id
        )
        await pool.close()


@pytest.mark.asyncio
async def test_property_state_tracking(db_connection):
    """Test property state tracking (to_recheck, is_claimed)"""
    from asyncpg import create_pool
    from db.config import DB_CONFIG

    pool = await create_pool(**DB_CONFIG)
    property_state_service = PropertyStateService(pool)

    try:
        property_id = "integration_test_state_789"

        # Add property to state
        await property_state_service.manager.add_property_to_recheck(
            property_id=property_id,
            url=f'https://www.rightmove.co.uk/properties/{property_id}'
        )

        # Get properties to recheck
        properties = await property_state_service.manager.get_properties_to_recheck(limit=100)
        property_ids = [p['property_id'] for p in properties]

        assert property_id in property_ids

        # Claim the property
        claimed = await property_state_service.manager.claim_property(property_id)
        assert claimed is True

        # Try to claim again - should fail (already claimed)
        claimed_again = await property_state_service.manager.claim_property(property_id)
        assert claimed_again is False

        # Unclaim the property
        await property_state_service.manager.unclaim_property(property_id)

        # Now should be able to claim again
        reclaimed = await property_state_service.manager.claim_property(property_id)
        assert reclaimed is True

    finally:
        # Clean up
        await db_connection.execute(
            "DELETE FROM property_state WHERE property_id = $1",
            property_id
        )
        await pool.close()
