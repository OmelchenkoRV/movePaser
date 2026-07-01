"""
Freshness audit worker - lightweight HTTP-only check for state drift on
properties that the two-phase scraper has stopped re-scraping.

The two-phase pipeline (Phase 1 search-card hash → Phase 2 Playwright
recheck) only refreshes a `completed` property when its card hash changes
on a search-results page. Once a listing falls off the searchable pages
(removed by agent, sorted out of the visible result range, or its card
genuinely hasn't changed), it sits frozen at its last snapshot forever.

This worker closes that gap. Once a day it picks the N oldest
'completed' properties, fetches each one over plain HTTP with a browser
User-Agent (no Playwright), and looks for two cheap signals:

  1. Removal banner - either the stable BEM class `propertyUnpublished*`,
     or the strong phrase "property has been removed by the agent"
     anywhere in the rendered HTML. The phrase is specific enough to
     trust even when the page still ships PAGE_MODEL data (the "blurred
     details" mode).
  2. Price / status drift vs the stored latest snapshot, extracted from
     Rightmove's server-side-rendered `window.PAGE_MODEL.propertyData`.

If either signal fires, the property is reset to 'idle' so the next
Phase 2 run re-scrapes it with the full Playwright pipeline (which then
runs the authoritative `is_removed()` / status-detection / change
detection logic). If neither fires, the property's `last_checked_at` is
bumped so it rotates out of the audit queue for another rotation.

By design the worker does NOT write snapshots itself - it only marks
work for the existing scraper. That keeps a single source of truth for
"how to write a snapshot" (the scraper service) and avoids drift between
two ingestion paths.
"""
import asyncio
import json
import logging
import re
from dataclasses import dataclass
from typing import Optional, List, Dict, Any, Tuple

import aiohttp
import asyncpg

from db.config import DB_CONFIG


logger = logging.getLogger(__name__)


# Browser-shaped UA. Rightmove's CDN serves different responses to
# non-browser clients (e.g. 410 Gone for listings that real browsers
# see as the unpublished-banner page). Matching a normal Chrome UA is
# the simplest way to read what a user would read.
BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
)

DEFAULT_CONCURRENCY = 10
DEFAULT_TIMEOUT_SECONDS = 15

# Mirror of PropertyDetailPage's two-tier removal detection. Kept in this
# module rather than imported because we deliberately want this worker to
# be independent of the Playwright scraper stack.
REMOVAL_BANNER_PATTERN = re.compile(
    r"class=[\"'][^\"']*propertyUnpublished[^\"']*[\"']",
    re.IGNORECASE,
)
STRONG_REMOVAL_PHRASE = "property has been removed by the agent"

# Rightmove SSR ships propertyData in a script tag. The packed __PAGE_MODEL.data
# array format is harder to walk from regex; we go after the legacy
# `window.PAGE_MODEL.propertyData = {...}` shape which is still emitted
# alongside it on detail pages.
PROPERTY_DATA_PATTERN = re.compile(
    r"window\.PAGE_MODEL\.propertyData\s*=\s*(\{.*?\});",
    re.DOTALL,
)


@dataclass
class FreshnessSignal:
    """What the lightweight check observed for one property."""
    property_id: str
    http_status: Optional[int]
    removed: bool
    current_price: Optional[int]
    current_status_text: Optional[str]
    error: Optional[str] = None


def detect_removal(html: str) -> bool:
    """True iff the HTML carries the unpublished banner or strong phrase.

    Both signals are checked against the raw HTML rather than rendered
    text - the SSR'd page contains both in plain string form, so we
    avoid the cost of any DOM parsing.
    """
    if REMOVAL_BANNER_PATTERN.search(html):
        return True
    return STRONG_REMOVAL_PHRASE in html.lower()


def parse_property_data(html: str) -> Optional[Dict[str, Any]]:
    """Pull the legacy propertyData object out of SSR HTML.

    Returns None when the pattern doesn't match or the JSON doesn't parse.
    The packed __PAGE_MODEL.data array is intentionally NOT walked here -
    if propertyData is absent we let Phase 2 do the authoritative read.
    """
    m = PROPERTY_DATA_PATTERN.search(html)
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except json.JSONDecodeError:
        return None


