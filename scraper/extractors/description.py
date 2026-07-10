"""
Listing description extraction.
"""
import logging

from scraper.extractors.common import get_text, is_crash

logger = logging.getLogger(__name__)


async def extract_description(page, property_id):
    """
    Extract the listing description.

    Rightmove rotates the obfuscated CSS classes that wrap the description,
    and not every page exposes data-testid="description" anymore - so when
    the direct selectors miss we fall back on stable structural signals:
    the "Description" heading text and the packed __PAGE_MODEL data.
    """
    text = await get_text(page, [
        'div[data-testid="description"]',
        'div.STw8udCxUaBUMfOOZu0iL',
        'div._3nPVwR0HZYQah5tkVJHFh5',
        'div.OD0O7FWw1TjbTD4sdRi1_ div.STw8udCxUaBUMfOOZu0iL',
    ], property_id)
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
        if is_crash(e):
            raise
        logger.debug(
            "Heading-based description extraction failed; trying PAGE_MODEL",
            extra={"property_id": property_id},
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
        if is_crash(e):
            raise
        logger.debug(
            "PAGE_MODEL description extraction failed",
            extra={"property_id": property_id},
            exc_info=True,
        )

    return None
