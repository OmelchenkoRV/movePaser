"""
Address extraction and parsing.
"""
import re

from scraper.extractors.common import get_text

ADDRESS_SELECTORS = [
    'h1[itemprop="streetAddress"]',
    'h1._2uQQ3SV0eMHL1P6t5ZDo2q',
    'h1[data-testid="address"]',
    'div[itemprop="address"] h1',
]


def parse_address(address_str: str) -> dict:
    """
    Parse address string into components

    IMPORTANT: Only extracts FULL UK postcodes (e.g., "CM3 1NZ", "SW1A 2AA")
    Partial postcodes (e.g., "KT19", "CM3") are ignored and left as NULL
    These will be filled in later by reverse geocoding from coordinates

    Example input: "Wandle Court, West Ewell, Epsom, KT19"
    Returns: {
        "line1": "Wandle Court",
        "postcode": None  # KT19 is partial, not full
    }

    Example input: "123 High Street, Chelmsford, CM3 1NZ"
    Returns: {
        "line1": "123 High Street",
        "postcode": "CM3 1NZ"  # Full postcode accepted
    }
    """
    if not address_str:
        return {"line1": None, "postcode": None}

    parts = [p.strip() for p in address_str.split(',')]

    # Only accept FULL UK postcodes with inward code (digit + 2 letters at end)
    # Format: AA9A 9AA, A9A 9AA, A9 9AA, A99 9AA, AA9 9AA, AA99 9AA
    # Examples: CM3 1NZ, SW1A 2AA, W1 2AB, EC1A 1BB
    # Rejects partial: CM3, KT19, SW1A
    postcode = None
    full_postcode_pattern = r'^[A-Z]{1,2}\d{1,2}[A-Z]?\s?\d[A-Z]{2}$'

    if len(parts) > 0:
        # Check last part for FULL postcode
        last_part = parts[-1].strip()
        if re.match(full_postcode_pattern, last_part, re.IGNORECASE):
            postcode = last_part
            parts = parts[:-1]
        # If partial postcode detected, leave as None for reverse geocoding

    # First part is line1 (street/building)
    line1 = parts[0] if len(parts) > 0 else None

    return {
        "line1": line1,
        "postcode": postcode
    }


async def extract_address(page, property_id) -> dict:
    """Extract the display address and its parsed components."""
    full_address = await get_text(page, ADDRESS_SELECTORS, property_id)
    return {
        "full_address": full_address,
        "address_parts": parse_address(full_address),
    }
