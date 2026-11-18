"""
Watchlist Management CLI (FR-1)

Watch a house by any of its Rightmove listing IDs. The watch belongs to
the house (dwelling), so every listing of the house is checked, including
a relist or a second agent's listing once it joins the house.

Usage:
    python manage_watchlist.py add <listing_id> [--reason TEXT] [--every 8h]
    python manage_watchlist.py rm <listing_id>
    python manage_watchlist.py list [--all]
    python manage_watchlist.py hot <listing_id> <until>

<listing_id> may also be a Rightmove property URL.

--every   check interval for the house: 30m, 2h, 1d ... (default 8h, minimum 1h).
          On an already watched house it replaces the stored interval.
<until>   end of the hot window, during which the house is checked hourly:
          a date (2026-12-03 means the start of that day, London time),
          a date and time (2026-12-02T18:00), a duration from now (48h, 3d),
          or "off" to clear it.

A listing that has never been scraped gets one light fetch to read its
agent; it is then queued for its first full scrape. If that fetch fails,
or the listing has been removed, the add is refused.

At most 20 houses are watched and at most 10 are in a hot window at once
(MAX_WATCHED_HOUSES and MAX_HOT_HOUSES in db/repositories/watchlist.py).
"""
import argparse
import asyncio
import os
import re
import sys
from datetime import datetime, timedelta
from typing import Awaitable, Callable, Optional
from zoneinfo import ZoneInfo

import aiohttp
import asyncpg

from db.config import DB_CONFIG
from db.repositories.agents import AgentRepository
from db.repositories.dwellings import DwellingRepository
from db.repositories.listings import ListingRepository
from db.repositories.watchlist import (
    ADDED, HOT_CHECK_EVERY, LIMIT_REACHED, MAX_HOT_HOUSES, MAX_WATCHED_HOUSES,
    NOT_WATCHED, REACTIVATED, WatchlistRepository,
)

LONDON = ZoneInfo("Europe/London")
MIN_CHECK_EVERY = timedelta(hours=1)
PROPERTY_URL = "https://www.rightmove.co.uk/properties/{}"

_DURATION = re.compile(
    r"^\s*(\d+)\s*(m|min|mins|minutes?|h|hr|hrs|hours?|d|days?)\s*$", re.IGNORECASE
)


_HOUSE_LIMIT = (
    f"Refused: {MAX_WATCHED_HOUSES} houses are already watched, the most allowed. "
    "Stop watching one with `rm <listing_id>` first."
)


class UsageError(ValueError):
    """Bad command-line input, reported without a traceback."""


def parse_listing_id(text: str) -> str:
    """A listing ID, or the ID taken from a Rightmove property URL."""
    match = re.search(r"/properties/(\d+)", text) or re.fullmatch(r"\s*(\d+)\s*", text)
    if not match:
        raise UsageError(f"Not a listing ID or Rightmove property URL: {text!r}")
    return match.group(1)


def parse_duration(text: str) -> timedelta:
    match = _DURATION.match(text)
    if not match:
        raise UsageError(f"Not a duration: {text!r} (use for example 30m, 8h or 2d)")
    amount, unit = int(match.group(1)), match.group(2).lower()
    if unit.startswith("m"):
        return timedelta(minutes=amount)
    if unit.startswith("h"):
        return timedelta(hours=amount)
    return timedelta(days=amount)


def parse_check_every(text: Optional[str]) -> Optional[timedelta]:
    if text is None:
        return None
    every = parse_duration(text)
    if every < MIN_CHECK_EVERY:
        raise UsageError("The check interval must be at least 1 hour")
    return every


def parse_until(text: str, now: Optional[datetime] = None) -> Optional[datetime]:
    """End of the hot window as an aware datetime, or None for "off"."""
    now = now or datetime.now(LONDON)
    if text.strip().lower() in ("off", "none", "clear"):
        return None
    if _DURATION.match(text):
        until = now + parse_duration(text)
    else:
        try:
            until = datetime.fromisoformat(text.strip())
        except ValueError:
            raise UsageError(
                f"Not a date, time or duration: {text!r} (use 2026-12-03, 2026-12-02T18:00, 48h or off)"
            ) from None
        if until.tzinfo is None:
            until = until.replace(tzinfo=LONDON)
    if until <= now:
        raise UsageError(f"The hot window must end in the future: {until:%Y-%m-%d %H:%M}")
    return until


