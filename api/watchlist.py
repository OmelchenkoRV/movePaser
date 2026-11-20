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
(audit.py), and the house as GET lists it. The bodies are the models of
api/schemas.py, checked before they are sent.
"""
from datetime import datetime
from typing import Callable, Dict, Optional, Union

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import JSONResponse

from api.schemas import Changed, HotIn, House, IntervalIn, Malformed, Refused, Watchlist, WatchIn
from api.schemas import FirstSight as FirstSightOut
from api.types import ListingIdPath
from db import watchlist_commands as commands
from db.repositories.watchlist import (
    ADDED, LIMIT_REACHED, MAX_HOT_HOUSES, MAX_WATCHED_HOUSES, NOT_WATCHED, REACTIVATED,
    WatchlistRepository,
)

router = APIRouter(prefix="/watchlist", tags=["watchlist"])


def get_fetch() -> Callable:
    """The light fetch of a never-scraped listing; tests override it."""
    return commands.light_fetch


_STATUS = {
    ADDED: 201, REACTIVATED: 201,
    NOT_WATCHED: 404,
    LIMIT_REACHED: 409,
    commands.LISTING_NOT_FOUND: 422, commands.LISTING_REMOVED: 422, commands.NO_AGENT: 422,
    commands.FETCH_FAILED: 502,
}

# The refusals each route can answer with, for the OpenAPI schema. 422 is
# also FastAPI's own answer to a malformed request, which has its own
# shape; both are listed.
_NOT_WATCHED = {404: {"model": Refused, "description": "The listing is not part of a watched house"}}
_INVALID = {422: {"model": Union[Refused, Malformed],
                  "description": "Invalid input: a rule broken (outcome invalid) or a malformed request"}}


def _time(value: Optional[datetime]) -> Optional[datetime]:
    return value.astimezone(commands.LONDON) if value else None


def house_of(watch: Dict) -> House:
    """A house as the list query gives it."""
    hot_until = watch.get("hot_until")
    parts = [watch.get(k) for k in ("saon", "paon", "street", "postcode")]
    return House(
        dwelling_id=watch["dwelling_id"],
        address=", ".join(p for p in parts if p) or None,
        postcode=watch.get("postcode"),
        active=watch["active"],
        reason=watch["reason"],
        check_every=commands.fmt_interval(watch["check_every"]),
        hot_until=_time(hot_until),
        hot=bool(watch["active"] and hot_until and hot_until > datetime.now(commands.LONDON)),
        added_via_listing_id=watch["added_via_listing_id"],
        added_at=_time(watch["added_at"]),
        deactivated_at=_time(watch["deactivated_at"]),
        live_listings=watch.get("live_listings") or 0,
        listings=watch.get("listings") or [],
    )


async def _house(pool, dwelling_id: int) -> Optional[House]:
    for watch in await WatchlistRepository(pool).list(include_inactive=True):
        if watch["dwelling_id"] == dwelling_id:
            return house_of(watch)
    return None


def _refused(request: Request, outcome: str, detail: str, status: int) -> JSONResponse:
    """A refusal, checked against its model before it is sent."""
    request.state.result = outcome
    return JSONResponse(Refused(outcome=outcome, detail=detail).model_dump(), status_code=status)


async def _answer(request: Request, response: Response, result: commands.Result,
                  refusals: Dict[str, str]) -> Union[Changed, JSONResponse]:
    request.state.result = result.outcome
    if not result.ok:
        detail = refusals.get(result.outcome) or f"Listing {result.listing_id} is not part of a watched house."
        return _refused(request, result.outcome, detail, _STATUS.get(result.outcome, 409))
    response.status_code = _STATUS.get(result.outcome, 200)
    first = result.first_sight
    return Changed(
        outcome=result.outcome,
        listing_id=result.listing_id,
        house=await _house(request.app.state.pool, result.dwelling["id"]),
        first_sight=FirstSightOut(agent=first.agent, queued=first.queued) if first else None,
    )


async def _run(request: Request, response: Response, command, *args, refusals: Optional[Dict[str, str]] = None):
    try:
        result = await command(request.app.state.pool, *args)
    except commands.InvalidInput as e:
        return _refused(request, "invalid", str(e), 422)
    return await _answer(request, response, result, refusals or {})


def _parsed(request: Request, parse, text):
    """The parsed value, or the 422 answer to return instead."""
    try:
        return parse(text), None
    except commands.InvalidInput as e:
        return None, _refused(request, "invalid", str(e), 422)


@router.get("", response_model=Watchlist)
async def list_watches(request: Request, include_inactive: bool = Query(False, alias="all")):
    """The watched houses with their listings, agents, prices and statuses
    (FR-1.8); with all=true, the inactive ones too."""
    watches = await WatchlistRepository(request.app.state.pool).list(include_inactive=include_inactive)
    return Watchlist(houses=[house_of(w) for w in watches], active=sum(1 for w in watches if w["active"]))


@router.post("", response_model=Changed, status_code=201, responses={
    200: {"model": Changed, "description": "The house was already watched: its reason or interval was updated"},
    409: {"model": Refused, "description": "The house limit is reached (outcome limit_reached)"},
    **_INVALID,
    502: {"model": Refused, "description": "The page of a new listing could not be fetched (outcome fetch_failed)"},
})
async def add_watch(request: Request, response: Response, body: WatchIn, fetch: Callable = Depends(get_fetch)):
    """Watch the house a listing belongs to (FR-1.1, FR-1.3, FR-1.5): 201
    added or reactivated. On a house already watched, a reason or interval
    given replaces the stored one: 200 updated. A new listing that
    Rightmove has no page for, that its agent removed, or whose page
    names no agent is refused with 422."""
    every, refused = _parsed(request, commands.parse_check_every, body.every)
    if refused:
        return refused
    return await _run(request, response, commands.add, body.listing_id, body.reason, every, fetch, refusals={
        LIMIT_REACHED: f"{MAX_WATCHED_HOUSES} houses are already watched, the most allowed.",
        commands.FETCH_FAILED: f"Could not fetch listing {body.listing_id} from Rightmove.",
        commands.LISTING_NOT_FOUND: f"Listing {body.listing_id} was not found on Rightmove: "
                                    "the ID does not exist, or its page was taken down.",
        commands.LISTING_REMOVED: f"Listing {body.listing_id} has been removed from Rightmove, "
                                  "so its agent cannot be read.",
        commands.NO_AGENT: f"No agent found on the page of listing {body.listing_id}.",
    })


@router.patch("/{listing_id}", response_model=Changed, responses={**_NOT_WATCHED, **_INVALID})
async def set_interval(request: Request, response: Response, listing_id: ListingIdPath, body: IntervalIn):
    """Change the check interval of a watched house (FR-1.3)."""
    every, refused = _parsed(request, commands.parse_check_every, body.every)
    if refused:
        return refused
    return await _run(request, response, commands.set_interval, listing_id, every)


@router.put("/{listing_id}/hot", response_model=Changed, responses={
    **_NOT_WATCHED,
    409: {"model": Refused, "description": "The hot-house limit is reached (outcome limit_reached)"},
    **_INVALID,
})
async def set_hot(request: Request, response: Response, listing_id: ListingIdPath, body: HotIn):
    """Check a watched house hourly until the given time (FR-1.4)."""
    until, refused = _parsed(request, commands.parse_until, body.until)
    if refused:
        return refused
    return await _run(request, response, commands.set_hot, listing_id, until, refusals={
        LIMIT_REACHED: f"{MAX_HOT_HOUSES} houses are already in a hot window, the most allowed.",
    })


@router.delete("/{listing_id}/hot", response_model=Changed, responses={**_NOT_WATCHED, **_INVALID})
async def clear_hot(request: Request, response: Response, listing_id: ListingIdPath):
    """Put a watched house back on its own interval (FR-1.4)."""
    return await _run(request, response, commands.set_hot, listing_id, None)


@router.delete("/{listing_id}", response_model=Changed, responses={**_NOT_WATCHED, **_INVALID})
async def remove_watch(request: Request, response: Response, listing_id: ListingIdPath):
    """Stop watching a house; the entry is kept (FR-1.2)."""
    return await _run(request, response, commands.remove, listing_id)
