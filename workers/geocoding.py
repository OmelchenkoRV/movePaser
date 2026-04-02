"""
Reverse geocoding worker tasks using Postcodes.io API - UPDATED for normalized schema
Logic: coordinates -> postcode, county, locality
Coordinates source: properties table (Rightmove agent-set, precise)
Updates: addresses table with geographic data (postcode_id, place_id)

Converted from Celery tasks to regular functions for PostgreSQL task queue.
"""
import asyncio
import aiohttp
import re
import asyncpg
from db.config import DB_CONFIG
from typing import overload, Literal


# Mapping of unitary authorities to their ceremonial counties
UNITARY_TO_CEREMONIAL_COUNTY = {
    # Berkshire unitary authorities
    "Reading": "Berkshire",
    "Slough": "Berkshire",
    "West Berkshire": "Berkshire",
    "Wokingham": "Berkshire",
    "Bracknell Forest": "Berkshire",
    "Windsor and Maidenhead": "Berkshire",

    # Other common unitary authorities
    "Brighton and Hove": "East Sussex",
    "Bristol, City of": "Bristol",
    "Bath and North East Somerset": "Somerset",
    "North Somerset": "Somerset",
    "South Gloucestershire": "Gloucestershire",
    "Bournemouth, Christchurch and Poole": "Dorset",
    "Southampton": "Hampshire",
    "Portsmouth": "Hampshire",
    "Isle of Wight": "Isle of Wight",
    "Medway": "Kent",
    "Thurrock": "Essex",
    "Southend-on-Sea": "Essex",
    "Milton Keynes": "Buckinghamshire",
    "Bedford": "Bedfordshire",
    "Central Bedfordshire": "Bedfordshire",
    "Luton": "Bedfordshire",
    "Peterborough": "Cambridgeshire",
    "Plymouth": "Devon",
    "Torbay": "Devon",
    "Swindon": "Wiltshire",
    "Leicester": "Leicestershire",
    "Nottingham": "Nottinghamshire",
    "Derby": "Derbyshire",
    "Kingston upon Hull, City of": "East Riding of Yorkshire",
    "North East Lincolnshire": "Lincolnshire",
    "North Lincolnshire": "Lincolnshire",
    "York": "North Yorkshire",
    "Halton": "Cheshire",
    "Warrington": "Cheshire",
    "Blackburn with Darwen": "Lancashire",
    "Blackpool": "Lancashire",
    "Stoke-on-Trent": "Staffordshire",
    "Telford and Wrekin": "Shropshire",
    "Herefordshire, County of": "Herefordshire",
    "Rutland": "Rutland",
}


# ─────────────────────────────────────────────
# Type-level contracts (static checking)
# ─────────────────────────────────────────────

@overload
async def get_or_create_place(
    conn,
    name: str,
    place_type: Literal["county"],
    parent_id: None = None,
) -> int: ...


@overload
async def get_or_create_place(
    conn,
    name: str,
    place_type: Literal["town", "locality", "postcode"],
    parent_id: int,
) -> int: ...


# ─────────────────────────────────────────────
# Runtime implementation (single source of truth)
# ─────────────────────────────────────────────


