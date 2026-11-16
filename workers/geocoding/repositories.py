"""
Repository layer for geocoding database operations

Places writes live in db.places.PlaceRepository (the single writer
shared with the scraper save path); this module keeps the
geocoding-specific address operations.
"""
import logging
from typing import List, Optional

import asyncpg
from .models import AddressToGeocode


logger = logging.getLogger(__name__)


class AddressRepository:
    """
    Database operations for addresses table

    Handles address geocoding updates and duplicate resolution.
    """

    def __init__(self, conn: asyncpg.Connection):
        """
        Initialize repository with database connection

        Args:
            conn: Active asyncpg database connection
        """
        self.conn = conn

    async def get_addresses_needing_geocoding(
        self,
        limit: int = 100
    ) -> List[AddressToGeocode]:
        """
        Fetch addresses that need geocoding

        Criteria:
            - Has coordinates (from listing_snapshots table)
            - Missing place_id in addresses table

        Uses DISTINCT ON to avoid duplicate coordinates.

        Args:
            limit: Maximum addresses to fetch

        Returns:
            List of AddressToGeocode objects
        """
        rows = await self.conn.fetch(
            """
            SELECT DISTINCT ON (p.latitude, p.longitude)
                a.id, p.latitude, p.longitude, a.place_id, a.building
            FROM addresses a
            JOIN listing_snapshots p ON p.address_id = a.id
            WHERE p.latitude IS NOT NULL
              AND p.longitude IS NOT NULL
              AND a.place_id IS NULL
            ORDER BY p.latitude, p.longitude, a.id DESC
            LIMIT $1
            """,
            limit
        )

        return [AddressToGeocode(**dict(row)) for row in rows]

    async def update_address_with_place(
        self,
        address_id: int,
        place_id: int,
        display_address: str
    ) -> bool:
        """
        Update address with geocoding results

        Args:
            address_id: Address ID to update
            place_id: Place ID to link
            display_address: Enriched display address

        Returns:
            True if updated, False if already had place_id

        Raises:
            asyncpg.UniqueViolationError: If (building, place_id) already exists
        """
        result = await self.conn.execute(
            """
            UPDATE addresses
            SET place_id = $1, display_address = $2
            WHERE id = $3 AND place_id IS NULL
            """,
            place_id,
            display_address,
            address_id
        )

        rows_updated = int(result.split()[-1])
        return rows_updated > 0

    async def find_canonical_address_by_coordinates(
        self,
        latitude: float,
        longitude: float,
        exclude_id: int
    ) -> Optional[dict]:
        """
        Find a canonical (already geocoded) address at the same coordinates.

        Used after geocoding a stub to detect duplicates that differ only in
        building name text (e.g. "Durham Road" vs "Durham Road, Stevenage").
        Coordinate equality is a stronger signal than string matching.

        Only returns a result when exactly one other geocoded address exists at
        those coordinates, to avoid ambiguous merges.

        Args:
            latitude: Property latitude
            longitude: Property longitude
            exclude_id: The stub address ID being geocoded (excluded from results)

        Returns:
            Address record to merge into, or None
        """
        return await self.conn.fetchrow(
            """
            SELECT a.id, a.display_address
            FROM addresses a
            JOIN listing_snapshots p ON p.address_id = a.id
            WHERE p.latitude = $1
              AND p.longitude = $2
              AND a.place_id IS NOT NULL
              AND a.id != $3
              AND (
                  SELECT COUNT(DISTINCT a2.id)
                  FROM addresses a2
                  JOIN listing_snapshots p2 ON p2.address_id = a2.id
                  WHERE p2.latitude = $1
                    AND p2.longitude = $2
                    AND a2.place_id IS NOT NULL
                    AND a2.id != $3
              ) = 1
            LIMIT 1
            """,
            latitude,
            longitude,
            exclude_id
        )

    async def find_existing_address(
        self,
        building: str,
        place_id: int
    ) -> Optional[dict]:
        """
        Find existing address with same building and place

        Used to detect duplicates before merging.

        Args:
            building: Building name/number
            place_id: Place ID

        Returns:
            Address record if found, None otherwise
        """
        return await self.conn.fetchrow(
            """
            SELECT id, display_address
            FROM addresses
            WHERE building = $1 AND place_id = $2
            """,
            building,
            place_id
        )

    async def merge_duplicate_address(
        self,
        duplicate_id: int,
        target_id: int
    ) -> int:
        """
        Merge duplicate address into existing one

        Steps (atomic — single transaction):
            1. Lock the duplicate address row (SELECT ... FOR UPDATE)
            2. Reassign all properties from duplicate to target
            3. Delete duplicate address

        Without the transaction a crash between the two statements left
        the duplicate row behind with zero properties (re-found and
        re-merged forever by find_canonical_address_by_coordinates), and
        a concurrent geocode could point a property at the duplicate
        between the UPDATE and the DELETE.

        The row lock closes the remaining race: a concurrent
        update_address_with_place targeting the duplicate row blocks on
        the lock until the merge commits, then matches zero rows because
        the row is deleted — instead of re-pointing the duplicate at a
        place mid-merge. If the row is already gone (a concurrent merge
        won), the merge is a no-op returning 0.

        Args:
            duplicate_id: Address ID to remove
            target_id: Address ID to keep

        Returns:
            Number of properties reassigned (0 if the duplicate row no
            longer exists)
        """
        async with self.conn.transaction():
            locked = await self.conn.fetchrow(
                "SELECT id FROM addresses WHERE id = $1 FOR UPDATE",
                duplicate_id
            )
            if locked is None:
                logger.warning(
                    "Duplicate address vanished before merge "
                    "(concurrent merge likely won)",
                    extra={
                        "duplicate_address_id": duplicate_id,
                        "target_address_id": target_id,
                    },
                )
                return 0

            result = await self.conn.execute(
                """
                UPDATE listing_snapshots
                SET address_id = $1
                WHERE address_id = $2
                """,
                target_id,
                duplicate_id
            )

            rows_moved = int(result.split()[-1])

            await self.conn.execute(
                "DELETE FROM addresses WHERE id = $1",
                duplicate_id
            )

        return rows_moved
