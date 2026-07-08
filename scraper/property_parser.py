import logging
import re
from datetime import datetime, timedelta


logger = logging.getLogger(__name__)


# Playwright crash markers. When one of these appears in an exception, the
# browser tab is dead and there is no point retrying the next selector against
# it - propagate the error so the outer scraper-service crash handler can
# restart the browser. Kept in sync with scraper/services/scraper_service.py
# (duplicated rather than imported to avoid a circular import).
_CRASH_PHRASES = ("Page crashed", "Target crashed", "Target closed", "Browser closed")


def _is_crash(exc: BaseException) -> bool:
    """Return True if the exception text matches a known Playwright crash."""
    msg = str(exc)
    return any(phrase in msg for phrase in _CRASH_PHRASES)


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


async def extract_property_details(page, url):  # noqa: C901
    """
    Given a property URL, extract key info and full-size images
    """
    await page.goto(url, wait_until="domcontentloaded")

    # Cookie consent is handled by PropertyDetailPage.load_property()
    # (once per page instance). Do NOT call accept_cookies here: on pages
    # where the banner is already gone it scans every ad iframe with
    # wait_for_selector timeouts, costing ~80s per property.

    # Wait for page to fully load
    await page.wait_for_timeout(2000)

    # Removed detection lives in PropertyDetailPage.is_removed() and is
    # called by ScraperService before extract_details(). If we got here,
    # the page is a live listing - just extract.

    data = {
        "url": url,
        "property_id": url.split("/properties/")[1].split("/")[0],
        "timestamp": datetime.utcnow(),  # Keep as datetime object, not string
        "removed": False,
        "status": None,
        "status_extraction_failed": False
    }

    async def get_text(selectors_list):
        """Try multiple selectors and return the first match"""
        if isinstance(selectors_list, str):
            selectors_list = [selectors_list]

        for selector in selectors_list:
            try:
                el = await page.query_selector(selector)
                if el:
                    text = await el.inner_text()
                    if text and text.strip():
                        return text.strip()
            except Exception as e:
                # Short-circuit: a crashed tab will fail every subsequent
                # selector with the same error - re-raise so the outer crash
                # handler can restart the browser instead of logging 20 lines.
                if _is_crash(e):
                    raise
                logger.debug(
                    "Selector failed; trying next",
                    extra={
                        "property_id": data["property_id"],
                        "selector": selector,
                    },
                    exc_info=True,
                )
                continue

        logger.debug(
            "No match found for any selector",
            extra={
                "property_id": data["property_id"],
                "selectors": selectors_list,
            },
        )
        return None

    # 1. Price - try multiple possible selectors
    price_text = await get_text([
        'div[data-testid="primaryPrice"] span',
        'div[data-testid="price"]',
        'span._1gfnqJ3Vtd1z40MlC0MzXu span',
        'div._1gfnqJ3Vtd1z40MlC0MzXu span'
    ])

    # Parse price to integer (remove £ and commas)
    def parse_price(price_str):
        """Convert price string like '£300,000' to integer 300000"""
        if not price_str:
            return None
        try:
            # Remove £ sign, commas, and any whitespace
            clean_price = price_str.replace('£', '').replace(',', '').strip()
            # Convert to integer
            return int(clean_price)
        except (ValueError, AttributeError):
            logger.warning(
                "Could not parse price",
                extra={
                    "property_id": data["property_id"],
                    "price_text": price_str,
                },
            )
            return None

    data["price"] = parse_price(price_text)
    data["price_text"] = price_text  # Keep original text for reference

    # 1b. Price qualifier (offer type) from PAGE_MODEL
    async def get_price_qualifier():
        """Extract price qualifier (e.g., 'Offers in Region of', 'Guide Price', etc.)"""
        try:
            qualifier_script = """
            () => {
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
                        "property_id": data["property_id"],
                        "qualifier": qualifier,
                    },
                )
                return qualifier.strip()
            return None
        except Exception as e:
            if _is_crash(e):
                raise
            logger.warning(
                "Failed to extract price qualifier",
                extra={"property_id": data["property_id"]},
                exc_info=True,
            )
            return None

    data["price_qualifier"] = await get_price_qualifier()

    # 2. Address - try multiple possible selectors
    full_address = await get_text([
        'h1[itemprop="streetAddress"]',
        'h1._2uQQ3SV0eMHL1P6t5ZDo2q',
        'h1[data-testid="address"]',
        'div[itemprop="address"] h1'
    ])

    data["full_address"] = full_address
    data["address_parts"] = parse_address(full_address)

    # 7. Coordinates from __PAGE_MODEL JSON
    async def get_coordinates():
        """Extract latitude and longitude from window.__PAGE_MODEL packed data structure"""
        try:
            coords_script = """
            () => {
                // New packed format: window.__PAGE_MODEL.data is a JSON array where
                // data[226] is the location schema {"latitude": 227, "longitude": 228, ...}
                // and the values sit at the indices the schema points to.
                if (window.__PAGE_MODEL && window.__PAGE_MODEL.data) {
                    try {
                        const data = JSON.parse(window.__PAGE_MODEL.data);
                        // Find the location schema entry - it's the object that has a "latitude" key
                        // pointing to another index. Scan for it rather than hardcoding index 226.
                        for (let i = 0; i < data.length; i++) {
                            const entry = data[i];
                            if (entry && typeof entry === 'object' && !Array.isArray(entry)
                                    && typeof entry.latitude === 'number'
                                    && typeof entry.longitude === 'number') {
                                const lat = data[entry.latitude];
                                const lng = data[entry.longitude];
                                if (typeof lat === 'number' && typeof lng === 'number') {
                                    return { latitude: lat, longitude: lng };
                                }
                            }
                        }
                    } catch (e) {}
                }
                // Legacy fallback: old PAGE_MODEL structure
                if (window.PAGE_MODEL && window.PAGE_MODEL.propertyData && window.PAGE_MODEL.propertyData.location) {
                    const loc = window.PAGE_MODEL.propertyData.location;
                    if (typeof loc.latitude === 'number' && typeof loc.longitude === 'number') {
                        return { latitude: loc.latitude, longitude: loc.longitude };
                    }
                }
                return null;
            }
            """

            coords = await page.evaluate(coords_script)

            if coords and coords.get('latitude') is not None and coords.get('longitude') is not None:
                latitude = float(coords['latitude'])
                longitude = float(coords['longitude'])
                logger.debug(
                    "Coordinates found",
                    extra={
                        "property_id": data["property_id"],
                        "lat": latitude,
                        "lon": longitude,
                    },
                )
                return {
                    "latitude": latitude,
                    "longitude": longitude
                }
            else:
                logger.debug(
                    "Coordinates not found in __PAGE_MODEL or PAGE_MODEL",
                    extra={"property_id": data["property_id"]},
                )
                return {"latitude": None, "longitude": None}

        except Exception as e:
            if _is_crash(e):
                raise
            # logger.warning with exc_info captures the traceback that
            # the old inline traceback.print_exc() emitted, so the
            # explicit import + print pair is no longer needed.
            logger.warning(
                "Failed to extract coordinates",
                extra={"property_id": data["property_id"]},
                exc_info=True,
            )
            return {"latitude": None, "longitude": None}

    data["coordinates"] = await get_coordinates()

    # 3. Bedrooms - try multiple possible selectors
    data["bedrooms"] = await get_text([
        'span[data-testid="info-reel-BEDROOMS-text"] p',
        'span[data-testid="info-reel-BEDROOMS-text"]',
        'dd:has(svg[data-testid="svg-bed"]) span p',
        'span[data-testid="beds"]'
    ])

    # 4. Property type - try multiple possible selectors
    data["property_type"] = await get_text([
        'span[data-testid="info-reel-PROPERTY_TYPE-text"] p',
        'span[data-testid="info-reel-PROPERTY_TYPE-text"]',
        'li[data-testid="property-type"]'
    ])

    # 5. Description
    async def get_description():
        """
        Extract the listing description.

        Rightmove rotates the obfuscated CSS classes that wrap the description,
        and not every page exposes data-testid="description" anymore - so when
        the direct selectors miss we fall back on stable structural signals:
        the "Description" heading text and the packed __PAGE_MODEL data.
        """
        text = await get_text([
            'div[data-testid="description"]',
            'div.STw8udCxUaBUMfOOZu0iL',
            'div._3nPVwR0HZYQah5tkVJHFh5',
            'div.OD0O7FWw1TjbTD4sdRi1_ div.STw8udCxUaBUMfOOZu0iL',
        ])
        if text:
            return text

        # Heading-based fallback: find <h*>Description</h*> and read the next
        # text block. The heading text is stable across CSS-class rotations.
        try:
            result = await page.evaluate("""
                () => {
                    const headings = Array.from(document.querySelectorAll('h1, h2, h3, h4'));
                    for (const h of headings) {
                        if ((h.textContent || '').trim().toLowerCase() !== 'description') continue;
                        let next = h.nextElementSibling;
                        while (next) {
                            const t = (next.innerText || '').trim();
                            if (t && t.length > 80) return t;
                            next = next.nextElementSibling;
                        }
                        const parent = h.parentElement;
                        if (parent) {
                            next = parent.nextElementSibling;
                            while (next) {
                                const t = (next.innerText || '').trim();
                                if (t && t.length > 80) return t;
                                next = next.nextElementSibling;
                            }
                        }
                    }
                    return null;
                }
            """)
            if result and result.strip():
                return result.strip()
        except Exception as e:
            if _is_crash(e):
                raise
            logger.debug(
                "Heading-based description extraction failed; trying PAGE_MODEL",
                extra={"property_id": data["property_id"]},
                exc_info=True,
            )

        # __PAGE_MODEL fallback: walk the packed data array for a "text"-style
        # pointer to a long string. Schema-driven like the coordinate lookup.
        try:
            result = await page.evaluate("""
                () => {
                    if (window.__PAGE_MODEL && window.__PAGE_MODEL.data) {
                        try {
                            const data = JSON.parse(window.__PAGE_MODEL.data);
                            for (let i = 0; i < data.length; i++) {
                                const e = data[i];
                                if (e && typeof e === 'object' && !Array.isArray(e)) {
                                    for (const key of ['description', 'text', 'summary']) {
                                        if (typeof e[key] === 'number') {
                                            const v = data[e[key]];
                                            if (typeof v === 'string' && v.length > 200) return v;
                                        }
                                    }
                                }
                            }
                        } catch (e) {}
                    }
                    if (window.PAGE_MODEL && window.PAGE_MODEL.propertyData
                            && window.PAGE_MODEL.propertyData.text) {
                        return window.PAGE_MODEL.propertyData.text.description || null;
                    }
                    return null;
                }
            """)
            if result and result.strip():
                return result.strip()
        except Exception as e:
            if _is_crash(e):
                raise
            logger.debug(
                "PAGE_MODEL description extraction failed",
                extra={"property_id": data["property_id"]},
                exc_info=True,
            )

        return None

    data["description"] = await get_description()

    # 6. Property status (SOLD STC, UNDER OFFER, etc.)
    async def get_status():
        """
        Detect the property status badge for THIS listing only.

        Returns (status, extraction_failed):
          (text, False)  badge found
          (None, False)  page scanned, no badge - genuine active listing
          (None, True)   page could not be scanned - extraction error

        Rightmove renders genuine `Sold STC` / `Under Offer` lozenges inside
        the "Recently sold & under offer - See similar nearby properties"
        widget for OTHER listings. A plain document-wide selector scan would
        pick up those lozenges and attribute them to this property - this is
        exactly the regression that produced false-positive emails for
        properties 89628750 and 89626386. So the scan is run inside JS where
        we can walk each candidate's ancestors and discard any lozenge that
        lives in a similar-properties / recently-sold / nearby-sold subtree.
        """
        # The exact phrases we accept as a status badge for the main listing.
        valid_statuses = {
            'SOLD STC', 'SOLD', 'SSTC',
            'UNDER OFFER',
            'LET AGREED',
            'RESERVED',
        }

        # JS scope-aware lozenge scan. Returns the first lozenge that is NOT
        # nested inside a similar-properties / recently-sold widget.
        script = r"""
            () => {
                const SELECTORS = [
                    'span.ksc_lozenge',
                    'span[data-testid^="property-tag-"]',
                    'span[data-test="soldLabel"]',
                    'div[data-test="soldLabel"]',
                    'span.soldLabel',
                    'div.soldLabel'
                ];
                const EXCLUDE_TEXT_PATTERNS = [
                    /recently sold/i,
                    /similar (nearby|properties|listings)/i,
                    /similar nearby/i,
                    /sold prices/i,
                    /nearby sold/i,
                    /you may also like/i,
                    /properties you might also like/i
                ];
                const EXCLUDE_ATTR_PATTERNS = [
                    /nearbysold/i,
                    /similarprop/i,
                    /soldprices/i,
                    /similar[-_]?(nearby|properties|listing)/i,
                    /recentlysold/i,
                    /related[-_]?listings/i,
                    /nearby[-_]?sold/i
                ];
                function inExcludedSubtree(el) {
                    let cur = el.parentElement;
                    let depth = 0;
                    while (cur && depth < 20) {
                        const cls = (cur.className && cur.className.toString) ? cur.className.toString() : '';
                        const id = cur.id || '';
                        const testid = (cur.getAttribute && cur.getAttribute('data-testid')) || '';
                        const blob = cls + ' ' + id + ' ' + testid;
                        for (const pat of EXCLUDE_ATTR_PATTERNS) {
                            if (pat.test(blob)) return true;
                        }
                        const tag = cur.tagName ? cur.tagName.toLowerCase() : '';
                        if (tag === 'section' || tag === 'aside') {
                            const heading = cur.querySelector('h1, h2, h3, h4');
                            if (heading) {
                                const headingText = (heading.textContent || '').trim();
                                for (const pat of EXCLUDE_TEXT_PATTERNS) {
                                    if (pat.test(headingText)) return true;
                                }
                            }
                        }
                        cur = cur.parentElement;
                        depth++;
                    }
                    return false;
                }
                const results = [];
                for (const sel of SELECTORS) {
                    const candidates = document.querySelectorAll(sel);
                    for (const el of candidates) {
                        if (inExcludedSubtree(el)) continue;
                        const text = (el.innerText || el.textContent || '').trim();
                        if (text) results.push({ text: text, selector: sel });
                    }
                }
                return results;
            }
        """

        try:
            results = await page.evaluate(script)
        except Exception as e:
            # A crashed tab should propagate immediately; the outer service
            # handler restarts the browser. Other scan failures are reported
            # as extraction_failed so change-detection doesn't treat them as
            # a genuine badge removal.
            if _is_crash(e):
                raise
            logger.warning(
                "Status scan failed",
                extra={"property_id": data["property_id"]},
                exc_info=True,
            )
            return None, True

        if not results:
            return None, False

        # Walk every candidate lozenge and return the first one whose text is
        # a known status. Rightmove regularly renders multiple lozenges on the
        # main listing (e.g. "NEW HOME" + "SOLD STC") - stopping at the first
        # match misclassifies the "NEW HOME"-first case as "no badge", which
        # downgrades a still-sold listing to status=NULL and produces a
        # spurious BACK TO MARKET notification on the next snapshot.
        for result in results:
            text = (result.get('text') or '').strip()
            if not text:
                continue
            normalized = text.upper()
            if normalized in valid_statuses:
                selector = result.get('selector', '?')
                logger.debug(
                    "Status badge found",
                    extra={
                        "property_id": data["property_id"],
                        "status": normalized,
                        "selector": selector,
                    },
                )
                return normalized, False

        # No lozenge matched a known status (e.g. only "NEW HOME" or
        # "FREEHOLD" labels present). Genuine "no status badge" - treat as
        # available.
        return None, False

    data["status"], data["status_extraction_failed"] = await get_status()

    # 7. Bathrooms
    data["bathrooms"] = await get_text([
        'span[data-testid="info-reel-BATHROOMS-text"] p',
        'span[data-testid="info-reel-BATHROOMS-text"]',
        'dd:has(svg[data-testid="svg-bathroom"]) span p',
    ])

    # 8. Added on date
    async def get_added_on():
        """Extract 'Added on' date"""
        try:
            # Search all elements for "Added on" text
            elements = await page.query_selector_all('div, p, span')
            for el in elements:
                try:
                    text = await el.inner_text()
                    if text and 'added' in text.lower():
                        text_lower = text.lower()

                        # Check for "added today"
                        if 'added today' in text_lower or 'added on today' in text_lower:
                            today_str = datetime.now().strftime('%d/%m/%Y')
                            logger.debug(
                                "Added-on date inferred",
                                extra={
                                    "property_id": data["property_id"],
                                    "added_on": today_str,
                                    "source": "today",
                                },
                            )
                            return today_str

                        # Check for "added yesterday"
                        if 'added yesterday' in text_lower or 'added on yesterday' in text_lower:
                            yesterday = datetime.now() - timedelta(days=1)
                            yesterday_str = yesterday.strftime('%d/%m/%Y')
                            logger.debug(
                                "Added-on date inferred",
                                extra={
                                    "property_id": data["property_id"],
                                    "added_on": yesterday_str,
                                    "source": "yesterday",
                                },
                            )
                            return yesterday_str

                        # Check for "X days ago" format
                        days_ago_match = re.search(r'added (?:on )?(\d+) days? ago', text_lower)
                        if days_ago_match:
                            days = int(days_ago_match.group(1))
                            past_date = datetime.now() - timedelta(days=days)
                            past_date_str = past_date.strftime('%d/%m/%Y')
                            logger.debug(
                                "Added-on date inferred",
                                extra={
                                    "property_id": data["property_id"],
                                    "added_on": past_date_str,
                                    "days_ago": days,
                                    "source": "days_ago",
                                },
                            )
                            return past_date_str

                        # Extract explicit date from "Added on 22/01/2026"
                        date_match = re.search(r'added on (\d{2}/\d{2}/\d{4})', text, re.IGNORECASE)
                        if date_match:
                            date_str = date_match.group(1)
                            logger.debug(
                                "Added-on date found",
                                extra={
                                    "property_id": data["property_id"],
                                    "added_on": date_str,
                                    "source": "explicit",
                                },
                            )
                            return date_str
                except Exception as inner_e:
                    if _is_crash(inner_e):
                        raise
                    continue
        except Exception as e:
            if _is_crash(e):
                raise
            logger.debug(
                "Could not extract 'Added on' date",
                extra={"property_id": data["property_id"]},
                exc_info=True,
            )
        return None

    data["added_on"] = await get_added_on()

    # 9. Reduced on date
    async def get_reduced_on():
        """Extract 'Reduced on' date"""
        try:
            # Search all elements for "Reduced on" text
            elements = await page.query_selector_all('div, p, span')
            for el in elements:
                try:
                    text = await el.inner_text()
                    if text and 'reduced' in text.lower():
                        text_lower = text.lower()

                        # Check for "reduced today"
                        if 'reduced today' in text_lower or 'reduced on today' in text_lower:
                            today_str = datetime.now().strftime('%d/%m/%Y')
                            logger.debug(
                                "Reduced-on date inferred",
                                extra={
                                    "property_id": data["property_id"],
                                    "reduced_on": today_str,
                                    "source": "today",
                                },
                            )
                            return today_str

                        # Check for "reduced yesterday"
                        if 'reduced yesterday' in text_lower or 'reduced on yesterday' in text_lower:
                            yesterday = datetime.now() - timedelta(days=1)
                            yesterday_str = yesterday.strftime('%d/%m/%Y')
                            logger.debug(
                                "Reduced-on date inferred",
                                extra={
                                    "property_id": data["property_id"],
                                    "reduced_on": yesterday_str,
                                    "source": "yesterday",
                                },
                            )
                            return yesterday_str

                        # Check for "X days ago" format
                        days_ago_match = re.search(r'reduced (?:on )?(\d+) days? ago', text_lower)
                        if days_ago_match:
                            days = int(days_ago_match.group(1))
                            past_date = datetime.now() - timedelta(days=days)
                            past_date_str = past_date.strftime('%d/%m/%Y')
                            logger.debug(
                                "Reduced-on date inferred",
                                extra={
                                    "property_id": data["property_id"],
                                    "reduced_on": past_date_str,
                                    "days_ago": days,
                                    "source": "days_ago",
                                },
                            )
                            return past_date_str

                        # Extract explicit date from "Reduced on 22/01/2026"
                        date_match = re.search(r'reduced on (\d{2}/\d{2}/\d{4})', text, re.IGNORECASE)
                        if date_match:
                            date_str = date_match.group(1)
                            logger.debug(
                                "Reduced-on date found",
                                extra={
                                    "property_id": data["property_id"],
                                    "reduced_on": date_str,
                                    "source": "explicit",
                                },
                            )
                            return date_str
                except Exception as inner_e:
                    if _is_crash(inner_e):
                        raise
                    continue
        except Exception as e:
            if _is_crash(e):
                raise
            logger.debug(
                "Could not extract 'Reduced on' date",
                extra={"property_id": data["property_id"]},
                exc_info=True,
            )
        return None

    data["reduced_on"] = await get_reduced_on()

    # 10. Property size (sq ft or sq m)
    async def get_size():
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
                                    "property_id": data["property_id"],
                                    "size": size_int,
                                    "source_text": text.strip(),
                                },
                            )
                            return size_int
                except Exception as inner_e:
                    if _is_crash(inner_e):
                        raise
                    continue
        except Exception as e:
            if _is_crash(e):
                raise
            logger.debug(
                "Could not extract size",
                extra={"property_id": data["property_id"]},
                exc_info=True,
            )
        return None

    data["size"] = await get_size()

    # 11. Tenure (Freehold/Leasehold)
    async def get_tenure():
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
                                    "property_id": data["property_id"],
                                    "tenure": "Freehold",
                                },
                            )
                            return 'Freehold'
                        elif 'leasehold' in text.lower():
                            logger.debug(
                                "Tenure detected",
                                extra={
                                    "property_id": data["property_id"],
                                    "tenure": "Leasehold",
                                },
                            )
                            return 'Leasehold'
                except Exception as inner_e:
                    if _is_crash(inner_e):
                        raise
                    continue
        except Exception as e:
            if _is_crash(e):
                raise
            logger.debug(
                "Could not extract tenure",
                extra={"property_id": data["property_id"]},
                exc_info=True,
            )
        return None

    data["tenure"] = await get_tenure()

    # 12. Council tax band
    async def get_council_tax_band():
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
                                    "property_id": data["property_id"],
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
                                            "property_id": data["property_id"],
                                            "council_tax_band": band,
                                            "source": "parent_check",
                                        },
                                    )
                                    return band

                except Exception as inner_e:
                    if _is_crash(inner_e):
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
                            "property_id": data["property_id"],
                            "council_tax_band": band,
                            "source": "javascript",
                        },
                    )
                    return band
            except Exception as e:
                if _is_crash(e):
                    raise
                logger.debug(
                    "JavaScript council tax extraction failed",
                    extra={"property_id": data["property_id"]},
                    exc_info=True,
                )

        except Exception as e:
            if _is_crash(e):
                raise
            logger.debug(
                "Could not extract council tax band",
                extra={"property_id": data["property_id"]},
                exc_info=True,
            )

        return None

    data["council_tax_band"] = await get_council_tax_band()

    # 13. Images (full size only)
    full_images = []

    # Extract images from meta tags with itemprop="contentUrl"
    # These contain all property images regardless of lazy loading
    meta_elements = await page.query_selector_all('meta[itemprop="contentUrl"]')
    logger.debug(
        "Image meta tags discovered",
        extra={
            "property_id": data["property_id"],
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
                "property_id": data["property_id"],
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
            "property_id": data["property_id"],
            "captured_count": len(full_images),
        },
    )

    # Deduplicate while preserving order
    unique_full_images = list(dict.fromkeys(full_images))

    data["images"] = {
        "count": len(unique_full_images),
        "full": unique_full_images,
    }

    return data
