"""
Unit tests for refactored geocoding module
Tests models, enums, API client, repositories, and services
"""
import pytest
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch
from db.places import PlaceType, PlaceHierarchy, PlaceRepository
from workers.geocoding.enums import UNITARY_TO_CEREMONIAL_COUNTY
from workers.geocoding.models import (
    GeocodingResult,
    AddressToGeocode,
    GeocodingStats
)
from workers.geocoding.api_client import PostcodesIOClient
from workers.geocoding.repositories import AddressRepository
from workers.geocoding.services import GeocodingService

pytestmark = pytest.mark.unit


# ============================================================================
# Tests for Enums
# ============================================================================

class TestPlaceType:
    """Test PlaceType enum"""

    def test_hierarchy_levels(self):
        """Test hierarchy level ordering"""
        assert PlaceType.COUNTY.hierarchy_level == 0
        assert PlaceType.TOWN.hierarchy_level == 1
        assert PlaceType.LOCALITY.hierarchy_level == 2
        assert PlaceType.POSTCODE.hierarchy_level == 3

    def test_requires_parent(self):
        """Test parent requirement logic"""
        assert not PlaceType.COUNTY.requires_parent()
        assert PlaceType.TOWN.requires_parent()
        assert PlaceType.LOCALITY.requires_parent()
        assert PlaceType.POSTCODE.requires_parent()

    def test_enum_values(self):
        """Test enum string values"""
        assert PlaceType.COUNTY.value == 'county'
        assert PlaceType.TOWN.value == 'town'
        assert PlaceType.LOCALITY.value == 'locality'
        assert PlaceType.POSTCODE.value == 'postcode'


class TestUnitaryMapping:
    """Test unitary authority to ceremonial county mapping"""

    def test_berkshire_authorities(self):
        """Test Berkshire unitary authorities map correctly"""
        assert UNITARY_TO_CEREMONIAL_COUNTY['Reading'] == 'Berkshire'
        assert UNITARY_TO_CEREMONIAL_COUNTY['Slough'] == 'Berkshire'
        assert UNITARY_TO_CEREMONIAL_COUNTY['Windsor and Maidenhead'] == 'Berkshire'

    def test_mapping_contains_common_unitaries(self):
        """Test mapping contains expected entries"""
        assert 'Brighton and Hove' in UNITARY_TO_CEREMONIAL_COUNTY
        assert 'Southampton' in UNITARY_TO_CEREMONIAL_COUNTY
        assert 'Milton Keynes' in UNITARY_TO_CEREMONIAL_COUNTY


# ============================================================================
# Tests for Models
# ============================================================================

class TestGeocodingResult:
    """Test GeocodingResult dataclass"""

    def test_county_with_admin_county(self):
        """Test county property returns admin_county when available"""
        result = GeocodingResult(
            postcode='KT19 9PR',
            admin_county='Surrey',
            admin_district='Epsom and Ewell',
            admin_ward='West Ewell'
        )
        assert result.county == 'Surrey'

    def test_county_with_unitary_authority(self):
        """Test county property maps unitary authority"""
        result = GeocodingResult(
            postcode='RG1 1AA',
            admin_county=None,
            admin_district='Reading',
            admin_ward='Abbey'
        )
        assert result.county == 'Berkshire'  # Mapped from Reading

    def test_county_treats_pseudo_admin_county_as_missing(self):
        """
        Postcodes.io returns "(pseudo) England (UA/MD/LB)" in
        admin_county for postcodes inside unitary authorities (e.g.
        Wokingham/RG5). That placeholder must not leak into the display
        address - the UNITARY_TO_CEREMONIAL_COUNTY mapping must prevail.
        """
        result = GeocodingResult(
            postcode='RG5 3BX',
            admin_county='(pseudo) England (UA/MD/LB)',
            admin_district='Wokingham',
            admin_ward='Bulmershe & Coronation'
        )
        assert result.county == 'Berkshire'

    def test_county_fallback_to_district(self):
        """Test county property falls back to admin_district"""
        result = GeocodingResult(
            postcode='XX1 1XX',
            admin_county=None,
            admin_district='Some District',
            admin_ward='Some Ward'
        )
        assert result.county == 'Some District'

    def test_is_valid_with_complete_data(self):
        """Test is_valid with postcode and county"""
        result = GeocodingResult(
            postcode='KT19 9PR',
            admin_county='Surrey',
            admin_district='Epsom and Ewell',
            admin_ward='West Ewell'
        )
        assert result.is_valid is True

    def test_is_valid_missing_postcode(self):
        """Test is_valid returns False without postcode"""
        result = GeocodingResult(
            postcode=None,
            admin_county='Surrey',
            admin_district='Epsom and Ewell',
            admin_ward='West Ewell'
        )
        assert result.is_valid is False

    def test_is_valid_missing_county(self):
        """Test is_valid returns False without county"""
        result = GeocodingResult(
            postcode='KT19 9PR',
            admin_county=None,
            admin_district=None,
            admin_ward='West Ewell'
        )
        assert result.is_valid is False