def extract_price_and_status(
    property_data: Dict[str, Any],
) -> Tuple[Optional[int], Optional[str]]:
    """Best-effort read of current price and status from propertyData.

    We return None where unsure so the comparison in decide_and_apply()
    treats "I couldn't tell" as "no drift" rather than triggering a spurious
    re-queue. Phase 2's full Playwright pass is the authority.
    """
    price: Optional[int] = None
    status: Optional[str] = None

    prices = property_data.get("prices") or {}
    primary = prices.get("primaryPrice")
    if isinstance(primary, str):
        digits = re.sub(r"[^\d]", "", primary)
        if digits:
            try:
                price = int(digits)
            except ValueError:
                pass

    status_field = property_data.get("status")
    if isinstance(status_field, dict):
        status = status_field.get("publishedStatus") or status_field.get("displayText")
    elif isinstance(status_field, str):
        status = status_field

    return price, status


async def check_property(
    session: aiohttp.ClientSession,
    property_id: str,
    semaphore: asyncio.Semaphore,
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
) -> FreshnessSignal:
    """Single property HTTP check. Polite, low-budget, no JS rendering."""
    url = f"https://www.rightmove.co.uk/properties/{property_id}"
    async with semaphore:
        try:
            timeout = aiohttp.ClientTimeout(total=timeout_seconds)
            async with session.get(url, timeout=timeout) as resp:
                # 404/410 from the CDN: treat as a removal signal and let
                # Phase 2 confirm with Playwright (which sees the actual
                # "removed by agent" banner most of the time).
                if resp.status in (404, 410):
                    return FreshnessSignal(
                        property_id=property_id,
                        http_status=resp.status,
                        removed=True,
                        current_price=None,
                        current_status_text=None,
                    )
                if resp.status != 200:
                    return FreshnessSignal(
                        property_id=property_id,
                        http_status=resp.status,
                        removed=False,
                        current_price=None,
                        current_status_text=None,
                        error=f"HTTP {resp.status}",
                    )
                html = await resp.text()
        except (asyncio.TimeoutError, aiohttp.ClientError) as e:
            return FreshnessSignal(
                property_id=property_id,
                http_status=None,
                removed=False,
                current_price=None,
                current_status_text=None,
                error=str(e),
            )

    removed = detect_removal(html)
    property_data = parse_property_data(html) or {}
    price, status_text = extract_price_and_status(property_data)
    return FreshnessSignal(
        property_id=property_id,
        http_status=200,
        removed=removed,
        current_price=price,
        current_status_text=status_text,
    )


async def fetch_candidates(
    conn: asyncpg.Connection,
    batch_size: int,
) -> List[Dict[str, Any]]:
    """Pick `batch_size` completed properties, oldest-checked first.

    Joins property_state with the latest snapshot per property so the
    drift comparison later doesn't need a second round-trip per row.
    """
    # Reads v_property_latest (Alembic 014) for the per-property latest
    # row, then joins property_state for the audit cohort filter and
    # statuses for the OFF THE MARKET filter. The DISTINCT ON shape
    # used to live inline here; the view extracts it so this query
    # reads top-to-bottom without a subquery indirection.
    #
    # NB: Properties currently OFF THE MARKET are EXCLUDED from the audit
    # pool. The terminal status covers withdrawn, sold-and-delisted, and
    # re-listing - Rightmove gives re-listings new property_ids, so a
    # property currently OFF THE MARKET will never legitimately transition
    # back to 'available' under the same id. Including them burns audit
    # capacity (and a Rightmove HTTP request per check) on confirming what
    # we already know.
    rows = await conn.fetch(
        """
        SELECT vpl.property_id,
               vpl.price            AS latest_price,
               s.name               AS latest_status_name,
               ps.last_checked_at
        FROM v_property_latest vpl
        JOIN property_state ps ON ps.property_id = vpl.property_id
        LEFT JOIN statuses s    ON s.id = vpl.status_id
        WHERE ps.scrape_status = 'completed'
          AND (s.name IS NULL OR LOWER(s.name) <> 'off the market')
        ORDER BY ps.last_checked_at NULLS FIRST
        LIMIT $1
        """,
        batch_size,
    )
    return [dict(r) for r in rows]


