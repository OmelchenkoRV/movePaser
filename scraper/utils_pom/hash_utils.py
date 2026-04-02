"""
Hash utilities for change detection
"""
import hashlib
import json


def compute_scrape_hash(price: int, status: str) -> str:
    """
    Compute hash from minimal signals for change detection

    Args:
        price: Property price
        status: Property status

    Returns:
        16-character hash string

    Note:
        Uses same hash function as PropertyScrapesManager for consistency
    """
    content = {'price': price, 'status': status}
    content_json = json.dumps(content, sort_keys=True)
    return hashlib.sha256(content_json.encode()).hexdigest()[:16]