class TestAddressToGeocode:
    """Test AddressToGeocode dataclass"""

    def test_needs_geocoding_when_place_id_null(self):
        """Test needs_geocoding returns True when place_id is None"""
        address = AddressToGeocode(
            id=1,
            latitude=Decimal('51.5074'),
            longitude=Decimal('-0.1278'),
            place_id=None,
            building='123'
        )
        assert address.needs_geocoding is True

    def test_needs_geocoding_when_place_id_set(self):
        """Test needs_geocoding returns False when place_id is set"""
        address = AddressToGeocode(
            id=1,
            latitude=Decimal('51.5074'),
            longitude=Decimal('-0.1278'),
            place_id=100,
            building='123'
        )
        assert address.needs_geocoding is False

    def test_coordinates_returns_float_tuple(self):
        """Test coordinates property returns (lat, lon) as floats"""
        address = AddressToGeocode(
            id=1,
            latitude=Decimal('51.5074'),
            longitude=Decimal('-0.1278'),
            place_id=None
        )
        lat, lon = address.coordinates
        assert isinstance(lat, float)
        assert isinstance(lon, float)
        assert lat == 51.5074
        assert lon == -0.1278


class TestPlaceHierarchy:
    """Test PlaceHierarchy dataclass"""

    def test_most_specific_id_with_postcode(self):
        """Test most_specific_id returns postcode when available"""
        hierarchy = PlaceHierarchy(
            county_id=1,
            town_id=2,
            locality_id=3,
            postcode_id=4
        )
        assert hierarchy.most_specific_id == 4

    def test_most_specific_id_without_postcode(self):
        """Test most_specific_id returns locality when postcode missing"""
        hierarchy = PlaceHierarchy(
            county_id=1,
            town_id=2,
            locality_id=3,
            postcode_id=None
        )
        assert hierarchy.most_specific_id == 3

    def test_most_specific_id_county_only(self):
        """Test most_specific_id returns county when nothing else"""
        hierarchy = PlaceHierarchy(
            county_id=1,
            town_id=None,
            locality_id=None,
            postcode_id=None
        )
        assert hierarchy.most_specific_id == 1

    def test_depth_full_hierarchy(self):
        """Test depth returns 4 for complete hierarchy"""
        hierarchy = PlaceHierarchy(
            county_id=1,
            town_id=2,
            locality_id=3,
            postcode_id=4
        )
        assert hierarchy.depth == 4

    def test_depth_county_only(self):
        """Test depth returns 1 for county only"""
        hierarchy = PlaceHierarchy(
            county_id=1,
            town_id=None,
            locality_id=None,
            postcode_id=None
        )
        assert hierarchy.depth == 1

    def test_depth_county_and_town(self):
        """Test depth returns 2 for county + town"""
        hierarchy = PlaceHierarchy(
            county_id=1,
            town_id=2,
            locality_id=None,
            postcode_id=None
        )
        assert hierarchy.depth == 2


class TestGeocodingStats:
    """Test GeocodingStats dataclass"""

    def test_success_rate_with_data(self):
        """Test success_rate calculation"""
        stats = GeocodingStats(
            total_processed=100,
            successfully_geocoded=80,
            api_failures=15,
            database_errors=5
        )
        assert stats.success_rate == 80.0

    def test_success_rate_zero_processed(self):
        """Test success_rate returns 0 when nothing processed"""
        stats = GeocodingStats()
        assert stats.success_rate == 0.0

    def test_to_dict(self):
        """Test to_dict conversion"""
        stats = GeocodingStats(
            total_processed=100,
            successfully_geocoded=75,
            api_failures=20,
            database_errors=5,
            duplicates_merged=3
        )
        result = stats.to_dict()
        assert result['total_processed'] == 100
        assert result['successfully_geocoded'] == 75
        assert result['success_rate'] == 75.0
        assert result['duplicates_merged'] == 3


# ============================================================================
# Tests for API Client
# ============================================================================

