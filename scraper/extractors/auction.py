"""
Auction flag extraction (FR-3.8).

Rightmove marks an auction listing itself. In the packed page data,
window.__PAGE_MODEL.data, entry 0 points to analyticsInfo, which points
to analyticsProperty, whose auctionOnly is true for an auction lot and
false otherwise. On 20 Nov 2026 it was true on every auction lot checked,
traditional auction houses and estate agents selling by auction alike,
and false on a private sale.

The fallback is the auction fees text, propertyData.text.
auctionFeesDisclaimer: "... as it is to be sold via auction ..." on an
auction lot, and no value on a private sale. Without auctionOnly the text
can therefore only say "auction"; its absence leaves the flag unknown
(None), which has_changes() never counts as a change.
"""
import logging
from typing import Optional

from scraper.extractors.common import is_crash

logger = logging.getLogger(__name__)


AUCTION_SCRIPT = r"""
() => {
    try {
        if (!window.__PAGE_MODEL || typeof window.__PAGE_MODEL.data !== 'string') {
            return null;
        }
        const d = JSON.parse(window.__PAGE_MODEL.data);
        if (!Array.isArray(d) || !d.length) {
            return null;
        }
        // A number is an index into the array; one outside it means no value.
        const ref = (v) => (typeof v === 'number')
            ? ((Number.isInteger(v) && v >= 0 && v < d.length) ? d[v] : null)
            : v;
        const field = (obj, key) =>
            (obj && typeof obj === 'object' && !Array.isArray(obj) && key in obj)
                ? ref(obj[key]) : null;
        const flag = field(field(field(d[0], 'analyticsInfo'), 'analyticsProperty'), 'auctionOnly');
        if (typeof flag === 'boolean') {
            return flag;
        }
        const fees = field(field(field(d[0], 'propertyData'), 'text'), 'auctionFeesDisclaimer');
        if (typeof fees === 'string' && fees.trim() !== '') {
            return true;
        }
    } catch (e) {}
    return null;
}
"""


async def extract_is_auction(page, listing_id) -> Optional[bool]:
    """True for an auction lot, False for any other sale, None when the
    page does not say."""
    try:
        value = await page.evaluate(AUCTION_SCRIPT)
    except Exception as e:
        if is_crash(e):
            raise
        logger.warning("Failed to read the auction flag", extra={"listing_id": listing_id}, exc_info=True)
        return None
    if isinstance(value, bool):
        return value
    logger.debug("No auction flag on the page", extra={"listing_id": listing_id})
    return None
