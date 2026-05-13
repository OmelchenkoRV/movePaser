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


def compute_scrape_hash_from_card(price: int, status: str) -> str:
    """
    Compute hash from search result card data (price + status).

    Identical to compute_scrape_hash — exists as a named alias to make
    call sites in Phase 1 (card extraction) self-documenting.

    Args:
        price: Property price as integer (e.g. 360000), or None
        status: Status badge text (e.g. 'SOLD STC'), or None for normal listings

    Returns:
        16-character hash string
    """
    return compute_scrape_hash(price, status)