# Status strings that Rightmove uses to mean "no special badge / available".
# Both PAGE_MODEL.propertyData.status and our stored statuses can express the
# same idea with different spellings; mapping them all to the empty string
# lets equality work in both directions ("FOR_SALE" vs stored NULL no longer
# false-fires drift).
_AVAILABLE_INDICATORS = {"", "FORSALE", "AVAILABLE", "ONSALE"}


def _normalise(s: Optional[str]) -> str:
    """Uppercase + strip non-alphanumerics + map 'available' aliases to ''.

    Examples:
      'Sold STC'    -> 'SOLDSTC'
      'SOLD_STC'    -> 'SOLDSTC'
      'FOR_SALE'    -> ''           (canonical 'no badge')
      None          -> ''           (canonical 'no badge')
    """
    if not s:
        return ""
    cleaned = re.sub(r"[^A-Z0-9]", "", s.upper())
    if cleaned in _AVAILABLE_INDICATORS:
        return ""
    return cleaned


async def _mark_idle(conn: asyncpg.Connection, property_id: str) -> None:
    # Also bumps last_checked_at. The audit HAS just checked this property
    # over HTTP - the re-queue only signals that Phase 2 should confirm
    # with Playwright. Without bumping the timestamp, re-queued rows
    # linger in any "haven't been checked in 7 days" stale cohort until
    # Phase 2 catches them, which caused the stale-count drain rate to
    # be far below the audit's nominal capacity (~37/day net vs ~100/day
    # configured).
    await conn.execute(
        """UPDATE property_state
              SET scrape_status   = 'idle',
                  retry_count     = 0,
                  last_error      = NULL,
                  last_checked_at = now()
            WHERE property_id = $1""",
        property_id,
    )


async def _bump_check_timestamp(conn: asyncpg.Connection, property_id: str) -> None:
    await conn.execute(
        """UPDATE property_state
              SET last_checked_at = now()
            WHERE property_id = $1""",
        property_id,
    )


async def decide_and_apply(
    conn: asyncpg.Connection,
    candidate: Dict[str, Any],
    signal: FreshnessSignal,
) -> str:
    """Decide outcome for one property and write the resulting state change.

    Returns one of:
      're_queued_removed' - removal signal detected, Phase 2 will confirm
      're_queued_drift'   - price/status drift detected, Phase 2 will re-scrape
      'unchanged'         - no drift; last_checked_at refreshed
      'errors'            - check failed; nothing written, will try tomorrow.
                            NB: plural. Matches the stats dict key in
                            run_freshness_audit - if this drifts to
                            'error' singular, stats.get(outcome, 0) + 1
                            silently creates a new dict key and the
                            audit summary understates the true error
                            count (checked won't add up).
    """
    pid = candidate["property_id"]

    if signal.error is not None:
        return "errors"

    if signal.removed:
        await _mark_idle(conn, pid)
        logger.info(
            "Removal signal detected, re-queued for Phase 2",
            extra={"property_id": pid, "http_status": signal.http_status},
        )
        return "re_queued_removed"

    # Price drift. Only fires when the HTTP read returned a number AND it
    # differs from the stored snapshot. A None on either side = "we don't
    # know", which we treat as "no drift" so we don't churn Phase 2.
    latest_price = candidate.get("latest_price")
    if signal.current_price is not None and latest_price != signal.current_price:
        await _mark_idle(conn, pid)
        logger.info(
            "Price drift, re-queued for Phase 2",
            extra={
                "property_id": pid,
                "old_price": latest_price,
                "new_price": signal.current_price,
            },
        )
        return "re_queued_drift"

    # Status drift. Only consult when the HTTP read actually returned
    # something; current_status_text=None means "couldn't tell" and is
    # treated as no drift to avoid churning Phase 2 on transient read
    # failures. After normalisation, equality is enough - the helper
    # collapses spelling/casing variants and maps 'available' aliases
    # to the empty string so they compare equal to no-badge.
    if signal.current_status_text is not None:
        current = _normalise(signal.current_status_text)
        stored = _normalise(candidate.get("latest_status_name"))
        if current != stored:
            await _mark_idle(conn, pid)
            logger.info(
                "Status drift, re-queued for Phase 2",
                extra={
                    "property_id": pid,
                    "old_status": candidate.get("latest_status_name"),
                    "new_status": signal.current_status_text,
                },
            )
            return "re_queued_drift"

    # Nothing changed. Mark this rotation as done so the property rotates
    # to the back of the oldest-first audit queue.
    await _bump_check_timestamp(conn, pid)
    return "unchanged"


