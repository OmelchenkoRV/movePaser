"""
Main entry point for geocoding worker
Maintains backward compatibility with existing task queue interface
"""
import asyncio
import asyncpg
import aiohttp
from db.config import DB_CONFIG
from .api_client import PostcodesIOClient
from .repositories import PlaceRepository, AddressRepository
from .services import GeocodingService
from .models import GeocodingStats


async def reverse_geocode_missing_postcodes() -> dict:
    """
    Main worker function to geocode addresses missing place_id

    This is the entry point called by the task queue system.
    Maintains backward compatibility with the old interface.

    Process:
        1. Connect to database
        2. Create API client with connection pooling
        3. Process batch of addresses (100 at a time)
        4. Return statistics

    Returns:
        Dictionary with geocoding statistics:
            - total_processed: Number of addresses attempted
            - successfully_geocoded: Successfully updated addresses
            - api_failures: Failed API calls
            - database_errors: Database operation failures
            - duplicates_merged: Duplicate addresses merged
            - success_rate: Success percentage
    """
    print("[GEOCODING] Starting reverse geocoding worker...")

    conn = None
    http_session = None

    try:
        # Create database connection
        conn = await asyncpg.connect(**DB_CONFIG)

        # Create HTTP session for API calls (connection pooling)
        timeout = aiohttp.ClientTimeout(total=10)
        http_session = aiohttp.ClientSession(timeout=timeout)

        # Create dependencies
        api_client = PostcodesIOClient(session=http_session)
        place_repo = PlaceRepository(conn)
        address_repo = AddressRepository(conn)

        # Create service
        service = GeocodingService(
            api_client=api_client,
            place_repo=place_repo,
            address_repo=address_repo
        )

        # Process batch
        stats = await service.process_batch(batch_size=100)

        # Log results
        print(
            f"[GEOCODING] Completed: {stats.successfully_geocoded}/"
            f"{stats.total_processed} addresses geocoded "
            f"({stats.success_rate:.1f}% success)"
        )

        if stats.api_failures > 0:
            print(f"[GEOCODING] API failures: {stats.api_failures}")

        if stats.database_errors > 0:
            print(f"[GEOCODING] Database errors: {stats.database_errors}")

        if stats.duplicates_merged > 0:
            print(f"[GEOCODING] Duplicates merged: {stats.duplicates_merged}")

        return stats.to_dict()

    except Exception as e:
        print(f"[GEOCODING] Fatal error: {e}")
        raise

    finally:
        # Cleanup
        if http_session:
            await http_session.close()

        if conn:
            await conn.close()


async def reverse_geocode_single_address(address_id: int) -> bool:
    """
    Geocode a specific address by ID

    Useful for:
        - Manual geocoding of specific addresses
        - Retry failed addresses
        - Testing

    Args:
        address_id: Address ID to geocode

    Returns:
        True if successfully geocoded, False otherwise
    """
    print(f"[GEOCODING] Geocoding single address {address_id}...")

    conn = None
    http_session = None

    try:
        # Create database connection
        conn = await asyncpg.connect(**DB_CONFIG)

        # Create HTTP session
        timeout = aiohttp.ClientTimeout(total=10)
        http_session = aiohttp.ClientSession(timeout=timeout)

        # Fetch address
        row = await conn.fetchrow(
            """
            SELECT a.id, p.latitude, p.longitude, a.place_id, a.building
            FROM addresses a
            JOIN properties p ON p.address_id = a.id
            WHERE a.id = $1
              AND p.latitude IS NOT NULL
              AND p.longitude IS NOT NULL
            LIMIT 1
            """,
            address_id
        )

        if not row:
            print(f"[GEOCODING] Address {address_id} not found or missing coordinates")
            return False

        # Import here to avoid circular dependency
        from .models import AddressToGeocode

        address = AddressToGeocode(**dict(row))

        # Create service
        api_client = PostcodesIOClient(session=http_session)
        place_repo = PlaceRepository(conn)
        address_repo = AddressRepository(conn)

        service = GeocodingService(
            api_client=api_client,
            place_repo=place_repo,
            address_repo=address_repo
        )

        # Geocode
        success = await service.geocode_address(address)

        if success:
            print(f"[GEOCODING] Successfully geocoded address {address_id}")
        else:
            print(f"[GEOCODING] Failed to geocode address {address_id}")

        return success

    except Exception as e:
        print(f"[GEOCODING] Error geocoding address {address_id}: {e}")
        return False

    finally:
        # Cleanup
        if http_session:
            await http_session.close()

        if conn:
            await conn.close()


def run_geocoding_worker():
    """
    Synchronous wrapper for task queue

    The task queue might call this instead of the async function.
    """
    return asyncio.run(reverse_geocode_missing_postcodes())


if __name__ == "__main__":
    # Allow running directly for testing
    stats = asyncio.run(reverse_geocode_missing_postcodes())
    print(f"\nFinal stats: {stats}")
