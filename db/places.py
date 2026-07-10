"""
Single writer for the places hierarchy (county -> town -> locality -> postcode)

Before this module existed the places table had two independent writers
with different conflict semantics: db/database.py (scraper save path)
and workers/geocoding/repositories.py (geocoding worker). They drifted -
see docs/REFACTORING_PLAN.md A1/A2. Everything that writes places now
goes through PlaceRepository here.

Schema contract (Alembic 016/017):
  - places_name_type_parent_key UNIQUE NULLS NOT DISTINCT
    (name, place_type, parent_id) - arbiter for non-postcode rows,
    NULL-parent counties conflict like any other row.
  - uq_places_postcode_name UNIQUE (name, place_type)
    WHERE place_type = 'postcode' - postcodes are globally unique
    across parents.
"""
import logging
from enum import Enum
from dataclasses import dataclass
from typing import Optional, Union


logger = logging.getLogger(__name__)


class PlaceType(str, Enum):
    """
    Place hierarchy types in the database

    Hierarchy levels (parent → child):
    COUNTY → TOWN → LOCALITY → POSTCODE
    """
    COUNTY = 'county'
    TOWN = 'town'
    LOCALITY = 'locality'
    POSTCODE = 'postcode'

    @property
    def hierarchy_level(self) -> int:
        """
        Return hierarchy level (0=highest, 3=lowest)

        Returns:
            0 for COUNTY (top level)
            1 for TOWN
            2 for LOCALITY
            3 for POSTCODE (most specific)
        """
        return {
            PlaceType.COUNTY: 0,
            PlaceType.TOWN: 1,
            PlaceType.LOCALITY: 2,
            PlaceType.POSTCODE: 3,
        }[self]

    def requires_parent(self) -> bool:
        """Check if this place type requires a parent_id"""
        return self != PlaceType.COUNTY


@dataclass
class PlaceHierarchy:
    """
    Complete hierarchical place structure

    Represents the full chain: county → town → locality → postcode.
    All levels are optional so the lenient scraper path (which may only
    have partial location data) can use the same builder as the
    geocoding path (which requires a county upstream).
    """
    county_id: Optional[int] = None
    town_id: Optional[int] = None
    locality_id: Optional[int] = None
    postcode_id: Optional[int] = None

    @property
    def most_specific_id(self) -> Optional[int]:
        """
        Get the most specific (deepest) place ID available

        Returns the postcode ID if available, otherwise falls back to
        locality → town → county (in that order of preference), or None
        when no level was resolved.
        """
        return (
            self.postcode_id
            or self.locality_id
            or self.town_id
            or self.county_id
        )

    @property
    def depth(self) -> int:
        """Number of populated hierarchy levels (0-4)."""
        return sum(
            1 for level_id in (
                self.county_id,
                self.town_id,
                self.locality_id,
                self.postcode_id,
            ) if level_id
        )