class TestPostcodesIOClient:
    """Test PostcodesIOClient"""

    @pytest.mark.asyncio
    async def test_reverse_geocode_success(self):
        """Test successful reverse geocoding"""
        # Mock HTTP response
        mock_response = MagicMock()
        mock_response.status = 200
        mock_response.json = AsyncMock(return_value={
            'status': 200,
            'result': [{
                'postcode': 'KT19 9PR',
                'admin_county': 'Surrey',
                'admin_district': 'Epsom and Ewell',
                'admin_ward': 'West Ewell'
            }]
        })
        mock_response.__aenter__ = AsyncMock(return_value=mock_response)
        mock_response.__aexit__ = AsyncMock()

        mock_session = MagicMock()
        mock_session.get = MagicMock(return_value=mock_response)

        client = PostcodesIOClient(session=mock_session)
        result = await client.reverse_geocode(51.3548, -0.2623)

        assert result is not None
        assert result.postcode == 'KT19 9PR'
        assert result.admin_county == 'Surrey'
        assert result.admin_district == 'Epsom and Ewell'

    @pytest.mark.asyncio
    async def test_reverse_geocode_no_results(self):
        """Test reverse geocoding with no results"""
        mock_response = AsyncMock()
        mock_response.status = 200
        mock_response.json = AsyncMock(return_value={
            'status': 200,
            'result': []
        })

        mock_session = AsyncMock()
        mock_session.get = MagicMock(return_value=mock_response)

        client = PostcodesIOClient(session=mock_session)
        result = await client.reverse_geocode(0.0, 0.0)

        assert result is None

    @pytest.mark.asyncio
    async def test_reverse_geocode_http_error(self):
        """Test reverse geocoding with HTTP error"""
        mock_response = AsyncMock()
        mock_response.status = 500

        mock_session = AsyncMock()
        mock_session.get = MagicMock(return_value=mock_response)

        client = PostcodesIOClient(session=mock_session)
        result = await client.reverse_geocode(51.3548, -0.2623)

        assert result is None


    @pytest.mark.asyncio
    async def test_fr123_postcodes_are_looked_up_in_bulk_a_hundred_at_a_time(self):
        """FR-12.3: the bulk lookup, None for a postcode postcodes.io does not know."""
        sent = []

        def post(url, json):
            sent.append((url, list(json["postcodes"])))
            response = MagicMock()
            response.raise_for_status = MagicMock()
            response.json = AsyncMock(return_value={"status": 200, "result": [
                {"query": p, "result": None if p.endswith("ZZ") else {"latitude": 51.4, "longitude": -1.0,
                                                                      "codes": {"admin_district": "E06000038"}}}
                for p in json["postcodes"]]})
            response.__aenter__ = AsyncMock(return_value=response)
            response.__aexit__ = AsyncMock(return_value=False)
            return response

        session = MagicMock()
        session.post = MagicMock(side_effect=post)
        postcodes = [f"RG30 {n:03d}" for n in range(150)] + ["RG30 9ZZ"]
        found = await PostcodesIOClient(session=session).lookup_postcodes(postcodes)

        assert [len(batch) for _, batch in sent] == [100, 51]
        assert sent[0][0] == "https://api.postcodes.io/postcodes"
        assert found["RG30 000"] == (51.4, -1.0, "E06000038") and found["RG30 9ZZ"] is None and len(found) == 151
        assert found["RG30 000"].area_code == "E06000038"


    @pytest.mark.asyncio
    @pytest.mark.parametrize("status, payload, expected", [
        (200, {"status": 200, "result": {"postcode": "RG2 1AT", "year_terminated": 2026, "latitude": 51.43,
                                         "longitude": -0.96}}, (51.43, -0.96)),
        (404, {"status": 404, "error": "Terminated postcode not found"}, None),
    ])
    async def test_fr123_a_retired_postcode_keeps_its_last_coordinates(self, status, payload, expected):
        response = MagicMock()
        response.status = status
        response.raise_for_status = MagicMock()
        response.json = AsyncMock(return_value=payload)
        response.__aenter__ = AsyncMock(return_value=response)
        response.__aexit__ = AsyncMock(return_value=False)
        session = MagicMock()
        session.get = MagicMock(return_value=response)

        assert await PostcodesIOClient(session=session).lookup_retired_postcode("RG2 1AT") == expected
        session.get.assert_called_once_with("https://api.postcodes.io/terminated_postcodes/RG2%201AT")


# ============================================================================
# Tests for Repositories
# ============================================================================

