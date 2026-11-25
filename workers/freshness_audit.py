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

  1. Removal banner - either the older BEM class `propertyUnpublished*`,
     or the strong phrase "property has been removed by the agent"
     anywhere in the raw HTML once React's `<!-- -->` comment markers are
     dropped (current pages split the phrase with them). The phrase is specific enough to
     trust even when the page still ships its page data (the "blurred
     details" mode).
  2. Price / status drift vs the stored latest snapshot, read from the
     packed `window.__PAGE_MODEL` data that Rightmove renders into the
     page (see read_listing_page()).

A page that loads but yields neither a price nor a status is counted as
unreadable in the run summary, so a change in Rightmove's page format
shows up there instead of silently turning the audit into a
removal-only check.

The same response also gives the listing's agent, which is stored for
listings that do not have it yet (FR-9.6, record_agent()), so existing
live listings get their agent without a re-scrape or an extra request.
It gives the size too, with its unit, which is written into the latest
snapshot when it differs (FR-4.14, record_size()): a size stored before
the scraper read the unit is put right the next time the listing is
audited. And it gives the floorplans: a floorplan task is queued for any
not stored yet (FR-7.15, record_floorplans()), so every live listing gets
its floorplans within a rotation of the audit.

If either signal fires, the property is reset to 'idle' so the next
Phase 2 run re-scrapes it with the full Playwright pipeline (which then
runs the authoritative `is_removed()` / status-detection / change
detection logic). If neither fires, the property's `last_checked_at` is
bumped so it rotates out of the audit queue for another rotation.

By design the worker does NOT write snapshots itself - it only marks
work for the existing scraper, and corrects the size of the latest one.
That keeps a single source of truth for "how to write a snapshot" (the
scraper service) and avoids drift between two ingestion paths.
"""
import asyncio
import json
import logging
import re
from dataclasses import dataclass
from typing import AbstractSet, Any, Dict, FrozenSet, List, Optional, Tuple

import aiohttp
import asyncpg

from db.config import DB_CONFIG
from db.repositories.listings import AGENT_SET, ListingRepository
from db.repositories.floorplans import new_urls
from db.repositories.snapshots import SnapshotRepository
from utils.floorplans import floorplan_urls
from utils.sizes import size_from_sizings, trusted_size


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
# React's server render separates text nodes with empty comments, so the
# raw page reads "removed by the <!-- -->agent<!-- -->." Comments are
# stripped and whitespace collapsed before looking for the phrase.
HTML_COMMENT_PATTERN = re.compile(r"<!--.*?-->", re.DOTALL)
WHITESPACE_PATTERN = re.compile(r"\s+")

# Rightmove renders the listing into the page as a packed page model:
#
#   window.__PAGE_MODEL = {"data": "<JSON string>", "encoding": "on"}; <more statements>
#
# The `data` string decodes to one flat array. Entry 0 is the root object,
# and inside every object and list a number is the index of another entry
# in the same array. The legacy `window.PAGE_MODEL.propertyData = {...}`
# assignment this worker used to read is no longer served.
PAGE_MODEL_PATTERN = re.compile(r"window\.__PAGE_MODEL\s*=\s*")

# Sale statuses Rightmove shows as page tags. Used only when a caller does
# not pass the names from the `statuses` table (run_freshness_audit does).
DEFAULT_STATUS_TAGS: FrozenSet[str] = frozenset({"SOLDSTC", "UNDEROFFER", "RESERVED"})


@dataclass
class FreshnessSignal:
    """What the lightweight check observed for one property.

    current_status_text is the matched page tag (e.g. "SOLD_STC"), "" for a
    page that was read and carries no status tag (available), or None when
    the status could not be read.
    """
    listing_id: str
    http_status: Optional[int]
    removed: bool
    current_price: Optional[int]
    current_status_text: Optional[str]
    error: Optional[str] = None
    # The page loaded but gave neither a price nor a status.
    unreadable: bool = False
    branch_id: Optional[int] = None
    branch_name: Optional[str] = None
    # FR-4.14: see ListingPage.
    size: Optional[int] = None
    size_read: bool = False
    # FR-7.15: see ListingPage.
    floorplans: Optional[List[str]] = None


@dataclass
class ListingPage:
    """What read_listing_page() found in one listing page.

    tags is None when the page has no tags entry at all, and [] when it
    has one with no tags in it. size is in square feet and only when it
    is plausible for the page's bedrooms; size_read says whether the page
    has a sizings list at all, so a page without one leaves the stored
    size alone while an empty list ("Ask agent") clears it. floorplans are
    the URLs of the page's floorplan images, None without a floorplan list.
    """
    price: Optional[int]
    tags: Optional[List[str]]
    branch_id: Optional[int]
    branch_name: Optional[str]
    size: Optional[int] = None
    size_read: bool = False
    floorplans: Optional[List[str]] = None


def detect_removal(html: str) -> bool:
    """True iff the HTML carries the unpublished banner or strong phrase.

    Both signals are checked against the raw HTML rather than rendered
    text, so we avoid the cost of any DOM parsing. Current pages carry a
    hashed class name instead of `propertyUnpublished*` and split the
    phrase with React comment markers, so in practice the phrase check
    (after dropping comments) is the one that fires.
    """
    if REMOVAL_BANNER_PATTERN.search(html):
        return True
    lowered = html.lower()
    if "removed by" not in lowered:
        return False  # cheap exit for live pages
    text = WHITESPACE_PATTERN.sub(" ", HTML_COMMENT_PATTERN.sub("", lowered))
    return STRONG_REMOVAL_PHRASE in text


def decode_page_model(html: str) -> Optional[List[Any]]:
    """Return the flat array behind `window.__PAGE_MODEL`, or None.

    Decodes exactly one JSON value after the assignment, because the same
    script tag carries more statements after it, then decodes its `data`
    string a second time. None means the page has no page model, or its
    `data` is not plain JSON (for example if Rightmove starts compressing
    it): the page is then unreadable.
    """
    m = PAGE_MODEL_PATTERN.search(html)
    if not m:
        return None
    try:
        outer, _ = json.JSONDecoder().raw_decode(html, m.end())
    except json.JSONDecodeError:
        return None
    if not isinstance(outer, dict) or not isinstance(outer.get("data"), str):
        return None
    try:
        packed = json.loads(outer["data"])
    except json.JSONDecodeError:
        return None
    if not isinstance(packed, list) or not packed or not isinstance(packed[0], dict):
        return None
    return packed


def _deref(packed: List[Any], value: Any) -> Any:
    """Follow one reference inside the packed array.

    A number is the index of the entry that holds the value; a number
    outside the array (Rightmove uses negative numbers as markers) means
    no value. Anything else is already the value.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        return value
    if 0 <= value < len(packed):
        return packed[value]
    return None


def _field(packed: List[Any], obj: Any, key: str) -> Any:
    """The value of obj[key], dereferenced; None if obj has no such key."""
    if not isinstance(obj, dict) or key not in obj:
        return None
    return _deref(packed, obj[key])


def parse_price(text: Any) -> Optional[int]:
    """'£350,000' -> 350000. None for anything without a number (e.g. 'POA')."""
    if not isinstance(text, str):
        return None
    m = re.search(r"\d[\d,]*", text)
    if not m:
        return None
    return int(m.group(0).replace(",", ""))


def read_listing_page(html: str) -> Optional[ListingPage]:
    """Read price, tags, agent and size from a listing page's packed page model.

    Follows entry 0 -> propertyData -> prices.primaryPrice, tags,
    customer.branchId / branchDisplayName, sizings and bedrooms (FR-4.14,
    utils/sizes.py) and floorplans (FR-7.15). propertyData.status is not
    read: it only says whether the listing is published or archived.
    Returns None when the page has no readable page model or no
    propertyData. Fields the page lacks come back as None, so the caller
    treats "couldn't tell" as "no drift".
    """
    packed = decode_page_model(html)
    if packed is None:
        return None
    property_data = _field(packed, packed[0], "propertyData")
    if not isinstance(property_data, dict):
        return None

    prices = _field(packed, property_data, "prices")
    price = parse_price(_field(packed, prices, "primaryPrice"))

    tags: Optional[List[str]] = None
    raw_tags = _field(packed, property_data, "tags")
    if isinstance(raw_tags, list):
        tags = [t for t in (_deref(packed, item) for item in raw_tags) if isinstance(t, str)]

    customer = _field(packed, property_data, "customer")
    branch_id = _field(packed, customer, "branchId")
    if isinstance(branch_id, bool) or not isinstance(branch_id, int):
        branch_id = None
    branch_name = _field(packed, customer, "branchDisplayName")
    if not isinstance(branch_name, str):
        branch_name = None

    size, size_read = None, False
    sizings = _field(packed, property_data, "sizings")
    if isinstance(sizings, list):
        entries = [_deref(packed, item) for item in sizings]
        size = size_from_sizings([
            {key: _field(packed, entry, key) for key in ("unit", "minimumSize", "maximumSize")}
            for entry in entries if isinstance(entry, dict)
        ])
        size = trusted_size(size, _field(packed, property_data, "bedrooms"))
        size_read = True

    floorplans = None
    plans = _field(packed, property_data, "floorplans")
    if isinstance(plans, list):
        entries = [_deref(packed, item) for item in plans]
        floorplans = floorplan_urls([
            {key: _field(packed, entry, key) for key in ("url", "type")}
            for entry in entries if isinstance(entry, dict)
        ])

    return ListingPage(price=price, tags=tags, branch_id=branch_id, branch_name=branch_name,
                       size=size, size_read=size_read, floorplans=floorplans)


def resolve_status(
    tags: Optional[List[str]],
    known_statuses: AbstractSet[str],
) -> Tuple[Optional[str], List[str]]:
    """Pick the sale status from the page tags.

    A tag counts only when, after _normalise(), it matches a known status
    name (also normalised). Returns (status, ignored_tags):
      - the first matching tag as the page spells it (e.g. "SOLD_STC");
      - "" when the page has tags but none matches: the listing is available;
      - None when the page has no tags entry, so the status is unknown.
    """
    if tags is None:
        return None, []
    matched = [t for t in tags if _normalise(t) in known_statuses]
    ignored = [t for t in tags if _normalise(t) not in known_statuses]
    return (matched[0] if matched else ""), ignored


async def fetch_known_statuses(conn: asyncpg.Connection) -> FrozenSet[str]:
    """Normalised names from `statuses` that a page tag can match.

    OFF THE MARKET is left out: it is never a page tag. The scraper assigns
    it when the page says the listing was removed by the agent.
    """
    rows = await conn.fetch("SELECT name FROM statuses")
    names = {_normalise(r["name"]) for r in rows}
    names.discard("")
    names.discard(_normalise("OFF THE MARKET"))
    return frozenset(names)


async def check_property(
    session: aiohttp.ClientSession,
    listing_id: str,
    semaphore: asyncio.Semaphore,
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
    known_statuses: AbstractSet[str] = DEFAULT_STATUS_TAGS,
) -> FreshnessSignal:
    """Single property HTTP check. Polite, low-budget, no JS rendering."""
    url = f"https://www.rightmove.co.uk/properties/{listing_id}"
    async with semaphore:
        try:
            timeout = aiohttp.ClientTimeout(total=timeout_seconds)
            async with session.get(url, timeout=timeout) as resp:
                # 404/410 from the CDN: treat as a removal signal and let
                # Phase 2 confirm with Playwright (which sees the actual
                # "removed by agent" banner most of the time).
                if resp.status in (404, 410):
                    return FreshnessSignal(
                        listing_id=listing_id,
                        http_status=resp.status,
                        removed=True,
                        current_price=None,
                        current_status_text=None,
                    )
                if resp.status != 200:
                    return FreshnessSignal(
                        listing_id=listing_id,
                        http_status=resp.status,
                        removed=False,
                        current_price=None,
                        current_status_text=None,
                        error=f"HTTP {resp.status}",
                    )
                html = await resp.text()
        except (asyncio.TimeoutError, aiohttp.ClientError) as e:
            return FreshnessSignal(
                listing_id=listing_id,
                http_status=None,
                removed=False,
                current_price=None,
                current_status_text=None,
                # str() of a timeout is empty, so keep the exception type.
                error=f"{type(e).__name__}: {e}" if str(e) else type(e).__name__,
            )

    removed = detect_removal(html)
    page = read_listing_page(html)
    if page is None:
        return FreshnessSignal(
            listing_id=listing_id,
            http_status=200,
            removed=removed,
            current_price=None,
            current_status_text=None,
            unreadable=True,
        )

    status_text, ignored_tags = resolve_status(page.tags, known_statuses)
    if ignored_tags:
        logger.info(
            "Ignored page tags that match no status",
            extra={"listing_id": listing_id, "tags": ",".join(ignored_tags)},
        )
    return FreshnessSignal(
        listing_id=listing_id,
        http_status=200,
        removed=removed,
        current_price=page.price,
        current_status_text=status_text,
        unreadable=page.price is None and status_text is None,
        branch_id=page.branch_id,
        branch_name=page.branch_name,
        size=page.size,
        size_read=page.size_read,
        floorplans=page.floorplans,
    )


async def fetch_candidates(
    conn: asyncpg.Connection,
    batch_size: int,
) -> List[Dict[str, Any]]:
    """Pick `batch_size` completed properties, oldest-checked first.

    Joins listing_state with the latest snapshot per property so the
    drift comparison later doesn't need a second round-trip per row.
    """
    # Reads v_listing_latest (Alembic 014) for the per-property latest
    # row, then joins listing_state for the audit cohort filter and
    # statuses for the OFF THE MARKET filter. The DISTINCT ON shape
    # used to live inline here; the view extracts it so this query
    # reads top-to-bottom without a subquery indirection.
    #
    # NB: Properties currently OFF THE MARKET are EXCLUDED from the audit
    # pool. The terminal status covers withdrawn, sold-and-delisted, and
    # re-listing - Rightmove gives re-listings new listing_ids, so a
    # property currently OFF THE MARKET will never legitimately transition
    # back to 'available' under the same id. Including them burns audit
    # capacity (and a Rightmove HTTP request per check) on confirming what
    # we already know.
    rows = await conn.fetch(
        """
        SELECT vpl.listing_id,
               vpl.price            AS latest_price,
               s.name               AS latest_status_name,
               ps.last_checked_at
        FROM v_listing_latest vpl
        JOIN listing_state ps ON ps.listing_id = vpl.listing_id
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
# Both page tags and our stored statuses can express the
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


async def _mark_idle(conn: asyncpg.Connection, listing_id: str) -> None:
    # Also bumps last_checked_at. The audit HAS just checked this property
    # over HTTP - the re-queue only signals that Phase 2 should confirm
    # with Playwright. Without bumping the timestamp, re-queued rows
    # linger in any "haven't been checked in 7 days" stale cohort until
    # Phase 2 catches them, which caused the stale-count drain rate to
    # be far below the audit's nominal capacity (~37/day net vs ~100/day
    # configured).
    await conn.execute(
        """UPDATE listing_state
              SET scrape_status   = 'idle',
                  retry_count     = 0,
                  last_error      = NULL,
                  last_checked_at = now()
            WHERE listing_id = $1""",
        listing_id,
    )


async def _bump_check_timestamp(conn: asyncpg.Connection, listing_id: str) -> None:
    await conn.execute(
        """UPDATE listing_state
              SET last_checked_at = now()
            WHERE listing_id = $1""",
        listing_id,
    )


async def record_agent(pool: asyncpg.Pool, signal: FreshnessSignal) -> bool:
    """FR-9.6: store the agent a light check read for a live listing.

    Uses the page check_property() already fetched, so no request is
    added. Only live pages count: a removed page or a failed check
    records nothing, and a listing without a listings row is left to its
    next full scrape. Returns True when the listing's agent was set or
    changed. A database error is logged and swallowed, so the agent
    never fails the check that read it.
    """
    if signal.error is not None or signal.removed or signal.branch_id is None:
        return False
    try:
        outcome = await ListingRepository(pool).record_checked_agent(
            signal.listing_id, str(signal.branch_id), signal.branch_name,
        )
    except Exception as e:
        logger.warning(
            "Could not record the agent read by a light check",
            extra={"listing_id": signal.listing_id, "error": f"{type(e).__name__}: {e}"},
        )
        return False
    return outcome == AGENT_SET


async def record_size(pool: asyncpg.Pool, signal: FreshnessSignal) -> bool:
    """FR-4.14: write the size a light check read into the listing's
    latest snapshot, when it differs.

    Uses the page check_property() already fetched, so no request is
    added. Only live pages with a sizings list count; a page without one
    says nothing about the size. Returns True when the snapshot's size
    changed. A database error is logged and swallowed, so the size never
    fails the check that read it.
    """
    if signal.error is not None or signal.removed or not signal.size_read:
        return False
    try:
        return await SnapshotRepository(pool).correct_size(signal.listing_id, signal.size)
    except Exception as e:
        logger.warning(
            "Could not correct the size read by a light check",
            extra={"listing_id": signal.listing_id, "error": f"{type(e).__name__}: {e}"},
        )
        return False


async def record_floorplans(pool: asyncpg.Pool, signal: FreshnessSignal) -> bool:
    """FR-7.15: queue a floorplan task for the floorplans a light check
    read that are not stored yet. Uses the page check_property() already
    fetched; only live pages count. Returns True when a task was queued. A
    failure is logged and swallowed, so the floorplans never fail the
    check that read them."""
    if signal.error is not None or signal.removed or not signal.floorplans:
        return False
    try:
        async with pool.acquire() as conn:
            new = await new_urls(conn, signal.listing_id, signal.floorplans)
        if not new:
            return False
        from workers.task_queue import trigger_floorplan_download
        return await trigger_floorplan_download(signal.listing_id, new) is not None
    except Exception as e:
        logger.warning(
            "Could not queue the floorplans read by a light check",
            extra={"listing_id": signal.listing_id, "error": f"{type(e).__name__}: {e}"},
        )
        return False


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
    pid = candidate["listing_id"]

    if signal.error is not None:
        # Nothing is written, so last_checked_at stays old and the next
        # audit picks the listing again. Warning so it shows in Grafana.
        logger.warning(
            "Light check failed; the listing is retried on the next audit",
            extra={
                "listing_id": pid,
                "http_status": signal.http_status,
                "error": signal.error,
            },
        )
        return "errors"

    if signal.removed:
        await _mark_idle(conn, pid)
        logger.info(
            "Removal signal detected, re-queued for Phase 2",
            extra={"listing_id": pid, "http_status": signal.http_status},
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
                "listing_id": pid,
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
                    "listing_id": pid,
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
    batch_size: int = 250,
    concurrency: int = DEFAULT_CONCURRENCY,
) -> Dict[str, Any]:
    """Top-level entry. Picks candidates, runs HTTP checks concurrently,
    applies decisions, returns a stats dict suitable for the handler's
    return value.

    `unreadable` is not an outcome bucket: it counts pages that loaded,
    showed no removal and gave neither price nor status. Those pages land
    in `unchanged`, so the buckets still add up to `checked`. Neither is
    `agents_recorded`, the number of listings whose agent was stored from
    the same pages (FR-9.6), nor `sizes_corrected`, the number whose
    latest snapshot took the size read from them (FR-4.14), nor
    `floorplans_queued`, the number given a floorplan task (FR-7.15).
    """
    # A pool of two: one connection for the run, one for record_agent(),
    # record_size() and record_floorplans().
    pool = await asyncpg.create_pool(**DB_CONFIG, min_size=1, max_size=2)
    try:
        async with pool.acquire() as conn:
            return await _audit(pool, conn, batch_size, concurrency)
    finally:
        await pool.close()


async def _audit(
    pool: asyncpg.Pool,
    conn: asyncpg.Connection,
    batch_size: int,
    concurrency: int,
) -> Dict[str, Any]:
    """One audit run on `conn`; `pool` serves record_agent(), record_size()
    and record_floorplans()."""
    candidates = await fetch_candidates(conn, batch_size)
    if not candidates:
        logger.info("No completed properties to audit")
        return {
            "checked": 0,
            "re_queued_removed": 0,
            "re_queued_drift": 0,
            "unchanged": 0,
            "errors": 0,
            "unreadable": 0,
        }

    known_statuses = await fetch_known_statuses(conn)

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
            check_property(
                session, c["listing_id"], semaphore,
                known_statuses=known_statuses,
            )
            for c in candidates
        ])

    stats = {
        "checked": len(candidates),
        "re_queued_removed": 0,
        "re_queued_drift": 0,
        "unchanged": 0,
        "errors": 0,
        "unreadable": 0,
        "agents_recorded": 0,
        "sizes_corrected": 0,
        "floorplans_queued": 0,
    }
    pages_read = 0
    for candidate, signal in zip(candidates, signals):
        if signal.error is None and not signal.removed:
            pages_read += 1
            if signal.unreadable:
                stats["unreadable"] += 1
        outcome = await decide_and_apply(conn, candidate, signal)
        if await record_agent(pool, signal):
            stats["agents_recorded"] += 1
        if await record_size(pool, signal):
            stats["sizes_corrected"] += 1
        if await record_floorplans(pool, signal):
            stats["floorplans_queued"] += 1
        if outcome not in stats:
            # Regression guard: a new/renamed outcome from
            # decide_and_apply that doesn't match a pre-declared
            # stats key would silently pollute the dict via
            # stats.get(outcome, 0) + 1 - the "errors" vs "error"
            # bug that made the summary counters not add up.
            logger.error(
                "Unknown audit outcome; discarding to keep summary honest",
                extra={"outcome": outcome, "listing_id": candidate["listing_id"]},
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
                    k: v for k, v in stats.items()
                    if k not in ("checked", "unreadable", "agents_recorded", "sizes_corrected",
                                 "floorplans_queued")
                },
            },
        )

    # Most live pages unreadable means Rightmove changed the page
    # format and the audit has quietly become a removal-only check.
    if pages_read and stats["unreadable"] * 2 > pages_read:
        logger.warning(
            "Most listing pages were unreadable; the page format may have changed",
            extra={"unreadable": stats["unreadable"], "pages_read": pages_read},
        )

    logger.info(
        "Audit complete",
        extra={
            "checked": stats["checked"],
            "re_queued_removed": stats["re_queued_removed"],
            "re_queued_drift": stats["re_queued_drift"],
            "unchanged": stats["unchanged"],
            "errors": stats["errors"],
            "unreadable": stats["unreadable"],
            "agents_recorded": stats["agents_recorded"],
            "sizes_corrected": stats["sizes_corrected"],
            "floorplans_queued": stats["floorplans_queued"],
        },
    )
    return stats
