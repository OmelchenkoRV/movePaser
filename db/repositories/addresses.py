"""
Address resolution: the get-or-create ladder for the addresses table.

The ladder order matters - see the step comments in get_or_create_address.
The geocoding worker later merges/canonicalises rows; the ladder here
tries to land on the canonical row at insert time so that post-hoc merge
has less to do.
"""
import logging
import re
from typing import Dict, Optional

import asyncpg

logger = logging.getLogger(__name__)


class AddressRepository:
    """Get-or-create access to the addresses table."""

    def __init__(self, pool: asyncpg.Pool):
        self.pool = pool

    async def get_or_create_address(
        self,
        building: Optional[str] = None,
        place_id: Optional[int] = None,
        display_address: Optional[str] = None,
        coordinates: Optional[Dict] = None,
    ) -> Optional[int]:
        """
        Get or create an address

        Args:
            building: Building/street name (address_line1)
            place_id: Reference to place (usually locality or town)
            display_address: Full formatted address
            coordinates: Optional dict with 'latitude'/'longitude' from the
                scraped property. When present, used in step 3b to reuse an
                existing geocoded canonical row at the same coordinates -
                avoiding the INSERT-stub-then-geocoder-merges churn that the
                async geocoder otherwise resolves post-hoc.

        Returns:
            Address ID or None if all fields are None
        """
        # If no meaningful address data, return None
        if not any([building, place_id]):
            return None

        async with self.pool.acquire() as conn:
            # 1. Exact match by display_address
            if display_address:
                address_id = await conn.fetchval(
                    """SELECT id FROM addresses
                       WHERE display_address = $1""",
                    display_address
                )
                if address_id:
                    return address_id

            # 2. Exact match by (building, place_id)
            address_id = await conn.fetchval(
                """SELECT id FROM addresses
                   WHERE building IS NOT DISTINCT FROM $1
                   AND place_id IS NOT DISTINCT FROM $2""",
                building,
                place_id
            )
            if address_id:
                return address_id

            # 3. If incoming place_id is null (truncated address from Rightmove),
            #    prefer an existing row for the same building that has a place_id —
            #    but ONLY when there is exactly one such canonical row AND the new
            #    display_address mentions that row's place name. The unguarded
            #    "exactly one canonical row" rule was the source of the Lincoln
            #    Road regression: a Reading property arriving with a partial
            #    postcode (so place_id=NULL) silently merged into the Stevenage
            #    canonical row, because Stevenage was the only "Lincoln Road" in
            #    the DB at the time. Requiring the canonical place name to appear
            #    as a whole token in the new full_address prevents cross-town
            #    merges while still healing re-scrapes of the same property that
            #    happen to lose the postcode.
            if place_id is None and building:
                candidate = await conn.fetchrow(
                    """SELECT a.id, p.name AS place_name
                       FROM addresses a
                       JOIN places p ON p.id = a.place_id
                       WHERE a.building = $1
                         AND a.place_id IS NOT NULL
                         AND (
                             SELECT COUNT(*) FROM addresses
                             WHERE building = $1 AND place_id IS NOT NULL
                         ) = 1""",
                    building
                )
                if (candidate and candidate['place_name']
                        and display_address
                        and re.search(
                            r'\b' + re.escape(candidate['place_name']) + r'\b',
                            display_address, re.IGNORECASE)):
                    return candidate['id']

            # 3b. Coordinate-based dedup. The geocoder runs the same logic
            #     post-hoc (find_canonical_address_by_coordinates), which
            #     inserts a stub here and then merges it into the canonical
            #     row, moving properties.address_id, deleting the stub.
            #     Catching it at insert time eliminates that churn for the
            #     common case (~24% of geocoded addresses per nightly run).
            #     Strict coord equality only - same as the geocoder's check.
            if (coordinates
                    and coordinates.get('latitude') is not None
                    and coordinates.get('longitude') is not None):
                canonical_id = await conn.fetchval(
                    """SELECT a.id
                       FROM addresses a
                       JOIN listing_snapshots p ON p.address_id = a.id
                       WHERE p.latitude  = $1
                         AND p.longitude = $2
                         AND a.place_id IS NOT NULL
                       LIMIT 1""",
                    coordinates['latitude'],
                    coordinates['longitude'],
                )
                if canonical_id:
                    return canonical_id

            # 4. Create new address
            address_id = await conn.fetchval(
                """INSERT INTO addresses (building, place_id, display_address)
                   VALUES ($1, $2, $3) RETURNING id""",
                building,
                place_id,
                display_address
            )
            logger.info(
                "Created new address",
                extra={
                    "building": building,
                    "place_id": place_id,
                    "address_id": address_id,
                },
            )
            return address_id
