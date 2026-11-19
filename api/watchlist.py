"""
Watchlist routes (FR-10.2), over the same commands as manage_watchlist.py
(db/watchlist_commands.py), so they follow the rules of FR-1 exactly as
the CLI does. Every route needs the token (app.py).

    GET    /api/watchlist[?all=true]          the watched houses with their listings
    POST   /api/watchlist                     {"listing_id", "reason"?, "every"?}   watch a house
    PATCH  /api/watchlist/{listing_id}        {"every"}     change its interval
    PUT    /api/watchlist/{listing_id}/hot    {"until"}     check it hourly until then
    DELETE /api/watchlist/{listing_id}/hot                  clear the hot window
    DELETE /api/watchlist/{listing_id}                      stop watching; the entry is kept

A house is named by any of its listing IDs, digits only. Intervals and
times take the CLI's forms: every "8h", "2d" (at least 1h); until
"2026-12-03" (the start of that day, London time), "2026-12-02T18:00",
"48h" or "off".

    201  a house is watched (again)            200  any other change
    404  the listing is not part of a watched house
    409  the house limit or the hot-house limit is reached (NFR-1)
    422  invalid input, or a new listing that Rightmove has no page for,
         that its agent removed, or whose page names no agent
    502  the light fetch of a new listing failed (FR-1.5)

Each answer carries the command's outcome, which the write log records
(audit.py), and the house as GET lists it. Times are London time.
"""
from datetime import datetime
from typing import Callable, Dict, Optional

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from api.types import ListingId, ListingIdPath
from db import watchlist_commands as commands
from db.repositories.watchlist import (
    ADDED, LIMIT_REACHED, MAX_HOT_HOUSES, MAX_WATCHED_HOUSES, NOT_WATCHED, REACTIVATED,
    WatchlistRepository,
)

router = APIRouter(prefix="/watchlist", tags=["watchlist"])


def get_fetch() -> Callable:
    """The light fetch of a never-scraped listing; tests override it."""
    return commands.light_fetch


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class WatchIn(_Body):
    listing_id: ListingId
    reason: Optional[str] = Field(None, max_length=2000)
    every: Optional[str] = Field(None, max_length=40, examples=["8h"])


class IntervalIn(_Body):
    every: str = Field(max_length=40, examples=["4h"])


class HotIn(_Body):
    until: str = Field(max_length=40, examples=["2026-12-03", "2026-12-02T18:00", "48h"])


_STATUS = {
    ADDED: 201, REACTIVATED: 201,
    NOT_WATCHED: 404,
    LIMIT_REACHED: 409,
    commands.LISTING_NOT_FOUND: 422, commands.LISTING_REMOVED: 422, commands.NO_AGENT: 422,
    commands.FETCH_FAILED: 502,
}


def _time(value: Optional[datetime]) -> Optional[str]:
    return value.astimezone(commands.LONDON).isoformat() if value else None


def house_json(watch: Dict) -> Dict:
    """A house as the list query gives it, as JSON."""
    hot_until = watch.get("hot_until")
    parts = [watch.get(k) for k in ("saon", "paon", "street", "postcode")]
    return {
        "dwelling_id": watch["dwelling_id"],
        "address": ", ".join(p for p in parts if p) or None,
        "postcode": watch.get("postcode"),
        "active": watch["active"],
        "reason": watch["reason"],
        "check_every": commands.fmt_interval(watch["check_every"]),
        "hot_until": _time(hot_until),
        "hot": bool(watch["active"] and hot_until and hot_until > datetime.now(commands.LONDON)),
        "added_via_listing_id": watch["added_via_listing_id"],
        "added_at": _time(watch["added_at"]),
        "deactivated_at": _time(watch["deactivated_at"]),
        "live_listings": watch.get("live_listings") or 0,
        "listings": watch.get("listings") or [],
    }


async def _house(pool, dwelling_id: int) -> Optional[Dict]:
    for watch in await WatchlistRepository(pool).list(include_inactive=True):
        if watch["dwelling_id"] == dwelling_id:
            return house_json(watch)
    return None