class TestPlaceRepository:
    """Test PlaceRepository"""

    @pytest.mark.asyncio
    async def test_get_or_create_place_creates_new(self):
        """Test creating new place (single-statement upsert, xmax=0)"""
        mock_conn = AsyncMock()
        mock_conn.fetchrow = AsyncMock(return_value=(123, True))

        repo = PlaceRepository(mock_conn)
        place_id = await repo.get_or_create_place(
            name='Surrey',
            place_type=PlaceType.COUNTY,
            parent_id=None
        )

        assert place_id == 123
        mock_conn.fetchrow.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_get_or_create_place_finds_existing(self):
        """Test finding existing place (conflict path, xmax!=0)"""
        mock_conn = AsyncMock()
        mock_conn.fetchrow = AsyncMock(return_value=(456, False))

        repo = PlaceRepository(mock_conn)
        place_id = await repo.get_or_create_place(
            name='Surrey',
            place_type=PlaceType.COUNTY,
            parent_id=None
        )

        assert place_id == 456
        mock_conn.fetchrow.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_validate_hierarchy_county_with_parent(self):
        """Test validation rejects county with parent_id"""
        mock_conn = AsyncMock()
        repo = PlaceRepository(mock_conn)

        with pytest.raises(ValueError, match="County cannot have parent_id"):
            await repo.get_or_create_place(
                name='Surrey',
                place_type=PlaceType.COUNTY,
                parent_id=100  # Invalid
            )

    @pytest.mark.asyncio
    async def test_validate_hierarchy_town_without_parent(self):
        """Test validation rejects town without parent_id"""
        mock_conn = AsyncMock()
        repo = PlaceRepository(mock_conn)

        with pytest.raises(ValueError, match="town requires parent_id"):
            await repo.get_or_create_place(
                name='Epsom',
                place_type=PlaceType.TOWN,
                parent_id=None  # Invalid
            )


class TestAddressRepository:
    """Test AddressRepository"""

    @pytest.mark.asyncio
    async def test_get_addresses_needing_geocoding(self):
        """Test fetching addresses needing geocoding"""
        mock_conn = AsyncMock()
        mock_conn.fetch = AsyncMock(return_value=[
            {
                'id': 1,
                'latitude': Decimal('51.5074'),
                'longitude': Decimal('-0.1278'),
                'place_id': None,
                'building': '123'
            }
        ])

        repo = AddressRepository(mock_conn)
        addresses = await repo.get_addresses_needing_geocoding(limit=100)

        assert len(addresses) == 1
        assert addresses[0].id == 1
        assert addresses[0].needs_geocoding is True

    @pytest.mark.asyncio
    async def test_update_address_with_place_success(self):
        """Test updating address with place_id"""
        mock_conn = AsyncMock()
        mock_conn.execute = AsyncMock(return_value='UPDATE 1')

        repo = AddressRepository(mock_conn)
        updated = await repo.update_address_with_place(
            address_id=1,
            place_id=100,
            display_address='123, Surrey, KT19 9PR'
        )

        assert updated is True

    @pytest.mark.asyncio
    async def test_update_address_already_has_place(self):
        """Test updating address that already has place_id"""
        mock_conn = AsyncMock()
        mock_conn.execute = AsyncMock(return_value='UPDATE 0')

        repo = AddressRepository(mock_conn)
        updated = await repo.update_address_with_place(
            address_id=1,
            place_id=100,
            display_address='123, Surrey, KT19 9PR'
        )

        assert updated is False

    @pytest.mark.asyncio
    async def test_merge_duplicate_address_is_transactional(self):
        """Reassign + delete must run inside a single transaction so a
        crash between them cannot orphan the duplicate address row"""
        mock_conn = MagicMock()
        mock_conn.fetchrow = AsyncMock(return_value={'id': 10})
        mock_conn.execute = AsyncMock(side_effect=['UPDATE 3', 'DELETE 1'])

        repo = AddressRepository(mock_conn)
        rows_moved = await repo.merge_duplicate_address(
            duplicate_id=10,
            target_id=20
        )

        assert rows_moved == 3
        mock_conn.transaction.assert_called_once()
        tx = mock_conn.transaction.return_value
        tx.__aenter__.assert_awaited_once()
        tx.__aexit__.assert_awaited_once()

        assert mock_conn.execute.await_count == 2
        update_call, delete_call = mock_conn.execute.await_args_list
        assert "UPDATE listing_snapshots" in update_call.args[0]
        assert update_call.args[1:] == (20, 10)
        assert "DELETE FROM addresses" in delete_call.args[0]
        assert delete_call.args[1:] == (10,)

    @pytest.mark.asyncio
    async def test_merge_duplicate_address_locks_duplicate_row(self):
        """The duplicate row must be locked (FOR UPDATE) inside the
        transaction so a concurrent update_address_with_place cannot
        re-point it at a place mid-merge"""
        mock_conn = MagicMock()
        mock_conn.fetchrow = AsyncMock(return_value={'id': 10})
        mock_conn.execute = AsyncMock(side_effect=['UPDATE 3', 'DELETE 1'])

        repo = AddressRepository(mock_conn)
        await repo.merge_duplicate_address(duplicate_id=10, target_id=20)

        mock_conn.fetchrow.assert_awaited_once()
        lock_call = mock_conn.fetchrow.await_args
        assert "FOR UPDATE" in lock_call.args[0]
        assert "FROM addresses" in lock_call.args[0]
        assert lock_call.args[1:] == (10,)

    @pytest.mark.asyncio
    async def test_merge_duplicate_address_row_already_gone(self):
        """If the duplicate row vanished (concurrent merge won), the merge
        is a no-op: returns 0 and issues no UPDATE/DELETE"""
        mock_conn = MagicMock()
        mock_conn.fetchrow = AsyncMock(return_value=None)
        mock_conn.execute = AsyncMock()

        repo = AddressRepository(mock_conn)
        rows_moved = await repo.merge_duplicate_address(
            duplicate_id=10,
            target_id=20
        )

        assert rows_moved == 0
        mock_conn.execute.assert_not_awaited()


