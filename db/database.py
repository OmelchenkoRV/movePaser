import re

import asyncpg
from typing import Dict, Optional
import uuid
from db.config import DB_CONFIG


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
        print(f"[OK] Connected to PostgreSQL database: {conn_params['database']}")

    async def disconnect(self):
        """Close the connection pool"""
        if self.pool:
            await self.pool.close()
            print("[OK] Disconnected from database")

    async def init_schema(self):
        """Create the properties, towns, offer_types, and hierarchical places tables if they don't exist"""
        async with self.pool.acquire() as conn:
            # Create towns table first (referenced by properties - kept for backward compatibility)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS towns (
                    id SERIAL PRIMARY KEY,
                    name VARCHAR(100) UNIQUE NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)

            # Create offer_types table
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS offer_types (
                    id SERIAL PRIMARY KEY,
                    name VARCHAR(100) UNIQUE NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)

            # Create property_types table
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS property_types (
                    id SERIAL PRIMARY KEY,
                    name VARCHAR(100) UNIQUE NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)

            # Create statuses table
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS statuses (
                    id SERIAL PRIMARY KEY,
                    name VARCHAR(200) UNIQUE NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)

            # Create tenure_types table
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS tenure_types (
                    id SERIAL PRIMARY KEY,
                    name VARCHAR(50) UNIQUE NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)

            # Create counties table
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS counties (
                    id SERIAL PRIMARY KEY,
                    name VARCHAR(100) UNIQUE NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)

            # Create postcodes table
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS postcodes (
                    id SERIAL PRIMARY KEY,
                    postcode VARCHAR(20) UNIQUE NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)

            # Create hierarchical places table
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS places (
                    id SERIAL PRIMARY KEY,
                    name TEXT NOT NULL,
                    place_type TEXT NOT NULL CHECK (
                        place_type IN ('county', 'town', 'locality', 'postcode')
                    ),
                    parent_id INTEGER REFERENCES places(id) ON DELETE CASCADE,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(name, place_type, parent_id)
                )
            """)

            # Create addresses table
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS addresses (
                    id SERIAL PRIMARY KEY,
                    building TEXT,
                    place_id INTEGER REFERENCES places(id),
                    display_address TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(building, place_id)
                )
            """)

            await conn.execute("""
                CREATE TABLE IF NOT EXISTS properties (
                    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                    property_id VARCHAR(50) NOT NULL,
                    offer_type_id INTEGER REFERENCES offer_types(id),
                    property_type_id INTEGER REFERENCES property_types(id),
                    status_id INTEGER REFERENCES statuses(id),
                    address_id INTEGER REFERENCES addresses(id),
                    url TEXT NOT NULL,
                    price BIGINT,
                    address_line1 TEXT,
                    locality VARCHAR(100),
                    full_address TEXT,
                    latitude DECIMAL(10, 7),
                    longitude DECIMAL(10, 7),
                    bedrooms VARCHAR(20),
                    bathrooms VARCHAR(20),
                    description TEXT,
                    added_on VARCHAR(20),
                    reduced_on VARCHAR(20),
                    size INTEGER,
                    tenure_id INTEGER REFERENCES tenure_types(id),
                    council_tax_band VARCHAR(10),
                    minio_images JSONB,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)

            # Create property_state table for tracking scraping state
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS property_state (
                    property_id TEXT PRIMARY KEY,
                    scrape_status TEXT NOT NULL DEFAULT 'idle'
                        CHECK (scrape_status IN ('idle', 'pending', 'completed', 'failed')),
                    url TEXT,
                    last_checked_at TIMESTAMPTZ,
                    retry_count INTEGER NOT NULL DEFAULT 0 CHECK (retry_count >= 0),
                    last_error TEXT,
                    scrape_hash TEXT,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
            """)

            # Create property_scrapes table for tracking scrape history
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS property_scrapes (
                    id BIGSERIAL PRIMARY KEY,
                    property_id TEXT NOT NULL,
                    scrape_hash TEXT,
                    scraped_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    scrape_status TEXT DEFAULT 'success'
                        CHECK (scrape_status IN ('success', 'partial', 'failed')),
                    error_message TEXT
                )
            """)

            # Create processed_events table for event deduplication
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS processed_events (
                    event_id UUID PRIMARY KEY,
                    event_type TEXT NOT NULL,
                    worker_name TEXT NOT NULL,
                    processed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    event_payload JSONB,
                    processing_status TEXT DEFAULT 'success'
                        CHECK (processing_status IN ('success', 'failed', 'partial')),
                    duration_ms INTEGER CHECK (duration_ms >= 0),
                    error_message TEXT
                )
            """)

            # Create users table for authentication
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    id BIGSERIAL PRIMARY KEY,
                    email TEXT NOT NULL UNIQUE,
                    password_hash TEXT,
                    name TEXT,
                    is_active BOOLEAN NOT NULL DEFAULT true,
                    is_verified BOOLEAN NOT NULL DEFAULT false,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    last_login_at TIMESTAMPTZ,
                    role TEXT DEFAULT 'user'
                        CHECK (role IN ('user', 'admin', 'moderator')),
                    preferences JSONB DEFAULT '{}'::jsonb,
                    deactivated_at TIMESTAMPTZ
                )
            """)

            # Create sent_notifications table for notification tracking
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS sent_notifications (
                    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    property_id TEXT NOT NULL,
                    template TEXT NOT NULL,
                    trigger_event_id UUID,
                    sent_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    delivery_status TEXT DEFAULT 'sent'
                        CHECK (delivery_status IN ('sent', 'delivered', 'failed', 'bounced')),
                    delivery_metadata JSONB,
                    content JSONB,
                    PRIMARY KEY (user_id, property_id, template)
                )
            """)

            # Create indices for faster queries
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_properties_property_id
                ON properties(property_id)
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_properties_created_at
                ON properties(created_at)
            """)

            # Create spatial index for coordinates (useful for proximity searches)
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_properties_coordinates
                ON properties(latitude, longitude)
            """)

            # Create index for address_id
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_properties_address_id
                ON properties(address_id)
            """)

            # Create indices for property_type_id and status_id
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_properties_property_type_id
                ON properties(property_type_id)
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_properties_status_id
                ON properties(status_id)
            """)

            # Create indices for places table
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_places_parent_id
                ON places(parent_id)
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_places_type
                ON places(place_type)
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_places_name
                ON places(name)
            """)

            # Create indices for addresses table
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_addresses_place_id
                ON addresses(place_id)
            """)

            # Create index for postcodes
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_postcodes_postcode
                ON postcodes(postcode)
            """)

            # Create indices for property_state table (V2 - crash-safe scraping)
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_property_state_recheck
                ON property_state(last_checked_at NULLS FIRST, retry_count)
                WHERE scrape_status IN ('idle', 'failed') AND retry_count < 5
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_property_state_scrape_status
                ON property_state(scrape_status)
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_property_state_crash_recovery
                ON property_state(last_checked_at)
                WHERE scrape_status = 'pending'
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_property_state_failed
                ON property_state(retry_count, last_checked_at)
                WHERE scrape_status = 'failed'
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_property_state_url
                ON property_state(url)
                WHERE url IS NOT NULL
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_property_state_hash
                ON property_state(scrape_hash)
                WHERE scrape_hash IS NOT NULL
            """)

            # Create trigger function for property_state.updated_at
            await conn.execute("""
                CREATE OR REPLACE FUNCTION update_property_state_updated_at()
                RETURNS TRIGGER AS $$
                BEGIN
                    NEW.updated_at = now();
                    RETURN NEW;
                END;
                $$ LANGUAGE plpgsql
            """)

            # Create trigger for property_state
            await conn.execute("""
                DROP TRIGGER IF EXISTS trigger_property_state_updated_at ON property_state
            """)

            await conn.execute("""
                CREATE TRIGGER trigger_property_state_updated_at
                BEFORE UPDATE ON property_state
                FOR EACH ROW
                EXECUTE FUNCTION update_property_state_updated_at()
            """)

            # Create indices for property_scrapes table
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_property_scrapes_property_id
                ON property_scrapes(property_id)
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_property_scrapes_property_time
                ON property_scrapes(property_id, scraped_at DESC)
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_property_scrapes_hash
                ON property_scrapes(scrape_hash)
                WHERE scrape_hash IS NOT NULL
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_property_scrapes_scraped_at
                ON property_scrapes(scraped_at DESC)
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_property_scrapes_failed
                ON property_scrapes(scraped_at DESC)
                WHERE scrape_status = 'failed'
            """)

            # Create indices for processed_events table
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_processed_events_type
                ON processed_events(event_type)
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_processed_events_worker
                ON processed_events(worker_name)
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_processed_events_processed_at
                ON processed_events(processed_at DESC)
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_processed_events_type_time
                ON processed_events(event_type, processed_at DESC)
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_processed_events_failed
                ON processed_events(processed_at DESC)
                WHERE processing_status = 'failed'
            """)

            # Create indices for users table
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_users_email_lower
                ON users(LOWER(email))
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_users_is_active
                ON users(is_active)
                WHERE is_active = true
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_users_role
                ON users(role)
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_users_created_at
                ON users(created_at DESC)
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_users_active_role
                ON users(role, created_at DESC)
                WHERE is_active = true
            """)

            # Create trigger function for users.updated_at
            await conn.execute("""
                CREATE OR REPLACE FUNCTION update_users_updated_at()
                RETURNS TRIGGER AS $$
                BEGIN
                    NEW.updated_at = now();
                    RETURN NEW;
                END;
                $$ LANGUAGE plpgsql
            """)

            # Create trigger for users
            await conn.execute("""
                DROP TRIGGER IF EXISTS trigger_users_updated_at ON users
            """)

            await conn.execute("""
                CREATE TRIGGER trigger_users_updated_at
                BEFORE UPDATE ON users
                FOR EACH ROW
                EXECUTE FUNCTION update_users_updated_at()
            """)

            # Create indices for sent_notifications table
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_sent_notifications_user_id
                ON sent_notifications(user_id)
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_sent_notifications_property_id
                ON sent_notifications(property_id)
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_sent_notifications_sent_at
                ON sent_notifications(sent_at DESC)
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_sent_notifications_template
                ON sent_notifications(template)
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_sent_notifications_user_time
                ON sent_notifications(user_id, sent_at DESC)
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_sent_notifications_trigger_event
                ON sent_notifications(trigger_event_id)
                WHERE trigger_event_id IS NOT NULL
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_sent_notifications_failed
                ON sent_notifications(sent_at DESC)
                WHERE delivery_status = 'failed'
            """)

            # Create indices for property_types table
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_property_types_name
                ON property_types(name)
            """)

            # Create indices for statuses table
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_statuses_name
                ON statuses(name)
            """)

            # Create indices for counties table
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_counties_name
                ON counties(name)
            """)

            print(
                "[OK] Database schema initialized (snapshot mode with hierarchical places "
                "including postcodes, normalized towns, offer types, property types, statuses, "
                "counties, coordinates, property_state tracking, property_scrapes history, "
                "processed_events deduplication, users authentication, and sent_notifications tracking)"
            )

    async def get_or_create_town(self, town_name: str) -> int:
        """Get town ID, creating it if it doesn't exist"""
        async with self.pool.acquire() as conn:
            # Try to get existing town
            town_id = await conn.fetchval(
                "SELECT id FROM towns WHERE name = $1",
                town_name
            )

            if town_id:
                return town_id

            # Create new town
            town_id = await conn.fetchval(
                "INSERT INTO towns (name) VALUES ($1) RETURNING id",
                town_name
            )
            print(f"[NEW TOWN] Created: {town_name} (ID: {town_id})")
            return town_id

    async def get_or_create_offer_type(self, offer_type_name: str) -> Optional[int]:
        """Get offer type ID, creating it if it doesn't exist. Returns None if offer_type_name is None"""
        if not offer_type_name:
            return None

        async with self.pool.acquire() as conn:
            # Try to get existing offer type
            offer_type_id = await conn.fetchval(
                "SELECT id FROM offer_types WHERE name = $1",
                offer_type_name
            )

            if offer_type_id:
                return offer_type_id

            # Create new offer type
            offer_type_id = await conn.fetchval(
                "INSERT INTO offer_types (name) VALUES ($1) RETURNING id",
                offer_type_name
            )
            print(f"[NEW OFFER TYPE] Created: {offer_type_name} (ID: {offer_type_id})")
            return offer_type_id

    async def get_or_create_property_type(self, property_type_name: str) -> Optional[int]:
        """Get property type ID, creating it if it doesn't exist. Returns None if property_type_name is None"""
        if not property_type_name:
            return None

        async with self.pool.acquire() as conn:
            # Try to get existing property type
            property_type_id = await conn.fetchval(
                "SELECT id FROM property_types WHERE name = $1",
                property_type_name
            )

            if property_type_id:
                return property_type_id

            # Create new property type
            property_type_id = await conn.fetchval(
                "INSERT INTO property_types (name) VALUES ($1) RETURNING id",
                property_type_name
            )
            print(f"[NEW PROPERTY TYPE] Created: {property_type_name} (ID: {property_type_id})")
            return property_type_id

    async def get_or_create_status(self, status_name: str) -> Optional[int]:
        """Get status ID, creating it if it doesn't exist. Returns None if status_name is None"""
        if not status_name:
            return None

        async with self.pool.acquire() as conn:
            # Try to get existing status
            status_id = await conn.fetchval(
                "SELECT id FROM statuses WHERE name = $1",
                status_name
            )

            if status_id:
                return status_id

            # Create new status
            status_id = await conn.fetchval(
                "INSERT INTO statuses (name) VALUES ($1) RETURNING id",
                status_name
            )
            print(f"[NEW STATUS] Created: {status_name} (ID: {status_id})")
            return status_id

    async def get_or_create_tenure_type(self, tenure_name: str) -> Optional[int]:
        """Get tenure type ID, creating it if it doesn't exist. Returns None if tenure_name is None"""
        if not tenure_name:
            return None

        async with self.pool.acquire() as conn:
            # Try to get existing tenure type
            tenure_type_id = await conn.fetchval(
                "SELECT id FROM tenure_types WHERE name = $1",
                tenure_name
            )

            if tenure_type_id:
                return tenure_type_id

            # Create new tenure type
            tenure_type_id = await conn.fetchval(
                "INSERT INTO tenure_types (name) VALUES ($1) RETURNING id",
                tenure_name
            )
            print(f"[NEW TENURE TYPE] Created: {tenure_name} (ID: {tenure_type_id})")
            return tenure_type_id

    async def get_or_create_county(self, county_name: str) -> Optional[int]:
        """Get county ID, creating it if it doesn't exist. Returns None if county_name is None"""
        if not county_name:
            return None

        async with self.pool.acquire() as conn:
            # Try to get existing county
            county_id = await conn.fetchval(
                "SELECT id FROM counties WHERE name = $1",
                county_name
            )

            if county_id:
                return county_id

            # Create new county
            county_id = await conn.fetchval(
                "INSERT INTO counties (name) VALUES ($1) RETURNING id",
                county_name
            )
            print(f"[NEW COUNTY] Created: {county_name} (ID: {county_id})")
            return county_id

    async def get_or_create_postcode(self, postcode: str) -> Optional[int]:
        """Get postcode ID, creating it if it doesn't exist. Returns None if postcode is None"""
        if not postcode:
            return None

        # Normalize postcode (uppercase, strip whitespace)
        postcode = postcode.strip().upper()

        async with self.pool.acquire() as conn:
            # Try to get existing postcode
            postcode_id = await conn.fetchval(
                "SELECT id FROM postcodes WHERE postcode = $1",
                postcode
            )

            if postcode_id:
                return postcode_id

            # Create new postcode
            postcode_id = await conn.fetchval(
                "INSERT INTO postcodes (postcode) VALUES ($1) RETURNING id",
                postcode
            )
            print(f"[NEW POSTCODE] Created: {postcode} (ID: {postcode_id})")
            return postcode_id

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
                    print(f"[NEW PLACE] Created: {name} ({place_type}, parent_id={parent_id}) (ID: {place_id})")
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
                    print(f"[NEW PLACE] Created: {name} ({place_type}, parent_id={parent_id}) (ID: {place_id})")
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
            print(f"[NEW ADDRESS] Created: {building or 'N/A'} (place_id={place_id}) (ID: {address_id})")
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
                FROM properties p
                LEFT JOIN addresses      a  ON a.id  = p.address_id
                LEFT JOIN statuses       s  ON s.id  = p.status_id
                LEFT JOIN property_types pt ON pt.id = p.property_type_id
                LEFT JOIN offer_types    ot ON ot.id = p.offer_type_id
                LEFT JOIN tenure_types   tt ON tt.id = p.tenure_id
                WHERE p.property_id = $1
                ORDER BY p.created_at DESC
                LIMIT 1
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
            latest = await conn.fetchrow("""
                SELECT price, status_id, offer_type_id, reduced_on
                FROM properties
                WHERE property_id = $1
                ORDER BY created_at DESC
                LIMIT 1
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
            print(f"[SKIP] {property_id} - identical to latest snapshot")
            return False

        # Log what changed
        if latest['price'] != new_data.get('price'):
            print(f"[CHANGE] {property_id} - price: £{latest['price']} -> £{new_data.get('price')}")

        if offer_type_changed:
            print(f"[CHANGE] {property_id} - offer_type_id: {latest['offer_type_id']} -> {new_offer_type_id}")

        if status_changed:
            print(f"[CHANGE] {property_id} - status_id: {latest['status_id']} -> {new_status_id}")

        if latest['reduced_on'] != new_data.get('reduced_on'):
            print(f"[CHANGE] {property_id} - reduced_on: {latest['reduced_on']} -> {new_data.get('reduced_on')}")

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
            updated = await conn.fetchval("""
                UPDATE properties
                SET latitude  = $1,
                    longitude = $2
                WHERE id = (
                    SELECT id FROM properties
                    WHERE property_id = $3
                      AND latitude IS NULL
                    ORDER BY created_at DESC
                    LIMIT 1
                )
                RETURNING id
            """, coordinates["latitude"], coordinates["longitude"], property_id)

        if updated:
            print(f"[COORDS] Backfilled coordinates for {property_id}")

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

            # town_id will be determined from postcode later (or from town_name as fallback)
            town_id = None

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
                print(f"[SKIP] No changes for {property_id}")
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
            # This ensures town_id is based on property's actual location
            derived_town_name = None
            if postcode_value:
                # Try to get town from existing postcode in hierarchy
                derived_town_id = await self.get_town_id_from_postcode(postcode_value)
                if derived_town_id:
                    # Get the town name for hierarchy creation
                    async with self.pool.acquire() as conn:
                        town_row = await conn.fetchrow(
                            "SELECT name FROM places WHERE id = $1",
                            derived_town_id
                        )
                        if town_row:
                            derived_town_name = town_row['name']
                            town_id = derived_town_id
                            print(f"[TOWN] Derived from postcode {postcode_value}: {derived_town_name} (ID: {town_id})")

            # Fall back to town_name if no postcode-based town found
            if not town_id and town_name:
                town_id = await self.get_or_create_town(town_name)
                derived_town_name = town_name
                print(f"[TOWN] Using search URL town: {town_name} (ID: {town_id})")

            # Use derived town name for hierarchical places (or fall back to town_name)
            town_for_hierarchy = derived_town_name or town_name

            # Get or create county
            await self.get_or_create_county(county)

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
        except Exception as e:
            print(f"[ERROR] Error inserting property {data.get('property_id')}: {e}")
            return (False, 'error')

    async def get_property_latest(self, property_id: str) -> Optional[Dict]:
        """Get the latest snapshot for a property by ID"""
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM properties WHERE property_id = $1 ORDER BY created_at DESC LIMIT 1",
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
        """Get the latest snapshot for each unique property"""
        async with self.pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT DISTINCT ON (property_id) *
                FROM properties
                ORDER BY property_id, created_at DESC
            """)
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

            # Average price from latest snapshots only
            avg_price = await conn.fetchval("""
                WITH latest AS (
                    SELECT DISTINCT ON (property_id) price
                    FROM properties
                    ORDER BY property_id, created_at DESC
                )
                SELECT AVG(price)
                FROM latest
                WHERE price IS NOT NULL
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
