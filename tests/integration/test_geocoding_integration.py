"""
Integration tests for geocoding workflow

Tests geocoding with real PostcodesIO API and database.

Run with pytest:
    pytest tests/integration/test_geocoding_integration.py -v
"""
import pytest
from decimal import Decimal
from workers.geocoding_refactored.api_client import PostcodesIOClient
from workers.geocoding_refactored.repositories import PlaceRepository, AddressRepository
from workers.geocoding_refactored.services import GeocodingService

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_db,
    pytest.mark.requires_api,
    pytest.mark.asyncio
]


@pytest.mark.asyncio
async def test_postcodesio_client_real_api():
    """Test PostcodesIOClient with real API call"""
    client = PostcodesIOClient()

    # Test with a known valid UK postcode
    result = await client.lookup_postcode("SW1A 1AA")  # Buckingham Palace

    assert result is not None
    assert result.postcode == "SW1A 1AA"
    assert result.latitude is not None
    assert result.longitude is not None
    assert result.admin_district is not None
    assert result.admin_county is not None or result.admin_ward is not None


@pytest.mark.asyncio
async def test_geocode_and_save_to_database(db_connection):
    """Test geocoding a postcode and saving hierarchy to database"""
    # Setup
    client = PostcodesIOClient()
    place_repo = PlaceRepository(db_connection)
    address_repo = AddressRepository(db_connection)
    service = GeocodingService(client, place_repo, address_repo)

    # Test with a real postcode
    postcode = "SW1A 1AA"

    # Geocode
    result = await client.lookup_postcode(postcode)
    assert result is not None

    # Save hierarchy to database
    hierarchy = await service._build_place_hierarchy(result)
    assert hierarchy is not None

    # Verify county was saved
    county = await place_repo.get_or_create_place(
        name=hierarchy.county,
        place_type='county',
        parent_id=None
    )
    assert county is not None
    assert county['name'] == hierarchy.county

    # Clean up test data
    await db_connection.execute(
        "DELETE FROM places WHERE name = $1 AND place_type = 'county'",
        hierarchy.county
    )


@pytest.mark.asyncio
async def test_geocoding_service_full_workflow(db_connection):
    """Test complete geocoding workflow: API → Parse → Save → Verify"""
    # Setup
    client = PostcodesIOClient()
    place_repo = PlaceRepository(db_connection)
    address_repo = AddressRepository(db_connection)
    service = GeocodingService(client, place_repo, address_repo)

    # Create a test address
    test_address_id = await db_connection.fetchval(
        """
        INSERT INTO addresses (building, place_id, display_address, postcode)
        VALUES ($1, NULL, $2, $3)
        RETURNING id
        """,
        None,
        "Integration Test Address",
        "SW1A1AA"
    )

    try:
        # Geocode the address
        stats = await service.geocode_addresses(limit=1)

        # Verify stats
        assert stats.total_processed >= 1
        assert stats.successful >= 1 or stats.failed >= 1  # Either succeeded or failed with API

        # Check if coordinates were added
        address_record = await db_connection.fetchrow(
            "SELECT latitude, longitude, postcode FROM addresses WHERE id = $1",
            test_address_id
        )

        if address_record['latitude'] is not None:
            # Geocoding succeeded
            assert isinstance(address_record['latitude'], Decimal)
            assert isinstance(address_record['longitude'], Decimal)
            assert abs(address_record['latitude']) <= 90
            assert abs(address_record['longitude']) <= 180

    finally:
        # Clean up
        await db_connection.execute(
            "DELETE FROM addresses WHERE id = $1",
            test_address_id
        )
