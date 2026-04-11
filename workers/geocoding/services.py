"""
Business logic layer for geocoding operations
Orchestrates API calls, database operations, and hierarchy building
"""
from typing import Optional
import asyncpg
from .api_client import PostcodesIOClient
from .repositories import PlaceRepository, AddressRepository
from .models import (
    AddressToGeocode,
    GeocodingResult,
    PlaceHierarchy,
    GeocodingStats
)
from .enums import PlaceType


class GeocodingService:
    """
    Orchestrates the geocoding workflow

    Responsibilities:
        - Fetch addresses needing geocoding
        - Call postcodes.io API
        - Build place hierarchy (county → town → locality → postcode)
        - Update addresses with results
        - Handle duplicate detection and merging
        - Track statistics
    """

    def __init__(
        self,
        api_client: PostcodesIOClient,
        place_repo: PlaceRepository,
        address_repo: AddressRepository
    ):
        """
        Initialize service with dependencies

        Args:
            api_client: Client for postcodes.io API
            place_repo: Repository for places table operations
            address_repo: Repository for addresses table operations
        """
        self.api_client = api_client
        self.place_repo = place_repo
        self.address_repo = address_repo

    async def geocode_address(
        self,
        address: AddressToGeocode
    ) -> bool:
        """
        Geocode a single address

        Steps:
            1. Call postcodes.io API
            2. Build place hierarchy
            3. Update address with most specific place_id
            4. Handle duplicates if needed

        Args:
            address: Address to geocode

        Returns:
            True if successfully geocoded, False otherwise
        """
        # Get geocoding data from API
        lat, lon = address.coordinates
        geocoding_result = await self.api_client.reverse_geocode(lat, lon)

        if not geocoding_result or not geocoding_result.is_valid:
            print(f"[SERVICE] No valid geocoding result for address {address.id}")
            return False

        # Build place hierarchy
        try:
            hierarchy = await self._build_place_hierarchy(geocoding_result)
        except Exception as e:
            print(
                f"[SERVICE] Failed to build hierarchy for address {address.id}: {e}"
            )
            return False

        # Get the most specific place ID to link to address
        place_id = hierarchy.most_specific_id

        # Build enriched display address
        display_address = self._build_display_address(
            address.building,
            geocoding_result
        )

        # Update address with place_id
        try:
            updated = await self.address_repo.update_address_with_place(
                address.id,
                place_id,
                display_address
            )

            if updated:
                print(
                    f"[SERVICE] Geocoded address {address.id} → "
                    f"place {place_id} (depth={hierarchy.depth})"
                )
                return True
            else:
                print(
                    f"[SERVICE] Address {address.id} already had place_id "
                    "(concurrent update)"
                )
                return False

        except asyncpg.UniqueViolationError:
            # Duplicate (building, place_id) - merge it
            print(
                f"[SERVICE] Duplicate detected for address {address.id}, merging..."
            )
            await self._handle_duplicate(address, place_id)
            return True

    async def process_batch(
        self,
        batch_size: int = 100
    ) -> GeocodingStats:
        """
        Process a batch of addresses needing geocoding

        Args:
            batch_size: Maximum addresses to process

        Returns:
            Statistics from the batch operation
        """
        stats = GeocodingStats()

        # Fetch addresses needing geocoding
        addresses = await self.address_repo.get_addresses_needing_geocoding(
            limit=batch_size
        )

        if not addresses:
            print("[SERVICE] No addresses to geocode")
            return stats

        print(f"[SERVICE] Processing {len(addresses)} addresses...")

        # Process each address
        for address in addresses:
            stats.total_processed += 1

            try:
                success = await self.geocode_address(address)

                if success:
                    stats.successfully_geocoded += 1
                else:
                    stats.api_failures += 1

            except Exception as e:
                print(
                    f"[SERVICE] Unexpected error geocoding address {address.id}: {e}"
                )
                stats.database_errors += 1

        return stats

    async def _build_place_hierarchy(
        self,
        geocoding_result: GeocodingResult
    ) -> PlaceHierarchy:
        """
        Build complete place hierarchy from geocoding result

        Creates/retrieves places in order: county → town → locality → postcode

        Args:
            geocoding_result: Result from postcodes.io API

        Returns:
            PlaceHierarchy with all place IDs

        Raises:
            Exception: If hierarchy building fails
        """
        # Level 1: County (no parent)
        county_name = geocoding_result.county
        if not county_name:
            raise ValueError("County is required for geocoding")

        county_id = await self.place_repo.get_or_create_place(
            name=county_name,
            place_type=PlaceType.COUNTY,
            parent_id=None
        )

        # Level 2: Town (parent = county)
        town_id = None
        if geocoding_result.admin_district:
            town_id = await self.place_repo.get_or_create_place(
                name=geocoding_result.admin_district,
                place_type=PlaceType.TOWN,
                parent_id=county_id
            )

        # Level 3: Locality (parent = town or county)
        locality_id = None
        if geocoding_result.admin_ward:
            parent_id = town_id if town_id else county_id
            locality_id = await self.place_repo.get_or_create_place(
                name=geocoding_result.admin_ward,
                place_type=PlaceType.LOCALITY,
                parent_id=parent_id
            )

        # Level 4: Postcode (parent = locality, town, or county)
        postcode_id = None
        if geocoding_result.postcode:
            # Parent is most specific place available
            parent_id = locality_id or town_id or county_id
            postcode_id = await self.place_repo.get_or_create_place(
                name=geocoding_result.postcode,
                place_type=PlaceType.POSTCODE,
                parent_id=parent_id
            )

        return PlaceHierarchy(
            county_id=county_id,
            town_id=town_id,
            locality_id=locality_id,
            postcode_id=postcode_id
        )

    def _build_display_address(
        self,
        building: Optional[str],
        geocoding_result: GeocodingResult
    ) -> str:
        """
        Build enriched display address from components

        Format: "Building, Locality, Town, County, Postcode"
        Omits None/empty components.

        Args:
            building: Building name/number (may be None)
            geocoding_result: Geocoding data with location names

        Returns:
            Formatted display address string
        """
        components = []

        if building:
            components.append(building)

        if geocoding_result.admin_ward:
            components.append(geocoding_result.admin_ward)

        if geocoding_result.admin_district:
            components.append(geocoding_result.admin_district)

        if geocoding_result.county:
            components.append(geocoding_result.county)

        if geocoding_result.postcode:
            components.append(geocoding_result.postcode)

        return ", ".join(components)

    async def _handle_duplicate(
        self,
        duplicate_address: AddressToGeocode,
        place_id: int
    ) -> None:
        """
        Handle duplicate address (building, place_id) conflict

        Steps:
            1. Find existing address with same building and place_id
            2. Merge duplicate into existing (reassign properties)
            3. Delete duplicate

        Args:
            duplicate_address: Address that caused the conflict
            place_id: Place ID that caused uniqueness violation
        """
        # Find existing address
        existing = await self.address_repo.find_existing_address(
            building=duplicate_address.building or "",
            place_id=place_id
        )

        if not existing:
            print(
                f"[SERVICE] Could not find existing address for duplicate "
                f"{duplicate_address.id} (race condition?)"
            )
            return

        # Merge duplicate into existing
        properties_moved = await self.address_repo.merge_duplicate_address(
            duplicate_id=duplicate_address.id,
            target_id=existing['id']
        )

        print(
            f"[SERVICE] Merged duplicate address {duplicate_address.id} → "
            f"{existing['id']} ({properties_moved} properties moved)"
        )


async def create_geocoding_service(
    conn: asyncpg.Connection,
    api_client: Optional[PostcodesIOClient] = None
) -> GeocodingService:
    """
    Factory function to create GeocodingService with dependencies

    Args:
        conn: Database connection
        api_client: Optional API client (creates new one if not provided)

    Returns:
        Configured GeocodingService instance
    """
    # Create repositories
    place_repo = PlaceRepository(conn)
    address_repo = AddressRepository(conn)

    # Create or use provided API client
    if api_client is None:
        import aiohttp
        session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=10)
        )
        api_client = PostcodesIOClient(session)

    return GeocodingService(
        api_client=api_client,
        place_repo=place_repo,
        address_repo=address_repo
    )
