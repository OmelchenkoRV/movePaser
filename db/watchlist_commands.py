"""
The watchlist commands (FR-1), shared by manage_watchlist.py and the API's
watchlist routes (FR-10.2), so each rule is written once (FR-10.1).

    add            watch the house a listing belongs to, or update its watch
    remove         stop watching it; the row is kept (FR-1.2)
    set_hot        set or clear its hot window (FR-1.4)
    set_interval   change its check interval (FR-1.3)

Each returns a Result with an outcome; the CLI prints it, the API turns it
into a status code. Input that breaks a rule raises InvalidInput: an
interval under an hour, a hot window that does not end in the future, a
reason longer than REASON_MAX_LENGTH. The parse_* functions read the text
form both take (8h, 2d, 2026-12-03, 2026-12-02T18:00, 48h, off).

The data itself is read and written through the repositories, which hold
the house limits (NFR-1) and the rest of the watchlist SQL (NFR-15).
"""
import asyncio
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Awaitable, Callable, Dict, Optional
from zoneinfo import ZoneInfo

import aiohttp

from db.repositories.agents import AgentRepository
from db.repositories.dwellings import DwellingRepository
from db.repositories.listings import ListingRepository
from db.repositories.watchlist import (
    ADDED, HOT_CLEARED, HOT_SET, LIMIT_REACHED, MAX_WATCHED_HOUSES, NOT_WATCHED, REACTIVATED, UPDATED,
    WatchlistRepository,
)

logger = logging.getLogger(__name__)

LONDON = ZoneInfo("Europe/London")
MIN_CHECK_EVERY = timedelta(hours=1)
REASON_MAX_LENGTH = 500
PROPERTY_URL = "https://www.rightmove.co.uk/properties/{}"

# Outcomes beyond the repository's ADDED, REACTIVATED, UPDATED,
# LIMIT_REACHED, HOT_SET, HOT_CLEARED and NOT_WATCHED.
FETCH_FAILED = "fetch_failed"          # FR-1.5: the light fetch of a new listing failed
LISTING_NOT_FOUND = "listing_not_found"  # ... Rightmove has no page for the ID (404 or 410)
LISTING_REMOVED = "listing_removed"    # ... its page says the agent removed it
NO_AGENT = "no_agent"                  # ... the page names no agent
DEACTIVATED = "deactivated"
INTERVAL_SET = "interval_set"

SUCCEEDED = frozenset({ADDED, REACTIVATED, UPDATED, DEACTIVATED, HOT_SET, HOT_CLEARED, INTERVAL_SET})

# Rightmove answers an ID it has no listing for with 404 or 410. A listing
# its agent removed usually keeps its page, with the removal banner, so a
# 404 is reported as not found: the ID does not exist, or its page was
# taken down; the two cannot be told apart.
_NOT_FOUND_STATUSES = (404, 410)

_DURATION = re.compile(
    r"^\s*(\d{1,6})\s*(m|min|mins|minutes?|h|hr|hrs|hours?|d|days?)\s*$", re.IGNORECASE
)


class InvalidInput(ValueError):
    """Input that breaks a watchlist rule, reported without a traceback."""


@dataclass(frozen=True)
class FirstSight:
    """FR-1.5: what the light fetch of a never-scraped listing found."""
    agent: str
    queued: bool                       # False when it was already queued


@dataclass(frozen=True)
class Result:
    outcome: str
    listing_id: str
    dwelling: Optional[Dict] = None    # the house: id, paon, saon, street, postcode, notes
    watch: Optional[Dict] = None       # its watchlist row after the command
    first_sight: Optional[FirstSight] = None
    error: Optional[str] = None        # why the light fetch failed

    @property
    def ok(self) -> bool:
        return self.outcome in SUCCEEDED


# Input

def parse_duration(text: str) -> timedelta:
    match = _DURATION.match(text)
    if not match:
        raise InvalidInput(f"Not a duration: {text!r} (use for example 30m, 8h or 2d)")
    amount, unit = int(match.group(1)), match.group(2).lower()
    if unit.startswith("m"):
        return timedelta(minutes=amount)
    if unit.startswith("h"):
        return timedelta(hours=amount)
    return timedelta(days=amount)


def check_interval(every: Optional[timedelta]) -> Optional[timedelta]:
    if every is not None and every < MIN_CHECK_EVERY:
        raise InvalidInput("The check interval must be at least 1 hour")
    return every


def parse_check_every(text: Optional[str]) -> Optional[timedelta]:
    return None if text is None else check_interval(parse_duration(text))


def check_until(until: Optional[datetime], now: Optional[datetime] = None) -> Optional[datetime]:
    if until is not None and until <= (now or datetime.now(LONDON)):
        raise InvalidInput(f"The hot window must end in the future: {until.astimezone(LONDON):%Y-%m-%d %H:%M}")
    return until


def parse_until(text: str, now: Optional[datetime] = None) -> Optional[datetime]:
    """End of the hot window as an aware datetime, or None for "off". A
    date means the start of that day, London time."""
    now = now or datetime.now(LONDON)
    if text.strip().lower() in ("off", "none", "clear"):
        return None
    if _DURATION.match(text):
        until = now + parse_duration(text)
    else:
        try:
            until = datetime.fromisoformat(text.strip())
        except ValueError:
            raise InvalidInput(
                f"Not a date, time or duration: {text!r} (use 2026-12-03, 2026-12-02T18:00, 48h or off)"
            ) from None
        if until.tzinfo is None:
            until = until.replace(tzinfo=LONDON)
    return check_until(until, now)


