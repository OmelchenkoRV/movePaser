"""
Price and price-qualifier extraction.
"""
import logging

from scraper.extractors.common import get_text, is_crash

logger = logging.getLogger(__name__)

PRICE_SELECTORS = [
    'div[data-testid="primaryPrice"] span',
    'div[data-testid="price"]',
    'span._1gfnqJ3Vtd1z40MlC0MzXu span',
    'div._1gfnqJ3Vtd1z40MlC0MzXu span',
]


def _parse_price(price_str, property_id):
    """Convert price string like '£300,000' to integer 300000"""
    if not price_str:
        return None
    try:
        # Remove £ sign, commas, and any whitespace
        clean_price = price_str.replace('£', '').replace(',', '').strip()
        return int(clean_price)
    except (ValueError, AttributeError):
        logger.warning(
            "Could not parse price",
            extra={
                "property_id": property_id,
                "price_text": price_str,
            },
        )
        return None


async def extract_price(page, property_id) -> dict:
    """Extract the display price as an integer plus its original text."""
    price_text = await get_text(page, PRICE_SELECTORS, property_id)
    return {
        "price": _parse_price(price_text, property_id),
        "price_text": price_text,  # Keep original text for reference
    }


async def extract_price_qualifier(page, property_id):
    """Extract price qualifier (e.g., 'Offers in Region of', 'Guide Price', etc.)"""
    try:
        qualifier_script = """
        () => {
            // New packed format: window.__PAGE_MODEL.data is a JSON array where
            // the prices schema is the object holding both "primaryPrice" and
            // "displayPriceQualifier" keys, each pointing at the index of its
            // value. Requiring primaryPrice alongside avoids matching the
            // search-card analytics schema (key "priceQualifier", value the
            // literal string "None"). The schema's position varies per page,
            // so scan for it rather than hardcoding an index.
            if (window.__PAGE_MODEL && window.__PAGE_MODEL.data) {
                try {
                    const data = JSON.parse(window.__PAGE_MODEL.data);
                    for (let i = 0; i < data.length; i++) {
                        const entry = data[i];
                        if (entry && typeof entry === 'object' && !Array.isArray(entry)
                                && 'primaryPrice' in entry && 'displayPriceQualifier' in entry) {
                            const ref = entry.displayPriceQualifier;
                            const value = (typeof ref === 'number') ? data[ref] : ref;
                            // Properties without a qualifier resolve to "".
                            return (typeof value === 'string' && value.trim()) ? value : null;
                        }
                    }
                } catch (e) {}
            }
            // Legacy fallback: old PAGE_MODEL structure
            if (window.PAGE_MODEL && window.PAGE_MODEL.propertyData && window.PAGE_MODEL.propertyData.prices) {
                return window.PAGE_MODEL.propertyData.prices.displayPriceQualifier || null;
            }
            return null;
        }
        """
        qualifier = await page.evaluate(qualifier_script)
        if qualifier and qualifier.strip():
            logger.debug(
                "Price qualifier found",
                extra={
                    "property_id": property_id,
                    "qualifier": qualifier,
                },
            )
            return qualifier.strip()
        return None
    except Exception as e:
        if is_crash(e):
            raise
        logger.warning(
            "Failed to extract price qualifier",
            extra={"property_id": property_id},
            exc_info=True,
        )
        return None