async def run_freshness_audit(
    batch_size: int = 100,
    concurrency: int = DEFAULT_CONCURRENCY,
) -> Dict[str, Any]:
    """Top-level entry. Picks candidates, runs HTTP checks concurrently,
    applies decisions, returns a stats dict suitable for the handler's
    return value."""
    conn = await asyncpg.connect(**DB_CONFIG)
    try:
        candidates = await fetch_candidates(conn, batch_size)
        if not candidates:
            logger.info("No completed properties to audit")
            return {
                "checked": 0,
                "re_queued_removed": 0,
                "re_queued_drift": 0,
                "unchanged": 0,
                "errors": 0,
            }

        logger.info(
            "Auditing %d properties",
            len(candidates),
            extra={"batch_size": len(candidates), "concurrency": concurrency},
        )

        semaphore = asyncio.Semaphore(concurrency)
        headers = {
            "User-Agent": BROWSER_UA,
            "Accept": "text/html,application/xhtml+xml",
        }
        async with aiohttp.ClientSession(headers=headers) as session:
            signals = await asyncio.gather(*[
                check_property(session, c["property_id"], semaphore)
                for c in candidates
            ])

        stats = {
            "checked": len(candidates),
            "re_queued_removed": 0,
            "re_queued_drift": 0,
            "unchanged": 0,
            "errors": 0,
        }
        for candidate, signal in zip(candidates, signals):
            outcome = await decide_and_apply(conn, candidate, signal)
            if outcome not in stats:
                # Regression guard: a new/renamed outcome from
                # decide_and_apply that doesn't match a pre-declared
                # stats key would silently pollute the dict via
                # stats.get(outcome, 0) + 1 - the "errors" vs "error"
                # bug that made the summary counters not add up.
                logger.error(
                    "Unknown audit outcome; discarding to keep summary honest",
                    extra={"outcome": outcome, "property_id": candidate["property_id"]},
                )
                stats["errors"] += 1
                continue
            stats[outcome] += 1

        # Cheap postcondition: every checked property must land in
        # exactly one of the outcome buckets. If this fires, a new
        # outcome path was added to decide_and_apply without a matching
        # stats key.
        bucket_total = (
            stats["re_queued_removed"]
            + stats["re_queued_drift"]
            + stats["unchanged"]
            + stats["errors"]
        )
        if bucket_total != stats["checked"]:
            logger.error(
                "Audit summary invariant broken: bucket_total != checked",
                extra={
                    "checked": stats["checked"],
                    "bucket_total": bucket_total,
                    "buckets": {
                        k: v for k, v in stats.items() if k != "checked"
                    },
                },
            )

        logger.info(
            "Audit complete",
            extra={
                "checked": stats["checked"],
                "re_queued_removed": stats["re_queued_removed"],
                "re_queued_drift": stats["re_queued_drift"],
                "unchanged": stats["unchanged"],
                "errors": stats["errors"],
            },
        )
        return stats
    finally:
        await conn.close()