def fmt_interval(every: Optional[timedelta]) -> str:
    if every is None:
        return "-"
    minutes = int(every.total_seconds() // 60)
    if minutes % 1440 == 0:
        return f"{minutes // 1440}d"
    if minutes % 60 == 0:
        return f"{minutes // 60}h"
    return f"{minutes}m"


def fmt_time(value: Optional[datetime]) -> str:
    return value.astimezone(LONDON).strftime("%Y-%m-%d %H:%M") if value else "-"


def fmt_price(price) -> str:
    return f"£{price:,}" if isinstance(price, int) else "-"


def fmt_address(watch: dict) -> str:
    parts = [p for p in (watch.get("saon"), watch.get("paon"), watch.get("street"), watch.get("postcode")) if p]
    return ", ".join(parts) or "(no address yet)"


async def light_fetch(listing_id: str):
    """One plain HTTP read of the listing page, as the freshness audit does."""
    from workers.freshness_audit import BROWSER_UA, check_property

    headers = {"User-Agent": BROWSER_UA, "Accept": "text/html,application/xhtml+xml"}
    async with aiohttp.ClientSession(headers=headers) as session:
        return await check_property(session, listing_id, asyncio.Semaphore(1))


async def _first_sight(pool, listing_id: str, fetch) -> Optional[dict]:
    """FR-1.5: give a listing with no listings row its agent, its queue entry
    and its dwelling, or explain why not."""
    signal = await fetch(listing_id)
    if signal.error is not None:
        print(f"Refused: could not fetch listing {listing_id} ({signal.error}).")
        return None
    if signal.removed:
        print(f"Refused: listing {listing_id} has been removed from Rightmove, so its agent cannot be read.")
        return None
    if signal.branch_id is None:
        print(f"Refused: no agent found on the page of listing {listing_id}.")
        return None

    agent_id = await AgentRepository(pool).get_or_create(str(signal.branch_id), signal.branch_name)
    listings = ListingRepository(pool)
    queued = await listings.ensure_listing_state(listing_id, PROPERTY_URL.format(listing_id))
    await listings.record_live_scrape(listing_id, agent_id)
    print(f"Listing {listing_id} ({signal.branch_name or 'agent ' + str(signal.branch_id)}) "
          f"{'queued for its first full scrape' if queued else 'is already queued'}.")
    return await DwellingRepository(pool).for_listing(listing_id)


async def add_watch(
    pool,
    listing_id: str,
    reason: Optional[str] = None,
    every: Optional[timedelta] = None,
    fetch: Callable[[str], Awaitable] = light_fetch,
) -> int:
    dwelling = await DwellingRepository(pool).for_listing(listing_id)
    if dwelling is None:
        # A new listing means a new house, so refuse before the fetch.
        if await WatchlistRepository(pool).active_count() >= MAX_WATCHED_HOUSES:
            print(_HOUSE_LIMIT)
            return 1
        dwelling = await _first_sight(pool, listing_id, fetch)
        if dwelling is None:
            return 1

    outcome = await WatchlistRepository(pool).add(dwelling["id"], listing_id, reason, every)
    if outcome == LIMIT_REACHED:
        print(_HOUSE_LIMIT)
        return 1
    watch = await WatchlistRepository(pool).get(dwelling["id"])
    house = f"house {dwelling['id']} ({fmt_address(dwelling)})"
    every_text = f"checked every {fmt_interval(watch['check_every'])}"
    if outcome in (ADDED, REACTIVATED):
        verb = "Watching" if outcome == ADDED else "Watching again"
        print(f"{verb} {house} via listing {listing_id}, {every_text}.")
    else:
        print(f"Already watching {house} via listing {watch['added_via_listing_id']}; "
              f"updated, {every_text}.")
    return 0


async def remove_watch(pool, listing_id: str) -> int:
    dwelling = await DwellingRepository(pool).for_listing(listing_id)
    if dwelling is None or not await WatchlistRepository(pool).deactivate(dwelling["id"]):
        print(f"Listing {listing_id} is not part of a watched house.")
        return 1
    print(f"Stopped watching house {dwelling['id']} ({fmt_address(dwelling)}). The entry is kept.")
    return 0


async def set_hot(pool, listing_id: str, until: Optional[datetime]) -> int:
    dwelling = await DwellingRepository(pool).for_listing(listing_id)
    outcome = NOT_WATCHED
    if dwelling is not None:
        outcome = await WatchlistRepository(pool).set_hot_until(dwelling["id"], until)
    if outcome == NOT_WATCHED:
        print(f"Listing {listing_id} is not part of a watched house.")
        return 1
    if outcome == LIMIT_REACHED:
        print(f"Refused: {MAX_HOT_HOUSES} houses are already in a hot window, the most allowed. "
              "Clear one with `hot <listing_id> off` first.")
        return 1
    if until is None:
        print(f"House {dwelling['id']} is back on its own interval.")
    else:
        print(f"House {dwelling['id']} is checked every {fmt_interval(HOT_CHECK_EVERY)} until {fmt_time(until)}.")
    return 0


async def list_watches(pool, include_inactive: bool = False) -> int:
    watches = await WatchlistRepository(pool).list(include_inactive)
    if not watches:
        print("No houses are being watched.")
        return 0

    now = datetime.now(LONDON)
    print()
    for w in watches:
        if not w["active"]:
            when = f"inactive since {fmt_time(w['deactivated_at'])}"
        elif w["hot_until"] and w["hot_until"] > now:
            when = f"hourly until {fmt_time(w['hot_until'])}, then every {fmt_interval(w['check_every'])}"
        else:
            when = f"every {fmt_interval(w['check_every'])}"
        print(f"House {w['dwelling_id']}  {fmt_address(w)}  ({when})")
        if w["reason"]:
            print(f"  Reason: {w['reason']}")
        print(f"  Added via {w['added_via_listing_id']} on {fmt_time(w['added_at'])}; "
              f"{w['live_listings'] or 0} live listing(s)")
        for listing in w["listings"]:
            status = listing.get("status") or ("available" if listing.get("live") else "-")
            agent = listing.get("agent") or "(agent not recorded yet)"
            print(f"    {listing['listing_id']:<11} {agent:<40.40} {fmt_price(listing.get('price')):>10}  {status}")
        print()
    active = sum(1 for w in watches if w["active"])
    print(f"Total: {active} active watch(es)" + (f", {len(watches) - active} inactive" if include_inactive else ""))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True)

    add = sub.add_parser("add", help="watch the house a listing belongs to")
    add.add_argument("listing_id")
    add.add_argument("--reason", help="free-text reason, shown in the list and alerts")
    add.add_argument("--every", help="check interval, for example 8h (default) or 4h")

    rm = sub.add_parser("rm", help="stop watching a house (the entry is kept)")
    rm.add_argument("listing_id")

    ls = sub.add_parser("list", help="show watched houses with their listings")
    ls.add_argument("--all", action="store_true", help="include inactive watches")

    hot = sub.add_parser("hot", help="check a house hourly until a given time")
    hot.add_argument("listing_id")
    hot.add_argument("until", help="2026-12-03, 2026-12-02T18:00, 48h, or off")
    return parser


async def run(args) -> int:
    pool = await asyncpg.create_pool(**DB_CONFIG, min_size=1, max_size=2)
    try:
        if args.command == "list":
            return await list_watches(pool, args.all)
        listing_id = parse_listing_id(args.listing_id)
        if args.command == "add":
            return await add_watch(pool, listing_id, args.reason, parse_check_every(args.every))
        if args.command == "rm":
            return await remove_watch(pool, listing_id)
        return await set_hot(pool, listing_id, parse_until(args.until))
    finally:
        await pool.close()


def main() -> int:
    from utils.logging_config import setup_logging
    # Keep the terminal output to this tool's own lines and real warnings.
    os.environ["LOG_LEVEL"] = "WARNING"
    setup_logging()

    args = build_parser().parse_args()
    try:
        return asyncio.run(run(args))
    except UsageError as e:
        print(f"Error: {e}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