class PlaceRepository:
    """
    The single writer for the places table.

    Works with either an asyncpg.Connection or an asyncpg.Pool - both
    expose the fetchrow() used here (the pool acquires internally).
    """

    def __init__(self, conn):
        self.conn = conn

    async def get_or_create_place(
        self,
        name: Optional[str],
        place_type: Union[PlaceType, str],
        parent_id: Optional[int] = None,
        *,
        reparent_postcode: bool = False,
    ) -> Optional[int]:
        """
        Atomically get or create a place entry (single round-trip).

        Uses INSERT ... ON CONFLICT ... DO UPDATE ... RETURNING with
        (xmax = 0) insert-detection - the same idiom as
        DatabaseConnector._get_or_create_named. No find-then-insert
        race, no second fetch on conflict.

        Args:
            name: Place name (e.g., "Surrey", "KT19 9PR"). None/empty
                returns None (callers rely on this to skip the FK).
            place_type: PlaceType enum or its string value.
            parent_id: Parent place ID (None only for counties).
            reparent_postcode: When True and an existing postcode is hit,
                its parent_id is updated to the supplied one (the
                geocoding worker uses this to upgrade postcodes to more
                specific parents as localities appear). When False an
                existing postcode keeps its current parent (scraper
                path). Non-postcode rows never re-parent.

        Returns:
            Place ID (existing or newly created), or None if name empty.

        Raises:
            ValueError: If hierarchy rules are violated (county with a
                parent, or non-county without one).
        """
        if not name:
            return None

        place_type = PlaceType(place_type)
        self._validate_hierarchy(place_type, parent_id)

        if place_type == PlaceType.POSTCODE:
            # Arbitrated by the partial unique index (Alembic 016):
            # postcodes are globally unique on (name, place_type).
            if reparent_postcode:
                on_conflict_set = "parent_id = EXCLUDED.parent_id"
            else:
                # No-op update so RETURNING fires on the conflict path;
                # the existing row keeps its parent_id.
                on_conflict_set = "name = EXCLUDED.name"
            sql = f"""
                INSERT INTO places (name, place_type, parent_id)
                VALUES ($1, $2, $3)
                ON CONFLICT (name, place_type) WHERE place_type = 'postcode'
                DO UPDATE SET {on_conflict_set}
                RETURNING id, (xmax = 0) AS inserted
            """
        else:
            # Arbitrated by the UNIQUE NULLS NOT DISTINCT constraint
            # (Alembic 017): NULL-parent counties conflict like any
            # other row, so no COALESCE trick is needed.
            sql = """
                INSERT INTO places (name, place_type, parent_id)
                VALUES ($1, $2, $3)
                ON CONFLICT (name, place_type, parent_id)
                DO UPDATE SET name = EXCLUDED.name
                RETURNING id, (xmax = 0) AS inserted
            """

        place_id, inserted = await self.conn.fetchrow(
            sql, name, place_type.value, parent_id
        )

        if inserted:
            logger.info(
                "Created new place",
                extra={
                    "place_name": name,
                    "place_type": place_type.value,
                    "parent_id": parent_id,
                    "place_id": place_id,
                },
            )
        return place_id

    async def build_hierarchy(
        self,
        county: Optional[str] = None,
        town: Optional[str] = None,
        locality: Optional[str] = None,
        postcode: Optional[str] = None,
        *,
        reparent_postcode: bool = False,
    ) -> PlaceHierarchy:
        """
        Get-or-create the full place chain and return all resolved IDs.

        Lenient: each level is created only when its name is present AND
        a valid parent exists (towns need a county, localities need a
        town or county, postcodes need any parent). Callers that require
        a county (the geocoding service) enforce that before calling.

        Args:
            county: County name
            town: Town/district name
            locality: Locality/ward name
            postcode: Postcode (normalized to stripped uppercase)
            reparent_postcode: Passed through to get_or_create_place
                for the postcode level.

        Returns:
            PlaceHierarchy with the IDs of every level that was resolved.
        """
        county_id = await self.get_or_create_place(
            county, PlaceType.COUNTY, parent_id=None
        ) if county else None

        town_id = await self.get_or_create_place(
            town, PlaceType.TOWN, parent_id=county_id
        ) if town and county_id else None

        parent_for_locality = town_id or county_id
        locality_id = await self.get_or_create_place(
            locality, PlaceType.LOCALITY, parent_id=parent_for_locality
        ) if locality and parent_for_locality else None

        postcode_id = None
        if postcode:
            postcode = postcode.strip().upper()
            parent_for_postcode = locality_id or town_id or county_id
            if parent_for_postcode:
                postcode_id = await self.get_or_create_place(
                    postcode,
                    PlaceType.POSTCODE,
                    parent_id=parent_for_postcode,
                    reparent_postcode=reparent_postcode,
                )

        return PlaceHierarchy(
            county_id=county_id,
            town_id=town_id,
            locality_id=locality_id,
            postcode_id=postcode_id,
        )

    async def get_town_id_from_postcode(self, postcode: str) -> Optional[int]:
        """
        Get town_id by traversing up the places hierarchy from a postcode

        Args:
            postcode: Postcode string (e.g., "GU1 1AA")

        Returns:
            Town ID or None if not found
        """
        if not postcode:
            return None

        postcode = postcode.strip().upper()

        # Find the postcode in places table
        postcode_row = await self.conn.fetchrow("""
            SELECT id, parent_id
            FROM places
            WHERE name = $1 AND place_type = 'postcode'
        """, postcode)

        if not postcode_row:
            return None

        # Traverse up the hierarchy to find the town
        current_id = postcode_row['parent_id']

        while current_id:
            place = await self.conn.fetchrow("""
                SELECT id, place_type, parent_id
                FROM places
                WHERE id = $1
            """, current_id)

            if not place:
                return None

            if place['place_type'] == 'town':
                return place['id']

            # Keep traversing up
            current_id = place['parent_id']

        return None

    def _validate_hierarchy(
        self,
        place_type: PlaceType,
        parent_id: Optional[int],
    ) -> None:
        """
        Validate parent_id according to hierarchy rules

        Rules:
            - COUNTY must have parent_id = None
            - All other types must have parent_id != None
              (also enforced by the trg_places_check_parent DB trigger)

        Raises:
            ValueError: If rules are violated
        """
        if place_type == PlaceType.COUNTY and parent_id is not None:
            raise ValueError("County cannot have parent_id")

        if place_type != PlaceType.COUNTY and parent_id is None:
            raise ValueError(f"{place_type.value} requires parent_id")
