"""
Shared helpers for the per-section extractors.
"""
import logging

logger = logging.getLogger(__name__)

# Playwright crash markers. When one of these appears in an exception, the
# browser tab is dead and there is no point retrying the next selector against
# it - propagate the error so the outer scraper-service crash handler can
# restart the browser. Kept in sync with scraper/services/scraper_service.py
# (duplicated rather than imported to avoid a circular import).
CRASH_PHRASES = ("Page crashed", "Target crashed", "Target closed", "Browser closed")


def is_crash(exc: BaseException) -> bool:
    """Return True if the exception text matches a known Playwright crash."""
    msg = str(exc)
    return any(phrase in msg for phrase in CRASH_PHRASES)


async def get_text(page, selectors_list, property_id):
    """Try multiple selectors and return the first non-empty text match."""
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
            if is_crash(e):
                raise
            logger.debug(
                "Selector failed; trying next",
                extra={
                    "property_id": property_id,
                    "selector": selector,
                },
                exc_info=True,
            )
            continue

    logger.debug(
        "No match found for any selector",
        extra={
            "property_id": property_id,
            "selectors": selectors_list,
        },
    )
    return None
