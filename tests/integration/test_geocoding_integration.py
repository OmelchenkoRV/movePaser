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


@pytest.mark.skip(reason="PostcodesIO API requires real API key or rate limiting handling - TODO: add proper mocking or test credentials")
@pytest.mark.asyncio
async def test_postcodesio_client_real_api():
    """Test PostcodesIOClient with real API call (reverse geocoding)

    NOTE: GeocodingResult has: postcode, admin_county, admin_district, admin_ward
    No latitude/longitude in the result (those are inputs to reverse_geocode)
    """
    pass


@pytest.mark.skip(reason="TODO: Implement proper geocoding integration test with API mocking")
@pytest.mark.asyncio
async def test_geocode_and_save_to_database(db_connection):
    """Test reverse geocoding and saving hierarchy to database

    NOTE: Need to check actual PlaceHierarchy model structure
    and GeocodingService._build_place_hierarchy() signature
    """
    pass


@pytest.mark.skip(reason="Requires address geocoding workflow - TODO: implement based on actual geocoding service API")
@pytest.mark.asyncio
async def test_geocoding_service_full_workflow(db_connection):
    """Test complete geocoding workflow: Fetch Addresses → Reverse Geocode → Save Coordinates

    NOTE: This test is skipped because:
    - Addresses table doesn't have postcode column yet
    - geocode_addresses() method signature needs verification
    - Need to implement proper test data setup
    """
    pass