# ============================================================================
# Tests for Services
# ============================================================================

class TestGeocodingService:
    """Test GeocodingService"""

    @pytest.mark.asyncio
    async def test_build_display_address(self):
        """Test display address building"""
        mock_api = AsyncMock()
        mock_place_repo = AsyncMock()
        mock_address_repo = AsyncMock()

        service = GeocodingService(mock_api, mock_place_repo, mock_address_repo)

        geocoding_result = GeocodingResult(
            postcode='KT19 9PR',
            admin_county='Surrey',
            admin_district='Epsom and Ewell',
            admin_ward='West Ewell'
        )

        display = service._build_display_address('123 Main St', geocoding_result)

        assert display == '123 Main St, West Ewell, Epsom and Ewell, Surrey, KT19 9PR'

    @pytest.mark.asyncio
    async def test_build_display_address_without_building(self):
        """Test display address without building"""
        mock_api = AsyncMock()
        mock_place_repo = AsyncMock()
        mock_address_repo = AsyncMock()

        service = GeocodingService(mock_api, mock_place_repo, mock_address_repo)

        geocoding_result = GeocodingResult(
            postcode='KT19 9PR',
            admin_county='Surrey',
            admin_district='Epsom and Ewell',
            admin_ward='West Ewell'
        )

        display = service._build_display_address(None, geocoding_result)

        assert display == 'West Ewell, Epsom and Ewell, Surrey, KT19 9PR'

    @pytest.mark.asyncio
    async def test_build_place_hierarchy_complete(self):
        """Test hierarchy building delegates to PlaceRepository.build_hierarchy"""
        mock_api = AsyncMock()
        mock_place_repo = AsyncMock()
        mock_place_repo.build_hierarchy = AsyncMock(
            return_value=PlaceHierarchy(
                county_id=1, town_id=2, locality_id=3, postcode_id=4
            )
        )
        mock_address_repo = AsyncMock()

        service = GeocodingService(mock_api, mock_place_repo, mock_address_repo)

        geocoding_result = GeocodingResult(
            postcode='KT19 9PR',
            admin_county='Surrey',
            admin_district='Epsom and Ewell',
            admin_ward='West Ewell'
        )

        hierarchy = await service._build_place_hierarchy(geocoding_result)

        assert hierarchy.county_id == 1
        assert hierarchy.town_id == 2
        assert hierarchy.locality_id == 3
        assert hierarchy.postcode_id == 4
        assert hierarchy.depth == 4
        mock_place_repo.build_hierarchy.assert_awaited_once_with(
            county='Surrey',
            town='Epsom and Ewell',
            locality='West Ewell',
            postcode='KT19 9PR',
            reparent_postcode=True,
        )

    @pytest.mark.asyncio
    async def test_build_place_hierarchy_requires_county(self):
        """Geocoding results without a resolvable county are rejected"""
        mock_api = AsyncMock()
        mock_place_repo = AsyncMock()
        mock_address_repo = AsyncMock()

        service = GeocodingService(mock_api, mock_place_repo, mock_address_repo)

        geocoding_result = GeocodingResult(
            postcode='KT19 9PR',
            admin_county=None,
            admin_district=None,
            admin_ward='West Ewell'
        )

        with pytest.raises(ValueError, match="County is required"):
            await service._build_place_hierarchy(geocoding_result)

        mock_place_repo.build_hierarchy.assert_not_awaited()


if __name__ == '__main__':
    pytest.main([__file__, '-v'])
