import logging
import re

import asyncpg
from typing import Dict, Optional
import uuid
from db.config import DB_CONFIG


logger = logging.getLogger(__name__)

# Whitelist of tables eligible for _get_or_create_named. Postgres won't
# accept a parameterised table name (DDL identifiers are not bindable),
# so the table goes into the SQL via f-string - the whitelist prevents
# SQL injection. Every entry MUST have a UNIQUE constraint on `name`.
_NAMED_LOOKUP_TABLES = frozenset({
    "offer_types",
    "property_types",
    "statuses",
    "tenure_types",
})


class DatabaseConnector:
    def __init__(self):
        self.pool: Optional[asyncpg.Pool] = None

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

        Generic backend for the four get_or_create_<X> public methods.
        Each entry in _NAMED_LOOKUP_TABLES (offer_types / property_types /
        statuses / tenure_types) has the same shape: `(id SERIAL,
        name VARCHAR UNIQUE)`, and the same get-or-create semantics.

        Race-safe: uses `INSERT ... ON CONFLICT (name) DO UPDATE SET
        name = EXCLUDED.name RETURNING id`. The previous shape (SELECT
        then INSERT) had a TOCTOU window where two concurrent callers
        could both fall through the SELECT and one would crash with
        UniqueViolationError. The ON CONFLICT idiom is one round-trip
        and never races - the `DO UPDATE` is a no-op that exists only
        to make RETURNING fire on the conflict path.

        Returns None when `name` is None or empty (mirrors prior
        behaviour - callers rely on this to skip the FK).
        """
        if not name:
            return None
        if table not in _NAMED_LOOKUP_TABLES:
            # Defence-in-depth: the table goes into SQL via f-string so
            # only whitelisted values are accepted. Reaching this branch
            # is always a programming error, never user input.
            raise ValueError(f"Unknown lookup table: {table!r}")

        async with self.pool.acquire() as conn:
            row_id, inserted = await conn.fetchrow(
                # The CASE in the SELECT tells the caller whether the row
                # was newly inserted (the OR conflict-update path doesn't
                # distinguish), so we can log once per genuinely new entry.
                f"""WITH ins AS (
                        INSERT INTO {table} (name) VALUES ($1)
                        ON CONFLICT (name) DO UPDATE
                            SET name = EXCLUDED.name
                        RETURNING id, (xmax = 0) AS inserted
                    )
                    SELECT id, inserted FROM ins""",
                name,
            )

        if inserted:
            # `name` is a reserved key on logging.LogRecord (it stores
            # the logger name), so the column is logged as `lookup_name`
            # in `extra` - any other name collides and the call raises
            # KeyError "Attempt to overwrite 'name' in LogRecord".
            logger.info(
                "Created new named lookup row",
                extra={"table": table, "lookup_name": name, "id": row_id},
            )
        return row_id

    async def get_or_create_offer_type(self, offer_type_name: str) -> Optional[int]:
        """Get offer type ID, creating it if it doesn't exist."""
        return await self._get_or_create_named("offer_types", offer_type_name)

    async def get_or_create_property_type(self, property_type_name: str) -> Optional[int]:
        """Get property type ID, creating it if it doesn't exist."""
        return await self._get_or_create_named("property_types", property_type_name)

    async def get_or_create_status(self, status_name: str) -> Optional[int]:
        """Get status ID, creating it if it doesn't exist."""
        return await self._get_or_create_named("statuses", status_name)

    async def get_or_create_tenure_type(self, tenure_name: str) -> Optional[int]:
        """Get tenure type ID, creating it if it doesn't exist."""
        return await self._get_or_create_named("tenure_types", tenure_name)

    async def get_or_create_place(
        self,
        name: str,
        place_type: str,
        parent_id: Optional[int] = None
    ) -> Optional[int]:
        """
        Get or create a place in the hierarchical structure

        Args:
            name: Name of the place (e.g., "Essex", "Chelmsford", "Springfield")
            place_type: Type of place ('county', 'town', 'locality', 'postcode')
            parent_id: ID of parent place (None for counties, town_id for localities, etc.)

        Returns:
            Place ID or None if name is None
        """
        if not name:
            return None

        async with self.pool.acquire() as conn:
            # For postcodes, use the UNIQUE(name, place_type) constraint
            # For other place types, use UNIQUE(name, place_type, parent_id)
            if place_type == 'postcode':
                # Try to insert with ON CONFLICT DO NOTHING for postcodes
                # Postcodes are globally unique, so we ignore parent_id
                place_id = await conn.fetchval("""
                    INSERT INTO places (name, place_type, parent_id)
                    VALUES ($1, $2, $3)
                    ON CONFLICT (name, place_type) WHERE place_type = 'postcode'
                    DO NOTHING
                    RETURNING id
                """, name, place_type, parent_id)

                if place_id:
                    logger.info(
                        "Created new place",
                        extra={
                            "place_name": name,
                            "place_type": place_type,
                            "parent_id": parent_id,
                            "place_id": place_id,
                        },
                    )
                    return place_id

                # If INSERT returned nothing (conflict), get the existing place
                place_id = await conn.fetchval(
                    "SELECT id FROM places WHERE name = $1 AND place_type = $2",
                    name,
                    place_type
                )
                return place_id

            else:
                # For non-postcode places, use composite unique constraint
                place_id = await conn.fetchval("""
                    INSERT INTO places (name, place_type, parent_id)
                    VALUES ($1, $2, $3)
                    ON CONFLICT (name, place_type, COALESCE(parent_id, -1))
                    DO NOTHING
                    RETURNING id
                """, name, place_type, parent_id)

                if place_id:
                    logger.info(
                        "Created new place",
                        extra={
                            "place_name": name,
                            "place_type": place_type,
                            "parent_id": parent_id,
                            "place_id": place_id,
                        },
                    )
                    return place_id

                # If INSERT returned nothing (conflict), get the existing place
                place_id = await conn.fetchval(
                    "SELECT id FROM places WHERE name = $1 AND place_type = $2 AND parent_id IS NOT DISTINCT FROM $3",
                    name,
                    place_type,
                    parent_id
                )
                return place_id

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

        Args:
            county: County name
            town: Town name
            locality: Locality name
            postcode: Postcode value

        Returns:
            ID of the most specific place (postcode > locality > town > county), or None if all are None
        """
        county_id = None
        town_id = None
        locality_id = None
        postcode_id = None

        # Create county if provided
        if county:
            county_id = await self.get_or_create_place(county, 'county', parent_id=None)

        # Create town if provided (requires a parent: county)
        if town and county_id:
            town_id = await self.get_or_create_place(town, 'town', parent_id=county_id)

        # Create locality if provided (requires a parent: town or county)
        parent_for_locality = town_id or county_id
        if locality and parent_for_locality:
            locality_id = await self.get_or_create_place(locality, 'locality', parent_id=parent_for_locality)

        # Create postcode if provided (requires a parent: locality, town, or county)
        if postcode:
            # Normalize postcode
            postcode = postcode.strip().upper()
            parent_for_postcode = locality_id or town_id or county_id
            if parent_for_postcode:
                postcode_id = await self.get_or_create_place(postcode, 'postcode', parent_id=parent_for_postcode)

        # Return most specific place_id (postcode > locality > town > county)
        return postcode_id or locality_id or town_id or county_id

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

        async with self.pool.acquire() as conn:
            # Find the postcode in places table
            postcode_row = await conn.fetchrow("""
                SELECT id, parent_id
                FROM places
                WHERE name = $1 AND place_type = 'postcode'
            """, postcode)

            if not postcode_row:
                return None

            # Traverse up the hierarchy to find the town
            current_id = postcode_row['parent_id']

            while current_id:
                place = await conn.fetchrow("""
                    SELECT id, place_type, parent_id
                    FROM places
                    WHERE id = $1
                """, current_id)

                if not place:
                    return None

                # Found a town!
                if place['place_type'] == 'town':
                    return place['id']

                # Keep traversing up
                current_id = place['parent_id']

            return None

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
                       JOIN properties p ON p.address_id = a.id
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

    async def get_latest_snapshot(self, property_id: str) -> Optional[Dict]:
        """Get the most recent snapshot for a property.

        Returns lookup IDs (status_id, property_type_id, etc.) AND their
        resolved names (status, property_type, etc.) plus the joined
        address display string. The names are needed by
        `_handle_removed_property` to write an *inherited* removed
        snapshot via insert_property's name->ID resolution; the legacy
        has_changes() caller only consumes the IDs and ignores the new
        columns.
        """
        async with self.pool.acquire() as conn:
            # Pattern B: drive the row pick via v_property_latest so
            # this site shares the single "latest snapshot per
            # property" contract with the other callers; the joins
            # still resolve lookup names because the view selects
            # every column of the underlying row.
            row = await conn.fetchrow("""
                SELECT
                    p.property_id, p.price, p.status_id,
                    p.bedrooms, p.bathrooms,
                    p.property_type_id, p.description,
                    p.latitude, p.longitude,
                    p.offer_type_id, p.reduced_on, p.added_on,
                    p.size, p.council_tax_band, p.tenure_id,
                    p.address_id,
                    a.display_address           AS full_address,
                    s.name                      AS status,
                    pt.name                     AS property_type,
                    ot.name                     AS offer_type,
                    tt.name                     AS tenure
                FROM v_property_latest p
                LEFT JOIN addresses      a  ON a.id  = p.address_id
                LEFT JOIN statuses       s  ON s.id  = p.status_id
                LEFT JOIN property_types pt ON pt.id = p.property_type_id
                LEFT JOIN offer_types    ot ON ot.id = p.offer_type_id
                LEFT JOIN tenure_types   tt ON tt.id = p.tenure_id
                WHERE p.property_id = $1
            """, property_id)
            return dict(row) if row else None

    async def has_changes(self, property_id: str, new_data: Dict) -> bool:
        """
        Check if the new data differs from the latest snapshot.

        Returns True if changed vs latest (should insert new snapshot).
        Returns False if identical to latest (skip insertion).

        Tracks changes in critical fields: price, offer_type_id, status_id, reduced_on

        Note: Compares against the latest snapshot only, not all historical snapshots.
        This means a property that returns to a previous price/status will still
        generate a new snapshot and trigger a notification.
        """
        async with self.pool.acquire() as conn:
            # Pattern B: read from v_property_latest (Alembic 014) so
            # this caller shares the single "latest snapshot per
            # property" contract with get_all_properties_latest,
            # _backfill_coordinates, image_tasks.update_property_images_in_db,
            # and freshness_audit. The view encodes the DISTINCT ON / ORDER BY
            # shape once - we just SELECT.
            latest = await conn.fetchrow("""
                SELECT price, status_id, offer_type_id, reduced_on
                FROM v_property_latest
                WHERE property_id = $1
            """, property_id)

        if not latest:
            # No previous snapshot, this is a new property
            return True

        # offer_type_id stays null-safe: a null price qualifier cannot be told
        # apart from a failed extraction, so only a non-null change counts.
        new_offer_type_id = new_data.get('offer_type_id')
        offer_type_changed = (new_offer_type_id is not None
                              and new_offer_type_id != latest['offer_type_id'])

        # status_id: the parser reports whether badge extraction failed. When it
        # succeeded, a null status is a genuine "no badge" - so a transition both
        # to and from null (SOLD STC appearing or being removed) is a real change.
        new_status_id = new_data.get('status_id')
        if new_data.get('status_extraction_failed'):
            status_changed = False
        else:
            status_changed = new_status_id != latest['status_id']

        if (latest['price'] == new_data.get('price') and
                not offer_type_changed and
                not status_changed and
                latest['reduced_on'] == new_data.get('reduced_on')):
            # Debug: hot-path no-op, off at INFO so Loki isn't flooded
            # with one record per skipped property in every Phase 2 run.
            logger.debug(
                "No changes vs. latest snapshot",
                extra={"property_id": property_id},
            )
            return False

        # Build a single structured changes event so Loki/Grafana can
        # query "which properties moved price more than £20k this
        # week" without parsing four separate log lines per property.
        changes: dict = {}
        if latest['price'] != new_data.get('price'):
            changes["price"] = {"from": latest['price'], "to": new_data.get('price')}
        if offer_type_changed:
            changes["offer_type_id"] = {"from": latest['offer_type_id'], "to": new_offer_type_id}
        if status_changed:
            changes["status_id"] = {"from": latest['status_id'], "to": new_status_id}
        if latest['reduced_on'] != new_data.get('reduced_on'):
            changes["reduced_on"] = {
                "from": str(latest['reduced_on']) if latest['reduced_on'] else None,
                "to": new_data.get('reduced_on'),
            }
        logger.info(
            "Property change detected vs. latest snapshot",
            extra={"property_id": property_id, "changes": changes},
        )

        return True

    async def _backfill_coordinates(self, property_id: str, coordinates: dict):
        """
        Update latitude/longitude on the latest snapshot if currently NULL.

        Called when has_changes() returns False (no snapshot inserted) but the
        freshly scraped data has coordinates that the stored snapshot is missing.
        This heals gaps caused by coordinate extraction outages without creating
        duplicate snapshots.

        Args:
            property_id: Rightmove property ID
            coordinates: Dict with 'latitude' and 'longitude' keys
        """
        async with self.pool.acquire() as conn:
            # Pattern B: scope the candidate via v_property_latest.
            # The view returns exactly one row per property_id (the
            # latest snapshot); the AND latitude IS NULL filter then
            # only fires when that row actually needs the backfill -
            # same semantics as the previous inline DISTINCT ON.
            updated = await conn.fetchval("""
                UPDATE properties
                SET latitude  = $1,
                    longitude = $2
                WHERE id = (
                    SELECT id FROM v_property_latest
                    WHERE property_id = $3
                      AND latitude IS NULL
                )
                RETURNING id
            """, coordinates["latitude"], coordinates["longitude"], property_id)

        if updated:
            logger.info(
                "Backfilled coordinates on latest snapshot",
                extra={
                    "property_id": property_id,
                    "lat": coordinates["latitude"],
                    "lon": coordinates["longitude"],
                },
            )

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
            property_id = data.get("property_id")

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
            if not await self.has_changes(property_id, data):
                # Backfill coordinates on the latest snapshot if they were missing
                # (handles properties scraped before coordinate extraction was fixed)
                coordinates = data.get("coordinates", {})
                if coordinates.get("latitude") is not None:
                    await self._backfill_coordinates(property_id, coordinates)
                # Debug: same chatty no-op as the has_changes debug
                # event - off at INFO so a stable day doesn't flood
                # Loki with one record per skipped property.
                logger.debug(
                    "Skip: no changes vs. latest snapshot",
                    extra={"property_id": property_id},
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
                                    "property_id": property_id,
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
                        "property_id": property_id,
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
                )

            # Backfill coordinates on older snapshots that are missing them
            # (handles rows created before coordinate extraction was working)
            if coordinates.get("latitude") is not None:
                await self._backfill_coordinates(property_id, coordinates)

            # Insert new snapshot
            async with self.pool.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO properties (
                        id, property_id, offer_type_id, property_type_id, status_id,
                        address_id, price,
                        latitude, longitude,
                        bedrooms, bathrooms, description,
                        added_on, reduced_on, size, tenure_id, council_tax_band
                    ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17)
                    """,
                    str(uuid.uuid4()),
                    property_id,
                    offer_type_id,
                    property_type_id,
                    status_id,
                    address_id,
                    data.get("price"),
                    coordinates.get("latitude"),
                    coordinates.get("longitude"),
                    data.get("bedrooms"),
                    data.get("bathrooms"),
                    data.get("description"),
                    data.get("added_on"),
                    data.get("reduced_on"),
                    data.get("size"),
                    tenure_type_id,
                    data.get("council_tax_band")
                )
                return (True, 'inserted')
        except Exception:
            # Caller (scraper_service) sees `(False, 'error')` and
            # routes to its own audit-feed write. logger.exception
            # attaches the traceback so the root cause is preserved
            # for triage.
            logger.exception(
                "Error inserting property",
                extra={"property_id": data.get("property_id")},
            )
            return (False, 'error')

    async def get_property_latest(self, property_id: str) -> Optional[Dict]:
        """Get the latest snapshot for a property by ID.

        Pattern B: reads from v_property_latest (Alembic 014) so this
        caller shares the single "latest snapshot per property"
        contract with has_changes, _backfill_coordinates, image_tasks
        update path, freshness_audit, and get_all_properties_latest.
        """
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM v_property_latest WHERE property_id = $1",
                property_id
            )
            return dict(row) if row else None

    async def get_property_history(self, property_id: str) -> list:
        """Get all snapshots for a property (history)"""
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM properties WHERE property_id = $1 ORDER BY created_at DESC",
                property_id
            )
            return [dict(row) for row in rows]

    async def get_all_properties_latest(self) -> list:
        """Get the latest snapshot for each unique property.

        Reads from the `v_property_latest` view (Alembic 014) so the
        DISTINCT ON shape isn't duplicated across callers.
        """
        async with self.pool.acquire() as conn:
            rows = await conn.fetch("SELECT * FROM v_property_latest")
            return [dict(row) for row in rows]

    async def get_snapshot_count(self, property_id: str) -> int:
        """Get the number of snapshots for a property"""
        async with self.pool.acquire() as conn:
            result = await conn.fetchval(
                "SELECT COUNT(*) FROM properties WHERE property_id = $1",
                property_id
            )
            return result or 0

    async def get_stats(self) -> Dict:
        """Get database statistics"""
        async with self.pool.acquire() as conn:
            # Total snapshots
            total_snapshots = await conn.fetchval("SELECT COUNT(*) FROM properties")

            # Unique properties
            unique_properties = await conn.fetchval(
                "SELECT COUNT(DISTINCT property_id) FROM properties"
            )

            # Average price from latest snapshots only.
            # Reads v_property_latest (Alembic 014) so the per-property
            # DISTINCT ON isn't re-inlined.
            avg_price = await conn.fetchval("""
                SELECT AVG(price) FROM v_property_latest WHERE price IS NOT NULL
            """)

            # Properties with price changes
            price_changes = await conn.fetchval("""
                SELECT COUNT(DISTINCT property_id)
                FROM (
                    SELECT property_id, COUNT(DISTINCT price) as price_count
                    FROM properties
                    WHERE price IS NOT NULL
                    GROUP BY property_id
                    HAVING COUNT(DISTINCT price) > 1
                ) as changed
            """)

            return {
                "total_snapshots": total_snapshots,
                "unique_properties": unique_properties,
                "average_price": f"£{avg_price:,.2f}" if avg_price else "N/A",
                "properties_with_price_changes": price_changes or 0
            }
