"""
Agent (estate agent branch) extraction: FR-9.1 and FR-9.2.

The branch ID and name come from the customer object in the packed page
data, window.__PAGE_MODEL.data: entry 0 points to propertyData, which
points to customer, which holds branchId and branchDisplayName. Inside
the array every number in an object or list is the index of another
entry. The "Marketed by" block in the markup is the fallback: its
data-testid="branchName" element holds the name, and its link ends in
"-<branch ID>.html".
"""
import logging
from typing import Dict, Optional

from scraper.extractors.common import is_crash

logger = logging.getLogger(__name__)


AGENT_SCRIPT = r"""
() => {
    const out = { branch_id: null, branch_name: null, source: null };
    try {
        if (window.__PAGE_MODEL && typeof window.__PAGE_MODEL.data === 'string') {
            const d = JSON.parse(window.__PAGE_MODEL.data);
            if (Array.isArray(d) && d.length) {
                // A number is an index into the array; one outside it means no value.
                const ref = (v) => (typeof v === 'number')
                    ? ((Number.isInteger(v) && v >= 0 && v < d.length) ? d[v] : null)
                    : v;
                const field = (obj, key) =>
                    (obj && typeof obj === 'object' && !Array.isArray(obj) && key in obj)
                        ? ref(obj[key]) : null;
                const customer = field(field(d[0], 'propertyData'), 'customer');
                const id = field(customer, 'branchId');
                const name = field(customer, 'branchDisplayName');
                if (typeof id === 'number' || (typeof id === 'string' && id.trim())) {
                    out.branch_id = String(id).trim();
                    out.source = 'page_model';
                }
                if (typeof name === 'string' && name.trim()) {
                    out.branch_name = name.trim();
                }
            }
        }
    } catch (e) {}
    if (!out.branch_id || !out.branch_name) {
        const el = document.querySelector('[data-testid="branchName"]');
        if (el) {
            const text = (el.innerText || el.textContent || '').trim();
            if (!out.branch_name && text) {
                out.branch_name = text;
            }
            const link = el.querySelector('a[href*="/estate-agents/agent/"]');
            const m = link && (link.getAttribute('href') || '').match(/-(\d+)\.html/);
            if (!out.branch_id && m) {
                out.branch_id = m[1];
                out.source = 'markup';
            }
        }
    }
    return out;
}
"""


def _clean(value) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


async def extract_agent(page, listing_id) -> Dict[str, Optional[str]]:
    """Return {"branch_id": ..., "branch_name": ...}; either may be None.

    The branch ID is returned as text, the form agents.rightmove_branch_id
    stores it in.
    """
    empty = {"branch_id": None, "branch_name": None}
    try:
        result = await page.evaluate(AGENT_SCRIPT)
    except Exception as e:
        if is_crash(e):
            raise
        logger.warning(
            "Failed to extract agent",
            extra={"listing_id": listing_id},
            exc_info=True,
        )
        return empty

    if not isinstance(result, dict):
        return empty
    agent = {
        "branch_id": _clean(result.get("branch_id")),
        "branch_name": _clean(result.get("branch_name")),
    }
    if agent["branch_id"] is None:
        logger.info(
            "Agent not found on page",
            extra={"listing_id": listing_id, "branch_name": agent["branch_name"]},
        )
    else:
        logger.debug(
            "Agent found",
            extra={"listing_id": listing_id, "source": result.get("source"), **agent},
        )
    return agent
