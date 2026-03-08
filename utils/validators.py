"""
Input validation utilities for the Rightmove Property Scraper

This module provides validation functions for property data to prevent:
- Invalid data causing crashes
- SQL injection (via parameterized queries)
- Data corruption
"""
from typing import Any, Optional
import re


class ValidationError(Exception):
    """Raised when validation fails"""
    pass


def validate_property_id(property_id: Any) -> int:
    """
    Validate Rightmove property ID

    Args:
        property_id: Raw property ID (int or string)

    Returns:
        Validated property ID as integer

    Raises:
        ValidationError: If property ID is invalid
    """
    try:
        pid = int(property_id)
        if pid <= 0 or pid > 999_999_999:
            raise ValidationError(f"Property ID out of range: {pid}")
        return pid
    except (ValueError, TypeError):
        raise ValidationError(f"Invalid property ID: {property_id}")


def validate_price(price: Any) -> Optional[int]:
    """
    Validate property price

    Args:
        price: Raw price (int, string, or None)

    Returns:
        Validated price as integer, or None if price is None

    Raises:
        ValidationError: If price is invalid
    """
    if price is None:
        return None

    try:
        price_int = int(price)
        if price_int < 0 or price_int > 100_000_000:
            raise ValidationError(f"Price out of range: {price_int}")
        return price_int
    except (ValueError, TypeError):
        raise ValidationError(f"Invalid price: {price}")


def validate_bedrooms(bedrooms: Any) -> Optional[int]:
    """
    Validate bedroom count

    Args:
        bedrooms: Raw bedroom count (int, string, or None)

    Returns:
        Validated bedroom count as integer, or None

    Raises:
        ValidationError: If bedroom count is invalid
    """
    if bedrooms is None:
        return None

    try:
        bed_int = int(bedrooms)
        if bed_int < 0 or bed_int > 50:
            raise ValidationError(f"Bedrooms out of range: {bed_int}")
        return bed_int
    except (ValueError, TypeError):
        raise ValidationError(f"Invalid bedrooms: {bedrooms}")


def validate_url(url: str) -> str:
    """
    Validate URL format

    Args:
        url: URL string

    Returns:
        Validated URL

    Raises:
        ValidationError: If URL is invalid
    """
    if not url or not isinstance(url, str):
        raise ValidationError(f"Invalid URL: {url}")

    # Basic URL pattern matching
    url_pattern = re.compile(
        r'^https?://'  # http:// or https://
        r'(?:(?:[A-Z0-9](?:[A-Z0-9-]{0,61}[A-Z0-9])?\.)+[A-Z]{2,6}\.?|'  # domain
        r'localhost|'  # localhost
        r'\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})'  # or IP
        r'(?::\d+)?'  # optional port
        r'(?:/?|[/?]\S+)$', re.IGNORECASE
    )

    if not url_pattern.match(url):
        raise ValidationError(f"Invalid URL format: {url}")

    return url


def sanitize_description(description: str, max_length: int = 10000) -> str:
    """
    Sanitize property description

    Args:
        description: Raw description text
        max_length: Maximum allowed length

    Returns:
        Sanitized description
    """
    if not isinstance(description, str):
        return ""

    # Remove null bytes (can cause database issues)
    sanitized = description.replace('\x00', '')

    # Limit length
    if len(sanitized) > max_length:
        sanitized = sanitized[:max_length]

    return sanitized.strip()


def sanitize_string(value: Any, max_length: int = 1000) -> Optional[str]:
    """
    Sanitize general string value

    Args:
        value: Raw string value
        max_length: Maximum allowed length

    Returns:
        Sanitized string or None
    """
    if value is None:
        return None

    if not isinstance(value, str):
        value = str(value)

    # Remove null bytes
    sanitized = value.replace('\x00', '')

    # Limit length
    if len(sanitized) > max_length:
        sanitized = sanitized[:max_length]

    return sanitized.strip() or None


def validate_coordinates(latitude: Any, longitude: Any) -> tuple[Optional[float], Optional[float]]:
    """
    Validate geographic coordinates

    Args:
        latitude: Raw latitude value
        longitude: Raw longitude value

    Returns:
        Tuple of (validated_latitude, validated_longitude) or (None, None)

    Raises:
        ValidationError: If coordinates are invalid
    """
    if latitude is None and longitude is None:
        return None, None

    try:
        lat = float(latitude) if latitude is not None else None
        lon = float(longitude) if longitude is not None else None

        # Validate ranges
        if lat is not None and (lat < -90 or lat > 90):
            raise ValidationError(f"Latitude out of range: {lat}")

        if lon is not None and (lon < -180 or lon > 180):
            raise ValidationError(f"Longitude out of range: {lon}")

        return lat, lon
    except (ValueError, TypeError) as e:
        raise ValidationError(f"Invalid coordinates: lat={latitude}, lon={longitude}: {e}")


def validate_postcode(postcode: str) -> Optional[str]:
    """
    Validate and normalize UK postcode

    Args:
        postcode: Raw postcode string

    Returns:
        Normalized postcode (uppercase, trimmed) or None

    Raises:
        ValidationError: If postcode format is invalid
    """
    if not postcode:
        return None

    if not isinstance(postcode, str):
        raise ValidationError(f"Invalid postcode type: {type(postcode)}")

    # Normalize: uppercase and strip whitespace
    normalized = postcode.strip().upper()

    # Basic UK postcode pattern (simplified)
    # Full pattern: https://en.wikipedia.org/wiki/Postcodes_in_the_United_Kingdom
    postcode_pattern = re.compile(
        r'^[A-Z]{1,2}\d{1,2}[A-Z]?\s?\d[A-Z]{2}$'
    )

    if not postcode_pattern.match(normalized):
        raise ValidationError(f"Invalid UK postcode format: {postcode}")

    return normalized