def _refused(request: Request, outcome: str, detail: str, status: int) -> JSONResponse:
    request.state.result = outcome
    return JSONResponse({"outcome": outcome, "detail": detail}, status_code=status)


async def _answer(request: Request, result: commands.Result, refusals: Dict[str, str]) -> JSONResponse:
    request.state.result = result.outcome
    if not result.ok:
        detail = refusals.get(result.outcome) or f"Listing {result.listing_id} is not part of a watched house."
        return _refused(request, result.outcome, detail, _STATUS.get(result.outcome, 409))
    body = {
        "outcome": result.outcome,
        "listing_id": result.listing_id,
        "house": await _house(request.app.state.pool, result.dwelling["id"]),
    }
    if result.first_sight is not None:
        body["first_sight"] = {"agent": result.first_sight.agent, "queued": result.first_sight.queued}
    return JSONResponse(body, status_code=_STATUS.get(result.outcome, 200))


async def _run(request: Request, command, *args, refusals: Optional[Dict[str, str]] = None):
    try:
        result = await command(request.app.state.pool, *args)
    except commands.InvalidInput as e:
        return _refused(request, "invalid", str(e), 422)
    return await _answer(request, result, refusals or {})


def _parsed(request: Request, parse, text):
    """The parsed value, or the 422 answer to return instead."""
    try:
        return parse(text), None
    except commands.InvalidInput as e:
        return None, _refused(request, "invalid", str(e), 422)


@router.get("")
async def list_watches(request: Request, include_inactive: bool = Query(False, alias="all")):
    """The watched houses with their listings, agents, prices and statuses
    (FR-1.8); with all=true, the inactive ones too."""
    watches = await WatchlistRepository(request.app.state.pool).list(include_inactive=include_inactive)
    return {"houses": [house_json(w) for w in watches], "active": sum(1 for w in watches if w["active"])}


@router.post("")
async def add_watch(request: Request, body: WatchIn, fetch: Callable = Depends(get_fetch)):
    """Watch the house a listing belongs to (FR-1.1, FR-1.3, FR-1.5). On a
    house already watched, a reason or interval given replaces the stored
    one."""
    every, refused = _parsed(request, commands.parse_check_every, body.every)
    if refused:
        return refused
    return await _run(request, commands.add, body.listing_id, body.reason, every, fetch, refusals={
        LIMIT_REACHED: f"{MAX_WATCHED_HOUSES} houses are already watched, the most allowed.",
        commands.FETCH_FAILED: f"Could not fetch listing {body.listing_id} from Rightmove.",
        commands.LISTING_NOT_FOUND: f"Listing {body.listing_id} was not found on Rightmove: "
                                    "the ID does not exist, or its page was taken down.",
        commands.LISTING_REMOVED: f"Listing {body.listing_id} has been removed from Rightmove, "
                                  "so its agent cannot be read.",
        commands.NO_AGENT: f"No agent found on the page of listing {body.listing_id}.",
    })


@router.patch("/{listing_id}")
async def set_interval(request: Request, listing_id: ListingIdPath, body: IntervalIn):
    """Change the check interval of a watched house (FR-1.3)."""
    every, refused = _parsed(request, commands.parse_check_every, body.every)
    if refused:
        return refused
    return await _run(request, commands.set_interval, listing_id, every)


@router.put("/{listing_id}/hot")
async def set_hot(request: Request, listing_id: ListingIdPath, body: HotIn):
    """Check a watched house hourly until the given time (FR-1.4)."""
    until, refused = _parsed(request, commands.parse_until, body.until)
    if refused:
        return refused
    return await _run(request, commands.set_hot, listing_id, until, refusals={
        LIMIT_REACHED: f"{MAX_HOT_HOUSES} houses are already in a hot window, the most allowed.",
    })


@router.delete("/{listing_id}/hot")
async def clear_hot(request: Request, listing_id: ListingIdPath):
    """Put a watched house back on its own interval (FR-1.4)."""
    return await _run(request, commands.set_hot, listing_id, None)


@router.delete("/{listing_id}")
async def remove_watch(request: Request, listing_id: ListingIdPath):
    """Stop watching a house; the entry is kept (FR-1.2)."""
    return await _run(request, commands.remove, listing_id)
