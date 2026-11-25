"""
DatabaseConnector: facade over the db/repositories/ layer.

The table-level SQL lives in the repositories (REFACTORING_PLAN.md C1):
  - db/repositories/lookups.py    - named lookup tables
  - db/repositories/addresses.py  - the address get-or-create ladder
  - db/repositories/snapshots.py  - snapshot writes/reads/change detection
  - db/places.py                  - places hierarchy (shared with the
                                    geocoding worker, predates C1)

This class keeps the pool lifecycle and the insert_property
ORCHESTRATION (lookup resolution -> change detection -> place hierarchy
-> address ladder -> snapshot insert), and delegates everything else so
the ~40 existing call sites keep their import and method surface.
"""
import logging

import asyncpg
from typing import Dict, List, Optional
from db.app_settings import AppSettings
from db.config import DB_CONFIG
from db.places import PlaceRepository
from db.repositories import (
    AddressRepository,
    AgentRepository,
    ListingRepository,
    LookupRepository,
    SnapshotRepository,
)
from db.repositories.app_settings import load_app_settings


logger = logging.getLogger(__name__)


class DatabaseConnector:
    def __init__(self):
        self.pool: Optional[asyncpg.Pool] = None
        # The run's cross-cutting settings (FR-10.4): read once in
        # connect(), so the whole scrape uses one set; the defaults until then.
        self.settings: AppSettings = AppSettings()

    # Repository accessors build on demand because self.pool is None
    # until connect() - same pattern the pre-C1 code already used for
    # PlaceRepository(self.pool).

    @property
    def _lookups(self) -> LookupRepository:
        return LookupRepository(self.pool)

    @property
    def _addresses(self) -> AddressRepository:
        return AddressRepository(self.pool)

    @property
    def _snapshots(self) -> SnapshotRepository:
        return SnapshotRepository(self.pool, self.settings.flag_phrases)

    @property
    def _places(self) -> PlaceRepository:
        return PlaceRepository(self.pool)

    @property
    def _agents(self) -> AgentRepository:
        return AgentRepository(self.pool)

    @property
    def _listings(self) -> ListingRepository:
        return ListingRepository(self.pool)

    async def connect(
        self,
        host: Optional[str] = None,
        port: Optional[int] = None,
        database: Optional[str] = None,
        user: Optional[str] = None,
        password: Optional[str] = None
    ):
        """Create a connection pool to PostgreSQL

        If no parameters provided, uses DB_CONFIG from environment variables.
        """
        # Use provided parameters or fall back to DB_CONFIG
        conn_params = {
            'host': host or DB_CONFIG['host'],
            'port': port or DB_CONFIG['port'],
            'database': database or DB_CONFIG['database'],
            'user': user or DB_CONFIG['user'],
            'password': password or DB_CONFIG['password'],
            'min_size': 1,
            'max_size': 10
        }

        self.pool = await asyncpg.create_pool(**conn_params)
        self.settings = await load_app_settings(self.pool)
        logger.info(
            "Connected to PostgreSQL",
            extra={
                "database": conn_params["database"],
                "host": conn_params["host"],
            },
        )

    async def disconnect(self):
        """Close the connection pool"""
        if self.pool:
            await self.pool.close()
            logger.info("Disconnected from PostgreSQL")

    # Schema creation lives in Alembic now (consolidated baseline in
    # alembic/versions/012_consolidated_baseline.py). The previous
    # init_schema() method here was deleted to remove the dual source
    # of truth that caused repeated drift bugs (e.g. dropped tables
    # whose CREATE INDEX statements still lingered in init_schema).
    # Fresh databases are bootstrapped by db/init_test_db.py via
    # `alembic stamp 011` + `alembic upgrade head`; production deploys
    # use the same `alembic upgrade head` after each push.

    async def _get_or_create_named(
        self, table: str, name: Optional[str],
    ) -> Optional[int]:
        """Get the id for a named lookup row, creating it if missing.

        Delegates to LookupRepository. Kept on the facade (including the
        leading underscore) because tests and the four typed shims call
        it directly.
        """
        return await self._lookups.get_or_create(table, name)

    async def get_or_create_offer_type(self, offer_type_name: str) -> Optional[int]:
        """Get offer type ID, creating it if it doesn't exist."""
        return await self._lookups.get_or_create_offer_type(offer_type_name)

    async def get_or_create_property_type(self, property_type_name: str) -> Optional[int]:
        """Get property type ID, creating it if it doesn't exist."""
        return await self._lookups.get_or_create_property_type(property_type_name)

    async def get_or_create_status(self, status_name: str) -> Optional[int]:
        """Get status ID, creating it if it doesn't exist."""
        return await self._lookups.get_or_create_status(status_name)

    async def get_or_create_tenure_type(self, tenure_name: str) -> Optional[int]:
        """Get tenure type ID, creating it if it doesn't exist."""
        return await self._lookups.get_or_create_tenure_type(tenure_name)

    async def get_or_create_place(
        self,
        name: str,
        place_type: str,
        parent_id: Optional[int] = None
    ) -> Optional[int]:
        """
        Get or create a place in the hierarchical structure.

        Delegates to db.places.PlaceRepository - the single writer for
        the places table shared with the geocoding worker. Existing
        postcodes keep their current parent on this path (the geocoding
        worker is the one that re-parents postcodes).
        """
        return await self._places.get_or_create_place(name, place_type, parent_id)

    async def get_or_create_hierarchical_place(
        self,
        county: Optional[str] = None,
        town: Optional[str] = None,
        locality: Optional[str] = None,
        postcode: Optional[str] = None
    ) -> Optional[int]:
        """
        Create hierarchical place structure and return the most specific place_id

        Example hierarchy:
            Essex (county) -> Chelmsford (town) -> Springfield (locality) -> CM3 1NZ (postcode)

        Delegates to db.places.PlaceRepository.build_hierarchy - the
        shared chain builder also used by the geocoding worker.

        Returns:
            ID of the most specific place (postcode > locality > town > county), or None if all are None
        """
        hierarchy = await self._places.build_hierarchy(
            county=county,
            town=town,
            locality=locality,
            postcode=postcode,
        )
        return hierarchy.most_specific_id

    async def get_town_id_from_postcode(self, postcode: str) -> Optional[int]:
        """Get town_id by traversing up the places hierarchy from a postcode."""
        return await self._places.get_town_id_from_postcode(postcode)

    async def get_or_create_address(
        self,
        building: Optional[str] = None,
        place_id: Optional[int] = None,
        display_address: Optional[str] = None,
        coordinates: Optional[Dict] = None,
        listing_id: Optional[str] = None,
    ) -> Optional[int]:
        """Get or create an address (delegates to AddressRepository)."""
        return await self._addresses.get_or_create_address(
            building=building,
            place_id=place_id,
            display_address=display_address,
            coordinates=coordinates,
            listing_id=listing_id,
        )

    async def record_live_listing(self, listing_id: str, agent: Optional[Dict]) -> str:
        """After a live scrape: give the listing its row and dwelling on first
        sight, and point it at its agent (FR-4.1, FR-9.3, FR-9.4).

        `agent` is the extractor's {"branch_id", "branch_name"} dict. Returns
        the outcome from db.repositories.listings (created, agent_set,
        unchanged or no_agent).
        """
        agent_id = None
        branch_id = (agent or {}).get("branch_id")
        if branch_id:
            agent_id = await self._agents.get_or_create(branch_id, (agent or {}).get("branch_name"))
        return await self._listings.record_live_scrape(listing_id, agent_id)

    async def match_new_listing(self, listing_id: str) -> list:
        """Run the matcher for a listing that just got its row (FR-4.2):
        store matches with its candidates and merge on MATCH. Returns the
        stored matches (db.matching.MatchResult)."""
        from db.matching import match_new_listing
        return await match_new_listing(self.pool, listing_id, self.settings)

    async def new_floorplan_urls(self, listing_id: str, urls: List[str]) -> List[str]:
        """FR-7.15: the floorplan URLs of these that the listing has no
        stored floorplan for."""
        from db.repositories.floorplans import new_urls
        async with self.pool.acquire() as conn:
            return await new_urls(conn, listing_id, urls)

    async def stored_gallery_size(self, listing_id: str) -> Optional[int]:
        """The gallery size the listing's last image task saw, or None when
        none has stored anything (FR-7.1)."""
        from db.repositories.photos import last_gallery_size
        async with self.pool.acquire() as conn:
            return await last_gallery_size(conn, listing_id)

    async def get_latest_snapshot(self, listing_id: str) -> Optional[Dict]:
        """Get the most recent snapshot for a property, with lookup names resolved."""
        return await self._snapshots.get_latest_snapshot(listing_id)

    async def has_changes(self, listing_id: str, new_data: Dict) -> bool:
        """Check if the new data differs from the latest snapshot."""
        return await self._snapshots.has_changes(listing_id, new_data)

    async def _backfill_coordinates(self, listing_id: str, coordinates: dict):
        """Update latitude/longitude on the latest snapshot if currently NULL."""
        await self._snapshots.backfill_coordinates(listing_id, coordinates)

    async def insert_property(self, data: Dict, town_name: Optional[str] = None) -> tuple[bool, str]:
        """
        Insert a new property snapshot if data has changed

        Args:
            data: Dictionary containing property data
            town_name: Name of the town for this property (optional, will be derived from postcode if available)

        Returns:
            Tuple of (success: bool, status: str)
            status can be: 'inserted', 'skipped', 'error'
        """
        try:
            listing_id = data.get("listing_id")

            # Get or create offer type (if present)
            price_qualifier = data.get("price_qualifier")
            offer_type_id = await self.get_or_create_offer_type(price_qualifier)

            # Get or create property type
            property_type_name = data.get("property_type")
            property_type_id = await self.get_or_create_property_type(property_type_name)

            # Get or create status
            status_name = data.get("status")
            status_id = await self.get_or_create_status(status_name)

            # Get or create tenure type
            tenure_name = data.get("tenure")
            tenure_type_id = await self.get_or_create_tenure_type(tenure_name)

            # Add IDs to data for comparison
            data["offer_type_id"] = offer_type_id
            data["property_type_id"] = property_type_id
            data["status_id"] = status_id
            data["tenure_id"] = tenure_type_id

            # Check if data has changed from latest snapshot
            if not await self.has_changes(listing_id, data):
                # Backfill coordinates on the latest snapshot if they were missing
                # (handles properties scraped before coordinate extraction was fixed)
                coordinates = data.get("coordinates", {})
                if coordinates.get("latitude") is not None:
                    await self._backfill_coordinates(listing_id, coordinates)
                # FR-3.8: the first auction flag read for a listing goes
                # into its latest snapshot rather than a new one.
                if data.get("is_auction") is not None:
                    await self._snapshots.fill_auction_flag(listing_id, data["is_auction"])
                # Debug: same chatty no-op as the has_changes debug
                # event - off at INFO so a stable day doesn't flood
                # Loki with one record per skipped property.
                logger.debug(
                    "Skip: no changes vs. latest snapshot",
                    extra={"listing_id": listing_id},
                )
                return (True, 'skipped')

            # Parse address components
            address_parts = data.get("address_parts", {})

            # Get coordinates
            coordinates = data.get("coordinates", {})

            # NEW: Create hierarchical address structure
            # Extract geographic data (from reverse geocoding)
            county = address_parts.get("county")
            locality = address_parts.get("locality")
            postcode_value = address_parts.get("postcode")
            address_line1 = address_parts.get("line1")
            full_address = data.get("full_address")

            # IMPORTANT: Derive town from postcode (not search URL!)
            # This ensures the town used for the hierarchical-places build
            # below reflects the property's actual location, not whatever
            # search URL surfaced it.
            derived_town_name = None
            if postcode_value:
                derived_town_id = await self.get_town_id_from_postcode(postcode_value)
                if derived_town_id:
                    async with self.pool.acquire() as conn:
                        town_row = await conn.fetchrow(
                            "SELECT name FROM places WHERE id = $1",
                            derived_town_id
                        )
                        if town_row:
                            derived_town_name = town_row['name']
                            logger.debug(
                                "Town derived from postcode",
                                extra={
                                    "listing_id": listing_id,
                                    "postcode": postcode_value,
                                    "town": derived_town_name,
                                    "town_place_id": derived_town_id,
                                },
                            )

            # Fall back to the search-URL town name when no postcode-based
            # match was found. We only need the NAME for the hierarchy
            # build below; the legacy towns.id lookup was removed when
            # the vestigial `towns` table was dropped (Alembic 009).
            if not derived_town_name and town_name:
                derived_town_name = town_name
                logger.debug(
                    "Town fallback to search URL value",
                    extra={
                        "listing_id": listing_id,
                        "town": town_name,
                    },
                )

            # Use derived town name for hierarchical places (or fall back to town_name)
            town_for_hierarchy = derived_town_name or town_name

            # Create hierarchical places (county -> town -> locality -> postcode)
            # This creates all levels and returns the most specific (postcode if provided)
            await self.get_or_create_hierarchical_place(
                county=county,
                town=town_for_hierarchy,
                locality=locality,
                postcode=postcode_value
            )

            # For address, we want to reference the locality (not postcode)
            # Create hierarchy without postcode to get locality_id
            locality_place_id = await self.get_or_create_hierarchical_place(
                county=county,
                town=town_for_hierarchy,
                locality=locality,
                postcode=None
            )

            # Reuse a pre-resolved address_id when the caller supplied one
            # (the removed-property inheritance path in
            # ScraperService._handle_removed_property uses this so the
            # withdrawn snapshot points at the same address row as the
            # last good snapshot). Skip the get_or_create_address ladder
            # for this case - it can't help when we already know the
            # right row, and its early-out guard would return None if
            # both building and place_id are absent.
            address_id = data.get("address_id")
            if address_id is None:
                address_id = await self.get_or_create_address(
                    building=address_line1,
                    place_id=locality_place_id,
                    display_address=full_address,
                    coordinates=coordinates,
                    listing_id=listing_id,
                )

            # Backfill coordinates on older snapshots that are missing them
            # (handles rows created before coordinate extraction was working)
            if coordinates.get("latitude") is not None:
                await self._backfill_coordinates(listing_id, coordinates)

            # Insert new snapshot
            await self._snapshots.insert_snapshot(
                data,
                offer_type_id=offer_type_id,
                property_type_id=property_type_id,
                status_id=status_id,
                tenure_type_id=tenure_type_id,
                address_id=address_id,
            )
            return (True, 'inserted')
        except Exception:
            # Caller (scraper_service) sees `(False, 'error')` and
            # routes to its own audit-feed write. logger.exception
            # attaches the traceback so the root cause is preserved
            # for triage.
            logger.exception(
                "Error inserting property",
                extra={"listing_id": data.get("listing_id")},
            )
            return (False, 'error')

    async def get_property_latest(self, listing_id: str) -> Optional[Dict]:
        """Get the latest snapshot for a property by ID."""
        return await self._snapshots.get_property_latest(listing_id)

    async def get_property_history(self, listing_id: str) -> list:
        """Get all snapshots for a property (history)"""
        return await self._snapshots.get_property_history(listing_id)

    async def get_all_properties_latest(self) -> list:
        """Get the latest snapshot for each unique property."""
        return await self._snapshots.get_all_properties_latest()

    async def get_snapshot_count(self, listing_id: str) -> int:
        """Get the number of snapshots for a property"""
        return await self._snapshots.get_snapshot_count(listing_id)

    async def get_stats(self) -> Dict:
        """Get database statistics"""
        return await self._snapshots.get_stats()