def clean_reason(reason: Optional[str]) -> Optional[str]:
    """A reason as stored: trimmed, and None when empty, which keeps the
    stored one."""
    if reason is None or not reason.strip():
        return None
    if len(reason.strip()) > REASON_MAX_LENGTH:
        raise InvalidInput(f"The reason must be at most {REASON_MAX_LENGTH} characters")
    return reason.strip()


def fmt_interval(every: Optional[timedelta]) -> str:
    if every is None:
        return "-"
    minutes = int(every.total_seconds() // 60)
    if minutes % 1440 == 0:
        return f"{minutes // 1440}d"
    if minutes % 60 == 0:
        return f"{minutes // 60}h"
    return f"{minutes}m"


# Commands

async def light_fetch(listing_id: str):
    """One plain HTTP read of the listing page, as the freshness audit does."""
    from workers.freshness_audit import BROWSER_UA, check_property

    headers = {"User-Agent": BROWSER_UA, "Accept": "text/html,application/xhtml+xml"}
    async with aiohttp.ClientSession(headers=headers) as session:
        return await check_property(session, listing_id, asyncio.Semaphore(1))


async def _first_sight(pool, listing_id: str, fetch) -> Result:
    """FR-1.5: give a listing with no listings row its agent, its queue
    entry and its dwelling, or say why not. Nothing is written when the
    fetch fails."""
    signal = await fetch(listing_id)
    refused = None
    if signal.error is not None:
        refused = Result(FETCH_FAILED, listing_id, error=str(signal.error))
    elif signal.removed and getattr(signal, "http_status", None) in _NOT_FOUND_STATUSES:
        refused = Result(LISTING_NOT_FOUND, listing_id)
    elif signal.removed:
        refused = Result(LISTING_REMOVED, listing_id)
    elif signal.branch_id is None:
        refused = Result(NO_AGENT, listing_id)
    if refused is not None:
        logger.info(
            "Watch refused: the page of a new listing gives no agent",
            extra={"listing_id": listing_id, "outcome": refused.outcome,
                   "http_status": getattr(signal, "http_status", None)},
        )
        return refused

    agent_id = await AgentRepository(pool).get_or_create(str(signal.branch_id), signal.branch_name)
    listings = ListingRepository(pool)
    queued = await listings.ensure_listing_state(listing_id, PROPERTY_URL.format(listing_id))
    await listings.record_live_scrape(listing_id, agent_id)
    return Result(
        ADDED, listing_id,
        dwelling=await DwellingRepository(pool).for_listing(listing_id),
        first_sight=FirstSight(agent=signal.branch_name or f"agent {signal.branch_id}", queued=queued),
    )


async def add(
    pool,
    listing_id: str,
    reason: Optional[str] = None,
    every: Optional[timedelta] = None,
    fetch: Callable[[str], Awaitable] = light_fetch,
) -> Result:
    """Watch the house a listing belongs to (FR-1.1), with the default
    interval unless one is given (FR-1.3). On a house already watched, a
    reason or interval given now replaces the stored one. A never-scraped
    listing is fetched first (FR-1.5)."""
    reason, every = clean_reason(reason), check_interval(every)
    watchlist = WatchlistRepository(pool)
    first_sight = None
    dwelling = await DwellingRepository(pool).for_listing(listing_id)
    if dwelling is None:
        # A new listing means a new house, so refuse before the fetch.
        if await watchlist.active_count() >= MAX_WATCHED_HOUSES:
            return Result(LIMIT_REACHED, listing_id)
        seen = await _first_sight(pool, listing_id, fetch)
        if seen.dwelling is None:
            return seen
        dwelling, first_sight = seen.dwelling, seen.first_sight

    outcome = await watchlist.add(dwelling["id"], listing_id, reason, every)
    watch = None if outcome == LIMIT_REACHED else await watchlist.get(dwelling["id"])
    return Result(outcome, listing_id, dwelling=dwelling, watch=watch, first_sight=first_sight)


async def remove(pool, listing_id: str) -> Result:
    """Stop watching the house of a listing; the row is kept (FR-1.2)."""
    dwelling = await DwellingRepository(pool).for_listing(listing_id)
    if dwelling is None or not await WatchlistRepository(pool).deactivate(dwelling["id"]):
        return Result(NOT_WATCHED, listing_id, dwelling=dwelling)
    return Result(DEACTIVATED, listing_id, dwelling=dwelling,
                  watch=await WatchlistRepository(pool).get(dwelling["id"]))


async def set_hot(pool, listing_id: str, until: Optional[datetime]) -> Result:
    """Check the house hourly until `until`, or clear its window with None
    (FR-1.4)."""
    check_until(until)
    dwelling = await DwellingRepository(pool).for_listing(listing_id)
    if dwelling is None:
        return Result(NOT_WATCHED, listing_id)
    outcome = await WatchlistRepository(pool).set_hot_until(dwelling["id"], until)
    watch = await WatchlistRepository(pool).get(dwelling["id"]) if outcome in SUCCEEDED else None
    return Result(outcome, listing_id, dwelling=dwelling, watch=watch)


async def set_interval(pool, listing_id: str, every: timedelta) -> Result:
    """Change the check interval of a watched house (FR-1.3). Unlike add,
    it never starts a watch."""
    check_interval(every)
    dwelling = await DwellingRepository(pool).for_listing(listing_id)
    if dwelling is None or not await WatchlistRepository(pool).set_check_every(dwelling["id"], every):
        return Result(NOT_WATCHED, listing_id, dwelling=dwelling)
    return Result(INTERVAL_SET, listing_id, dwelling=dwelling,
                  watch=await WatchlistRepository(pool).get(dwelling["id"]))
