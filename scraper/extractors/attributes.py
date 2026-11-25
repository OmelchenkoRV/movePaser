"""
Miscellaneous listing attributes: size, tenure, council tax band.

Tenure and council tax band share the same shape: scan the page's
text-bearing elements for a label/pattern that Rightmove renders without
stable selectors. The size is read from its own field only (FR-4.14).
"""
import logging
import re

from scraper.extractors.common import is_crash
from utils.sizes import parse_size, plausible_range, size_from_sizings

logger = logging.getLogger(__name__)


# The sizings list of the packed page data, window.__PAGE_MODEL.data:
# entry 0 points to propertyData, which points to sizings, one entry per
# unit. Inside the array every number in an object or list is the index
# of another entry. Returns null when the page has no such list; an empty
# list is a page whose size says "Ask agent".
SIZINGS_SCRIPT = r"""
() => {
    try {
        if (window.__PAGE_MODEL && typeof window.__PAGE_MODEL.data === 'string') {
            const d = JSON.parse(window.__PAGE_MODEL.data);
            if (Array.isArray(d) && d.length) {
                const ref = (v) => (typeof v === 'number')
                    ? ((Number.isInteger(v) && v >= 0 && v < d.length) ? d[v] : null)
                    : v;
                const field = (obj, key) =>
                    (obj && typeof obj === 'object' && !Array.isArray(obj) && key in obj)
                        ? ref(obj[key]) : null;
                const sizings = field(field(d[0], 'propertyData'), 'sizings');
                if (Array.isArray(sizings)) {
                    return sizings.map(ref).map((s) => ({
                        unit: field(s, 'unit'),
                        minimumSize: field(s, 'minimumSize'),
                        maximumSize: field(s, 'maximumSize'),
                    }));
                }
            }
        }
    } catch (e) {}
    return null;
}
"""

SIZE_FIELD_SELECTOR = '[data-testid="info-reel-SIZE-text"]'


async def extract_size(page, listing_id, bedrooms=None):
    """FR-4.14: the size in square feet, or None.

    Read from the page model's sizings list; on a page without one, from
    the SIZE field of the info reel ("928 sq ft" over "86 sq m"). Nothing
    else on the page is read: when the agent gives no size, a room or
    garden size in the description is not the house's. A size that is
    implausible for the number of bedrooms is logged and returned as
    None: "81 sq ft" for three bedrooms is square metres typed into the
    square-feet box.
    """
    size, source = None, None
    try:
        sizings = await page.evaluate(SIZINGS_SCRIPT)
        if isinstance(sizings, list):
            size, source = size_from_sizings(sizings), "page_model"
        else:
            el = await page.query_selector(SIZE_FIELD_SELECTOR)
            text = await el.inner_text() if el else None
            size, source = parse_size(text), "info_reel"
    except Exception as e:
        if is_crash(e):
            raise
        logger.debug(
            "Could not extract size",
            extra={"listing_id": listing_id},
            exc_info=True,
        )
        return None
    if size is None:
        return None
    low, high = plausible_range(bedrooms)
    if not low <= size <= high:
        logger.warning(
            "Size implausible for the bedrooms; stored as unknown",
            extra={
                "listing_id": listing_id,
                "size_sqft": size,
                "bedrooms": bedrooms,
                "lowest_sqft": low,
                "highest_sqft": high,
                "source": source,
            },
        )
        return None
    logger.debug(
        "Property size found",
        extra={"listing_id": listing_id, "size_sqft": size, "source": source},
    )
    return size


