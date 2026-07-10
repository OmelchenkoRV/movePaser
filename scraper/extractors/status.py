"""
Property status badge extraction (SOLD STC, UNDER OFFER, etc.).
"""
import logging

from scraper.extractors.common import is_crash

logger = logging.getLogger(__name__)


async def extract_status(page, property_id):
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
        if is_crash(e):
            raise
        logger.warning(
            "Status scan failed",
            extra={"property_id": property_id},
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
                    "property_id": property_id,
                    "status": normalized,
                    "selector": selector,
                },
            )
            return normalized, False

    # No lozenge matched a known status (e.g. only "NEW HOME" or
    # "FREEHOLD" labels present). Genuine "no status badge" - treat as
    # available.
    return None, False
