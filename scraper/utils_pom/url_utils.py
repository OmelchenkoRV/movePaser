"""
URL parsing utilities
"""
from urllib.parse import parse_qs, urlparse
from typing import Optional


def extract_property_id(url: str) -> Optional[str]:
    """
    Extract property ID from Rightmove URL

    Args:
        url: Full property URL

    Returns:
        Property ID or None if not found

    Example:
        >>> extract_property_id("https://www.rightmove.co.uk/properties/123456789#/")
        '123456789'
    """
    parts = url.split('/properties/')
    if len(parts) > 1:
        prop_id = parts[1].split('#')[0].split('?')[0].split('/')[0]
        return prop_id
    return None


def extract_town_from_url(url: str) -> str:
    """
    Extract town name from Rightmove search URL

    Args:
        url: Rightmove search URL

    Returns:
        Town name or "Unknown"

    Note:
        This is kept for legacy compatibility but town should now be
        derived from property postcodes, not search URLs
    """
    try:
        parsed = urlparse(url)
        params = parse_qs(parsed.query)

        if 'displayLocationIdentifier' in params:
            town = params['displayLocationIdentifier'][0]
            if town.endswith('.html'):
                town = town[:-5]
            return town

        if 'locationIdentifier' in params:
            location_id = params['locationIdentifier'][0]
            return location_id.split('^')[-1] if '^' in location_id else location_id

        return "Unknown"
    except Exception as e:
        print(f"[WARNING] Failed to extract town from URL: {e}")
        return "Unknown"