async def get_or_create_place(
    conn,
    name: str,
    place_type: str,
    parent_id: int | None = None,
) -> int:
    """
    Atomically get or create a place entry.

    Rules:
    - county        → parent_id MUST be None
    - town/locality/postcode → parent_id MUST be int
    """
    """
    Atomically get or create a place entry

    Prevents race conditions when multiple workers try to create the same place
    Uses ON CONFLICT to handle concurrent inserts gracefully

    Args:
        conn: Database connection
        name: Place name
        place_type: 'county', 'town', 'locality', or 'postcode'
        parent_id: Parent place ID (None for top-level counties)

    Returns:
        Place ID
    """

    # ── Runtime guard (mandatory) ─────────────────
    if place_type == "county":
        if parent_id is not None:
            raise ValueError("County must not have parent_id")
    else:
        if parent_id is None:
            raise ValueError(f"{place_type} must have parent_id")

    # ── Special handling for postcodes (unique on name+type only) ──
    if place_type == "postcode":
        # Postcodes have a unique constraint on (name, place_type) only
        # If postcode exists, check if parent_id needs updating
        existing_postcode = await conn.fetchrow(
            """
            SELECT id, parent_id FROM places
            WHERE name = $1
              AND place_type = $2
            """,
            name,
            place_type,
        )

        if existing_postcode:
            # If parent_id is different, update it (migration or data correction)
            if existing_postcode['parent_id'] != parent_id:
                await conn.execute(
                    """
                    UPDATE places
                    SET parent_id = $1, updated_at = NOW()
                    WHERE id = $2
                    """,
                    parent_id,
                    existing_postcode['id']
                )
                print(f"[GEOCODING] Updated postcode {name} parent: {existing_postcode['parent_id']} → {parent_id}")

            return existing_postcode['id']

    # ── First, try to find existing entry ──────────
    place_id = await conn.fetchval(
        """
        SELECT id FROM places
        WHERE name = $1
          AND place_type = $2
          AND (
                parent_id = $3
             OR (parent_id IS NULL AND $3 IS NULL)
          )
        """,
        name,
        place_type,
        parent_id,
    )

    if place_id:
        return place_id

    # ── Try to insert, handle race conditions ──────
    try:
        place_id = await conn.fetchval(
            """
            INSERT INTO places (name, place_type, parent_id)
            VALUES ($1, $2, $3)
            ON CONFLICT (name, place_type, parent_id) DO NOTHING
            RETURNING id
            """,
            name,
            place_type,
            parent_id,
        )

        if place_id:
            print(f"[GEOCODING] Created {place_type}: {name} (parent_id={parent_id})")
            return place_id

    except Exception:
        # Another worker inserted concurrently, or postcode unique constraint violated
        print(f"[GEOCODING] Conflict creating {place_type} {name}, fetching existing...")

    # ── Fetch again after conflict ─────────────────
    # For postcodes, fetch by name+type only (ignore parent_id due to unique constraint)
    if place_type == "postcode":
        existing_postcode = await conn.fetchrow(
            """
            SELECT id, parent_id FROM places
            WHERE name = $1
              AND place_type = $2
            """,
            name,
            place_type,
        )

        if existing_postcode:
            # If parent_id is different, update it (migration or data correction)
            if existing_postcode['parent_id'] != parent_id:
                await conn.execute(
                    """
                    UPDATE places
                    SET parent_id = $1, updated_at = NOW()
                    WHERE id = $2
                    """,
                    parent_id,
                    existing_postcode['id']
                )
                print(f"[GEOCODING] Updated postcode {name} parent after conflict: {existing_postcode['parent_id']} → {parent_id}")

            return existing_postcode['id']
        return None
    else:
        place_id = await conn.fetchval(
            """
            SELECT id FROM places
            WHERE name = $1
              AND place_type = $2
              AND (
                    parent_id = $3
                 OR (parent_id IS NULL AND $3 IS NULL)
              )
            """,
            name,
            place_type,
            parent_id,
        )
        return place_id


def is_partial_postcode(postcode: str) -> bool:
    """
    Check if postcode is partial (outward code only)
    Examples:
        "KT19" -> True (partial)
        "KT19 9PR" -> False (full)
        "SW1A 1AA" -> False (full)
    """
    if not postcode:
        return True

    # Full UK postcode has format: outward_code + space + inward_code
    # Inward code is always 3 characters: digit + 2 letters
    full_postcode_pattern = r'^[A-Z]{1,2}\d{1,2}[A-Z]?\s\d[A-Z]{2}$'

    return not re.match(full_postcode_pattern, postcode.strip(), re.IGNORECASE)


