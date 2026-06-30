"""
Repository layer for database operations
Encapsulates all SQL queries and database logic
"""
import logging
from typing import List, Optional

import asyncpg
from .models import AddressToGeocode
from .enums import PlaceType


logger = logging.getLogger(__name__)


class PlaceRepository:
    """
    Database operations for places table

    Handles atomic get-or-create operations with proper
    conflict resolution for concurrent workers.
    """

    def __init__(self, conn: asyncpg.Connection):
        """
        Initialize repository with database connection

        Args:
            conn: Active asyncpg database connection
        """
        self.conn = conn

    async def get_or_create_place(
        self,
        name: str,
        place_type: PlaceType,
        parent_id: Optional[int] = None
    ) -> int:
        """
        Atomically get or create a place entry

        Handles concurrent inserts gracefully using ON CONFLICT.
        Special handling for postcodes which have unique constraint on (name, type) only.

        Args:
            name: Place name (e.g., "Surrey", "KT19 9PR")
            place_type: Type from PlaceType enum
            parent_id: Parent place ID (None only for counties)

        Returns:
            Place ID (existing or newly created)

        Raises:
            ValueError: If hierarchy rules are violated
        """
        # Validate hierarchy rules
        self._validate_hierarchy(place_type, parent_id)

        # Special handling for postcodes (unique on name+type only)
        if place_type == PlaceType.POSTCODE:
            place_id = await self._handle_postcode(name, parent_id)
            if place_id:
                return place_id

        # Try to find existing place
        place_id = await self._find_place(name, place_type, parent_id)
        if place_id:
            return place_id

        # Insert with conflict handling
        return await self._insert_place(name, place_type, parent_id)

    def _validate_hierarchy(
        self,
        place_type: PlaceType,
        parent_id: Optional[int]
    ) -> None:
        """
        Validate parent_id according to hierarchy rules

        Rules:
            - COUNTY must have parent_id = None
            - All other types must have parent_id != None

        Raises:
            ValueError: If rules are violated
        """
        if place_type == PlaceType.COUNTY and parent_id is not None:
            raise ValueError("County cannot have parent_id")

        if place_type != PlaceType.COUNTY and parent_id is None:
            raise ValueError(f"{place_type.value} requires parent_id")

    async def _handle_postcode(
        self,
        name: str,
        parent_id: int
    ) -> Optional[int]:
        """
        Handle postcode with unique constraint on (name, type)

        Postcodes are unique by name only (not name+parent), so we need
        special logic to update parent_id if it changes.

        Args:
            name: Postcode (e.g., "KT19 9PR")
            parent_id: New parent place ID

        Returns:
            Existing postcode ID if found, None otherwise
        """
        existing = await self.conn.fetchrow(
            """
            SELECT id, parent_id
            FROM places
            WHERE name = $1 AND place_type = $2
            """,
            name,
            PlaceType.POSTCODE.value
        )

        if not existing:
            return None

        # Update parent if different (migration/data correction)
        if existing['parent_id'] != parent_id:
            await self._update_postcode_parent(existing['id'], parent_id)
            logger.info(
                "Updated postcode parent",
                extra={
                    "postcode": name,
                    "place_id": existing["id"],
                    "old_parent_id": existing["parent_id"],
                    "new_parent_id": parent_id,
                },
            )

        return existing['id']

    async def _find_place(
        self,
        name: str,
        place_type: PlaceType,
        parent_id: Optional[int]
    ) -> Optional[int]:
        """
        Find existing place by name, type, and parent

        Handles NULL parent_id correctly in SQL.

        Args:
            name: Place name
            place_type: Place type
            parent_id: Parent place ID (or None)

        Returns:
            Place ID if found, None otherwise
        """
        return await self.conn.fetchval(
            """
            SELECT id FROM places
            WHERE name = $1
              AND place_type = $2
              AND (parent_id = $3 OR (parent_id IS NULL AND $3 IS NULL))
            """,
            name,
            place_type.value,
            parent_id
        )

    async def _insert_place(
        self,
        name: str,
        place_type: PlaceType,
        parent_id: Optional[int]
    ) -> int:
        """
        Insert new place with conflict handling

        Uses ON CONFLICT DO NOTHING to handle race conditions.
        If conflict occurs, fetches the existing record.

        Args:
            name: Place name
            place_type: Place type
            parent_id: Parent place ID

        Returns:
            Place ID
        """
        try:
            # Try insert
            place_id = await self.conn.fetchval(
                """
                INSERT INTO places (name, place_type, parent_id)
                VALUES ($1, $2, $3)
                ON CONFLICT (name, place_type, parent_id) DO NOTHING
                RETURNING id
                """,
                name,
                place_type.value,
                parent_id
            )

            if place_id:
                logger.info(
                    "Created new place",
                    extra={
                        "place_type": place_type.value,
                        "place_name": name,
                        "place_id": place_id,
                        "parent_id": parent_id,
                    },
                )
                return place_id

        except Exception:
            # ON CONFLICT DO NOTHING shouldn't raise; this handler is
            # defensive against other DB-level errors (e.g. a
            # constraint shape we didn't anticipate). The fallback path
            # below then tries to find the existing row. Warning level
            # so it's visible in Grafana without spamming error
            # dashboards — the caller has a fallback path.
            logger.warning(
                "Insert raised unexpected exception; falling back to fetch",
                extra={
                    "place_type": place_type.value,
                    "place_name": name,
                    "parent_id": parent_id,
                },
                exc_info=True,
            )

        # Conflict occurred - fetch existing
        if place_type == PlaceType.POSTCODE:
            # Postcodes might have been inserted with different parent
            return await self._handle_postcode(name, parent_id)

        # Regular places - fetch by all three columns
        place_id = await self._find_place(name, place_type, parent_id)
        if place_id:
            return place_id

        raise RuntimeError(
            f"Failed to get or create place: {name} ({place_type.value})"
        )

    async def _update_postcode_parent(
        self,
        place_id: int,
        parent_id: int
    ) -> None:
        """
        Update postcode's parent_id (for migrations/corrections)

        Args:
            place_id: Postcode place ID
            parent_id: New parent place ID
        """
        await self.conn.execute(
            "UPDATE places SET parent_id = $1 WHERE id = $2",
            parent_id,
            place_id
        )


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
            - Has coordinates (from properties table)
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
            JOIN properties p ON p.address_id = a.id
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
            JOIN properties p ON p.address_id = a.id
            WHERE p.latitude = $1
              AND p.longitude = $2
              AND a.place_id IS NOT NULL
              AND a.id != $3
              AND (
                  SELECT COUNT(DISTINCT a2.id)
                  FROM addresses a2
                  JOIN properties p2 ON p2.address_id = a2.id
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

        Steps:
            1. Reassign all properties from duplicate to target
            2. Delete duplicate address

        Args:
            duplicate_id: Address ID to remove
            target_id: Address ID to keep

        Returns:
            Number of properties reassigned
        """
        # Reassign all properties
        result = await self.conn.execute(
            """
            UPDATE properties
            SET address_id = $1
            WHERE address_id = $2
            """,
            target_id,
            duplicate_id
        )

        rows_moved = int(result.split()[-1])

        # Delete duplicate
        await self.conn.execute(
            "DELETE FROM addresses WHERE id = $1",
            duplicate_id
        )

        return rows_moved