async def extract_tenure(page, listing_id):
    """Extract tenure information"""
    try:
        # Search all elements for tenure information
        elements = await page.query_selector_all('dt, dd, p, span, div')
        for el in elements:
            try:
                text = await el.inner_text()
                if not text:
                    continue

                text = text.strip()

                # Look for TENURE label or direct mentions
                if 'tenure' in text.lower() or len(text) < 30:
                    # Check for Freehold or Leasehold
                    if 'freehold' in text.lower():
                        logger.debug(
                            "Tenure detected",
                            extra={
                                "listing_id": listing_id,
                                "tenure": "Freehold",
                            },
                        )
                        return 'Freehold'
                    elif 'leasehold' in text.lower():
                        logger.debug(
                            "Tenure detected",
                            extra={
                                "listing_id": listing_id,
                                "tenure": "Leasehold",
                            },
                        )
                        return 'Leasehold'
            except Exception as inner_e:
                if is_crash(inner_e):
                    raise
                continue
    except Exception as e:
        if is_crash(e):
            raise
        logger.debug(
            "Could not extract tenure",
            extra={"listing_id": listing_id},
            exc_info=True,
        )
    return None


async def extract_council_tax_band(page, listing_id):
    """Extract council tax band (A-H)"""
    try:
        # Strategy 1: Look for specific dt/dd pairs with COUNCIL TAX
        council_elements = await page.query_selector_all('dt, dd, p, span, div')

        for el in council_elements:
            try:
                text = await el.inner_text()
                if not text:
                    continue

                text = text.strip()

                # Look for council tax band patterns
                # Matches: "Band A", "Band: D", "Tax Band B", "Council Tax Band C", etc.
                if 'council' in text.lower() and 'tax' in text.lower() and 'band' in text.lower():
                    # Extract band letter (with optional colon)
                    band_match = re.search(r'band\s*:?\s*([A-H])', text, re.IGNORECASE)
                    if band_match:
                        band = band_match.group(1).upper()
                        logger.debug(
                            "Council tax band found",
                            extra={
                                "listing_id": listing_id,
                                "council_tax_band": band,
                                "source": "direct_label",
                            },
                        )
                        return band

                # Also check for standalone "Band X" or "Band: X" near council tax labels
                elif 'band' in text.lower() and len(text) < 20:
                    # Short text like "Band A", "Band: D" or just "A"
                    band_match = re.search(r'band\s*:?\s*([A-H])|^([A-H])$', text, re.IGNORECASE)
                    if band_match:
                        band = (band_match.group(1) or band_match.group(2)).upper()
                        # Verify this is near council tax by checking nearby elements
                        parent = await el.evaluate_handle('el => el.parentElement')
                        if parent:
                            parent_text = await parent.inner_text()
                            if 'council' in parent_text.lower():
                                logger.debug(
                                    "Council tax band found",
                                    extra={
                                        "listing_id": listing_id,
                                        "council_tax_band": band,
                                        "source": "parent_check",
                                    },
                                )
                                return band

            except Exception as inner_e:
                if is_crash(inner_e):
                    raise
                continue

        # Strategy 2: Use JavaScript to search PAGE_MODEL
        try:
            council_script = r"""
            () => {
                // Check if council tax band is in the page model
                if (window.PAGE_MODEL && window.PAGE_MODEL.propertyData) {
                    const data = window.PAGE_MODEL.propertyData;

                    // Check various possible locations
                    if (data.councilTaxBand) return data.councilTaxBand;
                    if (data.keyFeatures) {
                        for (const feature of data.keyFeatures) {
                            const match = feature.match(/council.*tax.*band\s*([A-H])/i);
                            if (match) return match[1];
                        }
                    }
                }

                // Search all text content for council tax band
                const allText = document.body.innerText;
                const match = allText.match(/council.*tax.*band\s*([A-H])/i);
                if (match) return match[1];

                return null;
            }
            """
            band = await page.evaluate(council_script)
            if band:
                band = band.upper()
                logger.debug(
                    "Council tax band found",
                    extra={
                        "listing_id": listing_id,
                        "council_tax_band": band,
                        "source": "javascript",
                    },
                )
                return band
        except Exception as e:
            if is_crash(e):
                raise
            logger.debug(
                "JavaScript council tax extraction failed",
                extra={"listing_id": listing_id},
                exc_info=True,
            )

    except Exception as e:
        if is_crash(e):
            raise
        logger.debug(
            "Could not extract council tax band",
            extra={"listing_id": listing_id},
            exc_info=True,
        )

    return None