async def reverse_geocode(latitude: float, longitude: float) -> dict:
    """
    Reverse geocode coordinates to get postcode details

    API: https://api.postcodes.io/postcodes?lat=51.3530900&lon=-0.26807

    Returns:
        {
            "postcode": "KT19 9PR",
            "admin_county": "Surrey",  # or admin_district for unitary authorities
            "admin_ward": "West Ewell"
        }
    """
    if not latitude or not longitude:
        return {"postcode": None, "admin_county": None, "admin_district": None, "admin_ward": None}

    try:
        url = f"https://api.postcodes.io/postcodes?lat={latitude}&lon={longitude}"

        async with aiohttp.ClientSession() as session:
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=10)) as response:
                if response.status == 200:
                    data = await response.json()

                    if data.get('status') == 200 and data.get('result'):
                        results = data['result']

                        # API returns an array of nearest postcodes
                        # Take the first (closest) one
                        if results and len(results) > 0:
                            nearest = results[0]
                            # Get county with proper fallback:
                            # 1. Use admin_county if available (traditional counties)
                            # 2. If None, check if admin_district is a unitary authority and map to ceremonial county
                            # 3. Otherwise use admin_district as-is
                            admin_county = nearest.get('admin_county')
                            admin_district = nearest.get('admin_district')

                            if admin_county:
                                county = admin_county
                            elif admin_district in UNITARY_TO_CEREMONIAL_COUNTY:
                                county = UNITARY_TO_CEREMONIAL_COUNTY[admin_district]
                            else:
                                county = admin_district

                            return {
                                "postcode": nearest.get('postcode'),
                                "admin_county": county,
                                "admin_district": admin_district,  # Town/city name
                                "admin_ward": nearest.get('admin_ward')
                            }
                else:
                    print(f"[GEOCODING] Failed for coordinates ({latitude}, {longitude}): HTTP {response.status}")

    except Exception as e:
        print(f"[GEOCODING] Error reverse geocoding ({latitude}, {longitude}): {e}")

    return {"postcode": None, "admin_county": None, "admin_district": None, "admin_ward": None}


