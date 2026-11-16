"""
Main entry point for geocoding worker
Maintains backward compatibility with existing task queue interface
"""
import asyncio
import logging

import aiohttp
import asyncpg
from db.config import DB_CONFIG
from db.places import PlaceRepository
from .api_client import PostcodesIOClient
from .repositories import AddressRepository
from .services import GeocodingService


logger = logging.getLogger(__name__)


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
    logger.info("Starting reverse geocoding worker")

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

        # One structured event with the full counter set. Grafana
        # queries can compare api_failures / database_errors /
        # duplicates_merged directly without parsing message text, and
        # the four prior conditional lines collapse into one record per
        # run that's easier to correlate against the worker task_id.
        logger.info(
            "Reverse geocoding batch complete",
            extra={
                "successfully_geocoded": stats.successfully_geocoded,
                "total_processed": stats.total_processed,
                "success_rate": stats.success_rate,
                "api_failures": stats.api_failures,
                "database_errors": stats.database_errors,
                "duplicates_merged": stats.duplicates_merged,
            },
        )

        return stats.to_dict()

    except Exception:
        # logger.exception captures the traceback; re-raised so the
        # task_handlers.geocoding_handler retry/audit logic sees it.
        logger.exception("Fatal geocoding worker error")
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
    logger.info(
        "Geocoding single address",
        extra={"address_id": address_id},
    )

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
            JOIN listing_snapshots p ON p.address_id = a.id
            WHERE a.id = $1
              AND p.latitude IS NOT NULL
              AND p.longitude IS NOT NULL
            LIMIT 1
            """,
            address_id
        )

        if not row:
            logger.warning(
                "Address not found or missing coordinates",
                extra={"address_id": address_id},
            )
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
            logger.info(
                "Single address geocoded",
                extra={"address_id": address_id},
            )
        else:
            # Specific failure reason already logged inside
            # GeocodingService.geocode_address (API failure / hierarchy
            # build error / etc.). This is the entry-point summary.
            logger.info(
                "Single address geocoding did not succeed",
                extra={"address_id": address_id},
            )

        return success

    except Exception:
        # Caught at the entry point so callers (manual scripts, retry
        # tooling) just get a False. logger.exception attaches the
        # traceback so the root cause stays diagnosable.
        logger.exception(
            "Error geocoding single address",
            extra={"address_id": address_id},
        )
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
    # Allow running directly for testing. Configure structured
    # logging so the function's own "batch complete" event (which
    # carries every counter) is visible on stdout - the previous
    # trailing print(stats) was redundant with that log record.
    from utils.logging_config import setup_logging
    setup_logging()
    asyncio.run(reverse_geocode_missing_postcodes())
