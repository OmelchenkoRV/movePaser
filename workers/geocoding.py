"""
Reverse geocoding worker - Main entry point (Phase 3: Clean architecture)

This module now serves as a thin compatibility layer that imports from the
refactored geocoding package. The actual implementation has been split into:
    - workers/geocoding_refactored/models.py       (Data models)
    - workers/geocoding_refactored/enums.py        (Constants & enums)
    - workers/geocoding_refactored/repositories.py (Database operations)
    - workers/geocoding_refactored/api_client.py   (Postcodes.io client)
    - workers/geocoding_refactored/services.py     (Business logic)

This maintains backward compatibility with existing code that imports from
workers.geocoding while using the new modular architecture internally.
"""
import asyncio
from workers.geocoding_refactored.geocoding import (
    reverse_geocode_missing_postcodes as _async_reverse_geocode,
    reverse_geocode_single_address as _async_reverse_geocode_single,
)


def reverse_geocode_missing_postcodes():
    """
    Public entry point for geocoding worker (maintains backward compatibility)

    Geocodes addresses that have coordinates but are missing place_id.
    Uses the refactored service layer internally while maintaining the same
    interface for existing code.

    Returns:
        dict: Geocoding statistics
            - total_processed: Number of addresses attempted
            - successfully_geocoded: Successfully updated addresses
            - api_failures: Failed API calls
            - database_errors: Database operation failures
            - duplicates_merged: Duplicate addresses merged
            - success_rate: Success percentage
    """
    try:
        return asyncio.run(_async_reverse_geocode())
    except RuntimeError as e:
        if "event loop is already running" in str(e):
            # If running inside an existing event loop, use nest_asyncio
            import nest_asyncio
            nest_asyncio.apply()
            return asyncio.run(_async_reverse_geocode())
        raise


def reverse_geocode_single_address(address_id: int) -> bool:
    """
    Geocode a specific address by ID

    Useful for:
        - Manual geocoding of specific addresses
        - Retry failed addresses
        - Testing

    Args:
        address_id: Address ID to geocode

    Returns:
        bool: True if successfully geocoded, False otherwise
    """
    try:
        return asyncio.run(_async_reverse_geocode_single(address_id))
    except RuntimeError as e:
        if "event loop is already running" in str(e):
            import nest_asyncio
            nest_asyncio.apply()
            return asyncio.run(_async_reverse_geocode_single(address_id))
        raise


# Backward compatibility: Export constants from the refactored module
from workers.geocoding_refactored.enums import UNITARY_TO_CEREMONIAL_COUNTY  # noqa: E402

__all__ = [
    'reverse_geocode_missing_postcodes',
    'reverse_geocode_single_address',
    'UNITARY_TO_CEREMONIAL_COUNTY',
]
