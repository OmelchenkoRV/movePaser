"""
'Added on' / 'Reduced on' date extraction.

The two banners share the exact same phrasing grammar ("added today",
"reduced yesterday", "added 3 days ago", "reduced on 22/01/2026"), so one
parameterised scanner serves both - the pre-C2 monolith carried two
copy-pasted 80-line functions that had already drifted once.
"""
import logging
import re
from datetime import datetime, timedelta

from scraper.extractors.common import is_crash

logger = logging.getLogger(__name__)


async def _extract_listing_date(page, property_id, verb):
    """Scan text blocks for '<verb> ...' date phrasing; verb is 'added' or 'reduced'."""
    label = f"{verb.capitalize()}-on date"
    date_key = f"{verb}_on"
    try:
        # Search all elements for "<verb> on" text
        elements = await page.query_selector_all('div, p, span')
        for el in elements:
            try:
                text = await el.inner_text()
                if text and verb in text.lower():
                    text_lower = text.lower()

                    # Check for "<verb> today"
                    if f'{verb} today' in text_lower or f'{verb} on today' in text_lower:
                        today_str = datetime.now().strftime('%d/%m/%Y')
                        logger.debug(
                            f"{label} inferred",
                            extra={
                                "property_id": property_id,
                                date_key: today_str,
                                "source": "today",
                            },
                        )
                        return today_str

                    # Check for "<verb> yesterday"
                    if f'{verb} yesterday' in text_lower or f'{verb} on yesterday' in text_lower:
                        yesterday = datetime.now() - timedelta(days=1)
                        yesterday_str = yesterday.strftime('%d/%m/%Y')
                        logger.debug(
                            f"{label} inferred",
                            extra={
                                "property_id": property_id,
                                date_key: yesterday_str,
                                "source": "yesterday",
                            },
                        )
                        return yesterday_str

                    # Check for "X days ago" format
                    days_ago_match = re.search(rf'{verb} (?:on )?(\d+) days? ago', text_lower)
                    if days_ago_match:
                        days = int(days_ago_match.group(1))
                        past_date = datetime.now() - timedelta(days=days)
                        past_date_str = past_date.strftime('%d/%m/%Y')
                        logger.debug(
                            f"{label} inferred",
                            extra={
                                "property_id": property_id,
                                date_key: past_date_str,
                                "days_ago": days,
                                "source": "days_ago",
                            },
                        )
                        return past_date_str

                    # Extract explicit date from "<Verb> on 22/01/2026"
                    date_match = re.search(rf'{verb} on (\d{{2}}/\d{{2}}/\d{{4}})', text, re.IGNORECASE)
                    if date_match:
                        date_str = date_match.group(1)
                        logger.debug(
                            f"{label} found",
                            extra={
                                "property_id": property_id,
                                date_key: date_str,
                                "source": "explicit",
                            },
                        )
                        return date_str
            except Exception as inner_e:
                if is_crash(inner_e):
                    raise
                continue
    except Exception as e:
        if is_crash(e):
            raise
        logger.debug(
            f"Could not extract '{verb.capitalize()} on' date",
            extra={"property_id": property_id},
            exc_info=True,
        )
    return None


async def extract_added_on(page, property_id):
    """Extract 'Added on' date"""
    return await _extract_listing_date(page, property_id, 'added')


async def extract_reduced_on(page, property_id):
    """Extract 'Reduced on' date"""
    return await _extract_listing_date(page, property_id, 'reduced')