def reverse_geocode_missing_postcodes():
    """
    Find addresses with coordinates but missing/partial postcodes and reverse geocode them.
    Uses coordinates to fetch: postcode, county, locality

    UPDATED: Now updates addresses table (not properties) with geographic data
    Converted from Celery task to regular function for PostgreSQL task queue.
    """
    async def _reverse_geocode():
        # Create database connection directly
        conn = await asyncpg.connect(**DB_CONFIG)

        try:
            # Get addresses with properties that have coordinates but address missing postcode or place_id
            # NOTE: Coordinates now come from properties table (Rightmove agent-set, precise)
            addresses = await conn.fetch("""
                SELECT DISTINCT ON (p.latitude, p.longitude)
                    a.id, p.latitude, p.longitude, a.place_id
                FROM addresses a
                JOIN properties p ON p.address_id = a.id
                WHERE p.latitude IS NOT NULL
                  AND p.longitude IS NOT NULL
                  AND a.place_id IS NULL
                ORDER BY p.latitude, p.longitude, a.id DESC
                LIMIT 100
            """)

            if not addresses:
                print("[GEOCODING] No addresses with coordinates to process")
                return {"geocoded": 0, "updated_addresses": 0}

            # All addresses with NULL place_id need geocoding
            to_geocode = [addr for addr in addresses if addr['place_id'] is None]

            if not to_geocode:
                print("[GEOCODING] All addresses have full postcodes and place data")
                return {"geocoded": 0, "updated_addresses": 0}

            print(f"[GEOCODING] Found {len(to_geocode)} addresses needing reverse geocoding")

            geocoded_count = 0
            updated_addresses = 0

            for addr in to_geocode:
                # Keep original DECIMAL values for UPDATE precision
                latitude = addr['latitude']
                longitude = addr['longitude']
                address_id = addr['id']
                existing_place_id = addr['place_id']

                # Reverse geocode the coordinates (convert to float for API)
                details = await reverse_geocode(float(latitude), float(longitude))

                if details['postcode']:
                    postcode_value = details['postcode']

                    # Create hierarchical places structure
                    place_id_to_set = existing_place_id

                    if not place_id_to_set and details['admin_county']:
                        # Get or create county in places table (atomic operation)
                        county_place_id = await get_or_create_place(
                            conn,
                            details['admin_county'],
                            'county',
                            parent_id=None
                        )

                        # Get or create town from admin_district
                        town_place_id = None
                        if details.get('admin_district'):
                            town_place_id = await get_or_create_place(
                                conn,
                                details['admin_district'],
                                'town',
                                parent_id=county_place_id
                            )

                        # Get locality from admin_ward if available
                        locality_place_id = None
                        if details['admin_ward']:
                            # Locality is child of town (if available), otherwise county
                            parent_for_locality = town_place_id if town_place_id else county_place_id
                            locality_place_id = await get_or_create_place(
                                conn,
                                details['admin_ward'],
                                'locality',
                                parent_id=parent_for_locality
                            )

                        # Create postcode under locality, town, or county (whichever is most specific)
                        parent_for_postcode = locality_place_id or town_place_id or county_place_id
                        postcode_place_id = await get_or_create_place(
                            conn,
                            postcode_value.strip().upper(),
                            'postcode',
                            parent_id=parent_for_postcode
                        )

                        # Set place_id to POSTCODE (most specific level available)
                        # This ensures addresses are linked to the full postcode, not just locality/town
                        place_id_to_set = postcode_place_id

                    # Build enriched display_address from API data
                    # Get the building name from the current address
                    current_building = await conn.fetchval(
                        "SELECT building FROM addresses WHERE id = $1",
                        address_id
                    )

                    # Construct display_address: building, locality, town, county, postcode
                    address_parts = []
                    if current_building:
                        address_parts.append(current_building)
                    if details.get('admin_ward'):
                        address_parts.append(details['admin_ward'])
                    if details.get('admin_district'):
                        address_parts.append(details['admin_district'])
                    if details.get('admin_county'):
                        address_parts.append(details['admin_county'])
                    if details.get('postcode'):
                        address_parts.append(details['postcode'])

                    enriched_display_address = ', '.join(address_parts)

                    # Update this address with place_id AND enriched display_address
                    if place_id_to_set:
                        try:
                            result = await conn.execute("""
                                UPDATE addresses
                                SET place_id = $1, display_address = $2
                                WHERE id = $3 AND place_id IS NULL
                            """,
                                place_id_to_set,
                                enriched_display_address,
                                address_id
                            )

                            rows_updated = int(result.split()[-1])
                            if rows_updated > 0:
                                updated_addresses += 1
                                geocoded_count += 1

                            print(f"[GEOCODING] Address {address_id}: {details['postcode']} ({details['admin_county']}, {details['admin_ward']})")
                        except asyncpg.exceptions.UniqueViolationError as e:
                            # Address with (building, place_id) already exists - merge them
                            print(f"[GEOCODING] Duplicate detected for Address {address_id}, merging...")

                            # Find the existing address with same building and place_id
                            existing_addr = await conn.fetchrow("""
                                SELECT id, display_address
                                FROM addresses
                                WHERE building = $1 AND place_id = $2
                            """, current_building, place_id_to_set)

                            if existing_addr:
                                # Reassign all properties from the NULL address to the existing address
                                props_reassigned = await conn.execute("""
                                    UPDATE properties
                                    SET address_id = $1
                                    WHERE address_id = $2
                                """, existing_addr['id'], address_id)

                                # Delete the NULL address
                                await conn.execute("""
                                    DELETE FROM addresses WHERE id = $1
                                """, address_id)

                                print(f"[GEOCODING] MERGED Address {address_id} -> {existing_addr['id']} ({details['postcode']})")
                                updated_addresses += 1
                                geocoded_count += 1
                            else:
                                print(f"[GEOCODING] SKIP Address {address_id}: Could not find existing address to merge ({details['postcode']})")
                else:
                    print(f"[GEOCODING] Failed to reverse geocode: ({latitude}, {longitude})")

                # Small delay to be nice to the API
                await asyncio.sleep(0.1)

            print(f"[GEOCODING] Complete: {geocoded_count} locations geocoded, {updated_addresses} addresses updated")

            return {
                "geocoded": geocoded_count,
                "updated_addresses": updated_addresses
            }

        except Exception as e:
            print(f"[GEOCODING] Error: {e}")
            raise
        finally:
            # Close the database connection
            await conn.close()

    try:
        return asyncio.run(_reverse_geocode())
    except RuntimeError as e:
        if "This event loop is already running" in str(e):
            # If running inside an existing event loop (Celery), use nest_asyncio
            import nest_asyncio
            nest_asyncio.apply()
            return asyncio.run(_reverse_geocode())
        raise


def schedule_reverse_geocoding():
    """
    Periodic task to check for and reverse geocode addresses with missing postcodes.
    Converted from Celery Beat task to regular function (can be triggered manually or via scheduler).
    """
    print("[GEOCODING] Running scheduled reverse geocoding check...")
    result = reverse_geocode_missing_postcodes.delay()
    return result.id
