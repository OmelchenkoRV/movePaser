"""
Full-size image URL extraction from meta[itemprop=contentUrl] tags.
"""
import logging

logger = logging.getLogger(__name__)


async def extract_images(page, property_id) -> dict:
    """Collect full-size image URLs; returns {'count': n, 'full': [urls]}."""
    full_images = []

    # Extract images from meta tags with itemprop="contentUrl"
    # These contain all property images regardless of lazy loading
    meta_elements = await page.query_selector_all('meta[itemprop="contentUrl"]')
    logger.debug(
        "Image meta tags discovered",
        extra={
            "property_id": property_id,
            "meta_count": len(meta_elements),
        },
    )

    for meta in meta_elements:
        url = await meta.get_attribute("content")
        if not url:
            continue

        logger.debug(
            "Image meta URL",
            extra={
                "property_id": property_id,
                "image_url": url,
            },
        )

        # Accept all images from media.rightmove.co.uk
        # This includes both patterns:
        # - https://media.rightmove.co.uk/property-photo/...
        # - https://media.rightmove.co.uk/58k/57607/169356884/...
        if "media.rightmove.co.uk" in url and url.endswith(('.jpeg', '.jpg', '.png')):
            full_images.append(url)

    logger.debug(
        "Image batch captured",
        extra={
            "property_id": property_id,
            "captured_count": len(full_images),
        },
    )

    # Deduplicate while preserving order
    unique_full_images = list(dict.fromkeys(full_images))

    return {
        "count": len(unique_full_images),
        "full": unique_full_images,
    }
