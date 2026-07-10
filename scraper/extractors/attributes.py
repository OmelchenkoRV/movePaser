"""
Miscellaneous listing attributes: size, tenure, council tax band.

These share the same shape: scan the page's text-bearing elements for a
label/pattern that Rightmove renders without stable selectors.
"""
import logging
import re

from scraper.extractors.common import is_crash

logger = logging.getLogger(__name__)


async def extract_size(page, property_id):
    """Extract property size as integer (numeric value only)"""
    try:
        # Search all elements for size information
        elements = await page.query_selector_all('dt, dd, p, span, div')
        for el in elements:
            try:
                text = await el.inner_text()
                if not text:
                    continue

                text = text.strip()

                # Look for patterns like "1,200 sq ft", "120 m²", "100 sq m"
                if len(text) < 100:  # Avoid large text blocks
                    # Match patterns with numbers and size units
                    size_match = re.search(r'(\d+[,\s]*\d*)\s*(sq\s*ft|sq\s*m|m²|sqft|sqm)', text, re.IGNORECASE)
                    if size_match:
                        # Extract numeric part and remove commas/spaces
                        size_str = size_match.group(1).replace(',', '').replace(' ', '')
                        size_int = int(size_str)
                        logger.debug(
                            "Property size found",
                            extra={
                                "property_id": property_id,
                                "size": size_int,
                                "source_text": text.strip(),
                            },
                        )
                        return size_int
            except Exception as inner_e:
                if is_crash(inner_e):
                    raise
                continue
    except Exception as e:
        if is_crash(e):
            raise
        logger.debug(
            "Could not extract size",
            extra={"property_id": property_id},
            exc_info=True,
        )
    return None


async def extract_tenure(page, property_id):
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
                                "property_id": property_id,
                                "tenure": "Freehold",
                            },
                        )
                        return 'Freehold'
                    elif 'leasehold' in text.lower():
                        logger.debug(
                            "Tenure detected",
                            extra={
                                "property_id": property_id,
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
            extra={"property_id": property_id},
            exc_info=True,
        )
    return None


async def extract_council_tax_band(page, property_id):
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
                                "property_id": property_id,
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
                                        "property_id": property_id,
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
                        "property_id": property_id,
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
                extra={"property_id": property_id},
                exc_info=True,
            )

    except Exception as e:
        if is_crash(e):
            raise
        logger.debug(
            "Could not extract council tax band",
            extra={"property_id": property_id},
            exc_info=True,
        )

    return None
