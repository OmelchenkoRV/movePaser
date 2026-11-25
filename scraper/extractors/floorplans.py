"""
Floorplans (FR-7.15): the URLs of a listing's floorplans, which Rightmove
keeps apart from the gallery in its packed page data,
window.__PAGE_MODEL.data: entry 0 points to propertyData, which points to
floorplans. Inside the array every number in an object or list is the
index of another entry. utils/floorplans.py keeps the image entries.
"""
import logging
from typing import List, Optional

from scraper.extractors.common import is_crash
from utils.floorplans import floorplan_urls

logger = logging.getLogger(__name__)

FLOORPLANS_SCRIPT = r"""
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
                const plans = field(field(d[0], 'propertyData'), 'floorplans');
                if (Array.isArray(plans)) {
                    return plans.map(ref).map((p) => ({ url: field(p, 'url'), type: field(p, 'type') }));
                }
            }
        }
    } catch (e) {}
    return null;
}
"""


async def extract_floorplans(page, listing_id) -> Optional[List[str]]:
    """The URLs of the listing's floorplan images; [] for a page with none,
    None when the page has no floorplan list to read."""
    try:
        entries = await page.evaluate(FLOORPLANS_SCRIPT)
    except Exception as e:
        if is_crash(e):
            raise
        logger.debug("Could not read the floorplans", extra={"listing_id": listing_id}, exc_info=True)
        return None
    if not isinstance(entries, list):
        return None
    urls = floorplan_urls(entries)
    logger.debug("Floorplans found", extra={"listing_id": listing_id, "floorplans": len(urls)})
    return urls
