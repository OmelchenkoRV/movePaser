"""
What a watchlist push says (FR-5.3 to FR-5.6, NFR-13).

build_push() turns one new snapshot of a watched house, with the house's
other listings, into a title, a message, a priority, tags and a link:

    Watchlist: Tyle Road, guide £230,000 → £330,000 (+43.5%)

    Agent: Romans, Reading
    Status: available
    Reason: Auction 2 Dec, guide may be raised
    Other listings:
    - Davis Tate, Reading: £335,000, available
    Lowest live price: £330,000 (Romans, Reading)

The street is named but never the house number, and the message stays
under ntfy's 4,096-byte limit.

An auction listing is named as one wherever it appears (FR-3.9): a guide
price is often well below what the house sells for.

    Watchlist: Foxhays Road, guide £275,000 → £265,000 (-3.6%); auction

    Agent: First for Auctions, Nationwide
    Status: available
    Sale: by auction, buyer's fees may apply
"""
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

from db.repositories.matches import evidence_text
from utils.description_flags import DEFAULT_FLAGS, FlagPhrases

PRIORITY_HOT = 4        # FR-5.6, inside a hot window
PRIORITY_DEFAULT = 3

# ntfy turns a longer message into an attachment; keep a margin.
MAX_MESSAGE_BYTES = 3800

SALE_AGREED = {"SOLD STC", "UNDER OFFER", "RESERVED"}
OFF_THE_MARKET = "OFF THE MARKET"

_STATUS_LABELS = {
    "SOLD STC": "Sold STC",
    "UNDER OFFER": "Under Offer",
    "RESERVED": "Reserved",
    "OFF THE MARKET": "off the market",
}

# Rightmove's price qualifier (stored as the offer type), shortened for a
# title. Anything else is left out.
_QUALIFIERS = (
    ("guide", "guide"),
    ("offers in excess", "OIEO"),
    ("offers over", "offers over"),
    ("offers in region", "OIRO"),
    ("fixed", "fixed"),
    ("from", "from"),
)

# A leading house or flat number: "67", "14a", "12-14", "Flat 2", "Plot 5".
_NUMBER_PREFIX = re.compile(
    r"^(?:(?:flat|apartment|apt|unit|plot|house|no\.?)\s+)?[\d/]+[a-z]?(?:\s*-\s*\d+[a-z]?)?\b[\s,]*",
    re.IGNORECASE,
)
_UNIT_ONLY = re.compile(r"^(?:flat|apartment|apt|unit|plot)\b", re.IGNORECASE)


@dataclass
class PushMessage:
    title: str
    message: str
    priority: int
    tags: List[str] = field(default_factory=list)
    click: Optional[str] = None


def status_key(status: Optional[str]) -> str:
    """Upper-case status name; '' for available (no status)."""
    return (status or "").strip().upper()


def status_label(status: Optional[str]) -> str:
    key = status_key(status)
    return _STATUS_LABELS.get(key, status.strip() if status and status.strip() else "available")


def format_price(price: Optional[int]) -> str:
    return f"£{price:,}" if isinstance(price, int) else "no price"


def street_without_number(text: Optional[str]) -> Optional[str]:
    """The street of an address with any house or flat number removed
    (NFR-13): '67 Cumberland Road' -> 'Cumberland Road',
    'Flat 2, 10 High Street, Reading' -> 'High Street'."""
    if not text:
        return None
    for part in text.split(","):
        street = _NUMBER_PREFIX.sub("", part.strip()).strip()
        if street and re.search(r"[a-z]{3}", street, re.IGNORECASE) and not _UNIT_ONLY.match(street):
            return street
    return None


def place_name(event: Dict[str, Any]) -> str:
    return (
        street_without_number(event.get("street"))
        or street_without_number(event.get("display_address"))
        or f"listing {event['listing_id']}"
    )


def _qualifier(offer_type: Optional[str]) -> str:
    text = (offer_type or "").lower()
    for needle, short in _QUALIFIERS:
        if needle in text:
            return f"{short} "
    return ""


def _percent(old: int, new: int) -> str:
    change = (new - old) / old * 100
    return f"{change:+.1f}%"


def describe_change(event: Dict[str, Any], flags: FlagPhrases = DEFAULT_FLAGS) -> Tuple[str, List[str]]:
    """The change in a few words for the title, and its ntfy tags. flags
    are the run's flag phrases (FR-10.4)."""
    status = status_key(event.get("status"))
    price, previous_price = event.get("price"), event.get("previous_price")

    if not event.get("has_previous"):
        if status in SALE_AGREED:
            return f"new listing, {status_label(status)}", ["new"]
        return f"new listing at {format_price(price)}", ["new"]

    previous = status_key(event.get("previous_status"))
    if status == OFF_THE_MARKET and previous != OFF_THE_MARKET:
        return f"off the market (was {status_label(previous)})", ["no_entry"]

    parts, tags = [], []
    if status != previous:
        if previous in SALE_AGREED | {OFF_THE_MARKET} and status not in SALE_AGREED | {OFF_THE_MARKET}:
            parts.append("back on the market")
            tags.append("repeat")
        elif status in SALE_AGREED:
            parts.append(f"now {status_label(status)}")
            tags.append("handshake")
        else:
            parts.append(f"now {status_label(status)} (was {status_label(previous)})")
            tags.append("information_source")

    if isinstance(price, int) and isinstance(previous_price, int) and price != previous_price and previous_price:
        parts.append(
            f"{_qualifier(event.get('offer_type'))}{format_price(previous_price)} → "
            f"{format_price(price)} ({_percent(previous_price, price)})"
        )
        tags.append("chart_with_downwards_trend" if price < previous_price else "chart_with_upwards_trend")
    elif "back on the market" in parts and isinstance(price, int):
        parts[parts.index("back on the market")] = f"back on the market at {format_price(price)}"

    # FR-3.4: the price qualifier, as has_changes() sees it: only a change
    # to a known one counts.
    offer_type, previous_offer_type = event.get("offer_type"), event.get("previous_offer_type")
    if offer_type and offer_type != previous_offer_type and status != OFF_THE_MARKET:
        was = f" (was {previous_offer_type})" if previous_offer_type else ""
        parts.append(f"now {offer_type}{was}")
        tags.append("label")

    # FR-3.5, FR-3.6: a flag phrase in the description.
    if event.get("previous_description") is not None and event.get("description") is not None:
        appeared = flags.appeared(event["previous_description"], event["description"])
        gone = flags.gone(event["previous_description"], event["description"])
        if appeared:
            parts.append("description now says " + ", ".join(f"“{p}”" for p in appeared))
            tags.append("loudspeaker")
        elif gone:
            parts.append("description no longer says " + ", ".join(f"“{p}”" for p in gone))
            tags.append("memo")

    # FR-3.8, FR-3.9: the auction flag turned. Unknown before is a snapshot
    # from before the flag was read, not a turn.
    is_auction, was_auction = event.get("is_auction"), event.get("previous_is_auction")
    if is_auction is not None and was_auction is not None and is_auction != was_auction \
            and status != OFF_THE_MARKET:
        parts.append("now for sale by auction" if is_auction else "no longer for sale by auction")
        tags.append("hammer" if is_auction else "information_source")

    if not parts:
        return "listing updated", ["memo"]
    return ", ".join(parts), tags


def _other_listings(event: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [x for x in event.get("house_listings") or [] if x.get("listing_id") != event["listing_id"]]


def _agent(listing: Dict[str, Any]) -> str:
    return listing.get("agent") or "agent not known"


AUCTION_LINE = "Sale: by auction, buyer's fees may apply"


def _auction(listing: Dict[str, Any]) -> str:
    """FR-3.9: ', auction' after a listing that is sold by auction."""
    return ", auction" if listing.get("is_auction") else ""


def _listing_line(listing: Dict[str, Any]) -> str:
    if status_key(listing.get("status")) == OFF_THE_MARKET:
        return f"- {_agent(listing)}: off the market"
    return (f"- {_agent(listing)}: {format_price(listing.get('price'))}, "
            f"{status_label(listing.get('status'))}{_auction(listing)}")


def _comparable_line(listing: Dict[str, Any]) -> str:
    """FR-4.13: a neighbour's listing, with its last price even when it
    is off the market."""
    status = "off the market" if status_key(listing.get("status")) == OFF_THE_MARKET \
        else status_label(listing.get("status")) + _auction(listing)
    return f"- {_agent(listing)}: {format_price(listing.get('price'))}, {status}"


def lowest_live(house_listings: Sequence[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """FR-5.4: the live listing with the lowest asking price."""
    live = [x for x in house_listings if x.get("live") and isinstance(x.get("price"), int)]
    return min(live, key=lambda x: (x["price"], x.get("agent") or "")) if live else None


def sale_agreed_listing(house_listings: Sequence[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """FR-5.5: a live listing of the house with an agreed sale, if any."""
    for listing in house_listings:
        if listing.get("live") and status_key(listing.get("status")) in SALE_AGREED:
            return listing
    return None


def build_push(event: Dict[str, Any], flags: FlagPhrases = DEFAULT_FLAGS) -> PushMessage:
    """The push for one new snapshot of a watched house.

    event holds: listing_id, has_previous, price, previous_price, status,
    previous_status, offer_type, is_auction, previous_is_auction, street,
    display_address, agent, reason, hot, and house_listings (the house's
    listings from v_dwelling_latest: listing_id, agent, price, status,
    live, is_auction).
    """
    change, tags = describe_change(event, flags)
    house_listings = event.get("house_listings") or []
    agreed = sale_agreed_listing(house_listings)
    if event.get("is_auction") and "auction" not in change and status_key(event.get("status")) != OFF_THE_MARKET:
        change = f"{change}; auction"
    if agreed is not None and "under offer" not in change.lower() and status_key(
            event.get("status")) != OFF_THE_MARKET:
        change = f"{change}; house under offer"

    title = f"Watchlist: {place_name(event)}, {change}"

    status = status_key(event.get("status"))
    lines = [f"Agent: {event.get('agent') or 'not known'}"]
    if status == OFF_THE_MARKET and event.get("has_previous"):
        lines.append(f"Status: off the market (before removal: {status_label(event.get('previous_status'))})")
    else:
        lines.append(f"Status: {status_label(event.get('status'))}")
    if event.get("is_auction") and status != OFF_THE_MARKET:
        lines.append(AUCTION_LINE)
    if agreed is not None:
        lines.append(
            f"House under offer: {status_label(agreed.get('status'))} with {_agent(agreed)}"
        )
    if event.get("reason"):
        lines.append(f"Reason: {event['reason']}")

    others = _other_listings(event)
    if others:
        lines.append("Other listings:")
        lines.extend(_listing_line(x) for x in others)

    lowest = lowest_live(house_listings)
    if lowest is not None:
        lines.append(f"Lowest live price: {format_price(lowest['price'])} ({_agent(lowest)}{_auction(lowest)})")
    else:
        lines.append("No live listing")

    return PushMessage(
        title=title,
        message=_fit("\n".join(lines)),
        priority=PRIORITY_HOT if event.get("hot") else PRIORITY_DEFAULT,
        tags=["house", *tags],
        click=f"https://www.rightmove.co.uk/properties/{event['listing_id']}",
    )


def _fit(message: str, limit: int = MAX_MESSAGE_BYTES) -> str:
    """Cut whole lines from the end until the message fits in `limit`
    bytes, and say so."""
    if len(message.encode("utf-8")) <= limit:
        return message
    lines = message.split("\n")
    while lines and len(("\n".join(lines) + "\n…").encode("utf-8")) > limit:
        lines.pop()
    return "\n".join(lines) + "\n…"


_BASIS_TEXT = {
    "LOCATION": "same street, bedrooms and type, pins within about 35 m",
    "ADDRESS": "same house number, street and postcode",
    "PHOTO_HASH": "matching photos",
    "PHOTO_EMBEDDING": "photos alike by tier 2",
    "FLOORPLAN": "matching floorplans",
}


def other_side(event: Dict[str, Any]) -> Dict[str, Any]:
    """The listing a match brings to the watched house: the one outside
    it, or, when both are in it (a merge), the one seen later."""
    house_ids = {x.get("listing_id") for x in event.get("house_listings") or []}
    a, b = event["listing_a"], event["listing_b"]
    outside = [x for x in (a, b) if x["listing_id"] not in house_ids]
    if len(outside) == 1:
        return outside[0]
    return max((a, b), key=lambda x: (str(x.get("first_seen") or ""), x["listing_id"]))


def build_match_push(event: Dict[str, Any]) -> PushMessage:
    """FR-5.8: a new match, possible or confirmed, involving a watched
    house. event is a row of the match events query, with the house's
    neighbours (FR-4.13), each with its dwelling_id and listings."""
    other = other_side(event)
    possible = event["confidence"] == "POSSIBLE"
    who = f"{other.get('agent') or 'agent not known'}, {format_price(other.get('price'))}"
    change = f"possible second listing ({who})" if possible else f"another listing of the house ({who})"
    title = f"Watchlist: {place_name(event)}, {change}"

    basis = _BASIS_TEXT.get(event['match_basis'], event['match_basis'].lower())
    evidence = evidence_text(event)
    if event['match_basis'] in ("PHOTO_HASH", "PHOTO_EMBEDDING", "FLOORPLAN") and evidence:
        basis = evidence
    elif evidence:
        basis += f"; {evidence}"
    lines = [
        f"{'Possible match' if possible else 'Matched'}: {basis}",
        f"Other listing: {other.get('agent') or 'agent not known'}, {format_price(other.get('price'))}, "
        f"{status_label(other.get('status'))}{_auction(other)}",
    ]
    if event.get("reason"):
        lines.append(f"Reason: {event['reason']}")
    house = [x for x in event.get("house_listings") or [] if x.get("listing_id") != other["listing_id"]]
    if house:
        lines.append("Listings of the house:")
        lines.extend(_listing_line(x) for x in house)
    # The lowest live price across the house and the other listing.
    other_live = {**other, "live": status_key(other.get("status")) != OFF_THE_MARKET}
    lowest = lowest_live([*house, other_live])
    if lowest is not None:
        lines.append(f"Lowest live price: {format_price(lowest['price'])} ({_agent(lowest)}{_auction(lowest)})")
    neighbours = event.get("neighbours") or []
    if any(h.get("dwelling_id") == other.get("dwelling_id") for h in neighbours):
        lines.append("The other listing is of a house marked as a neighbour.")
    for house in neighbours:
        lines.append("Neighbour, as a comparable:")
        lines.extend(_comparable_line(x) for x in house.get("listings") or [])
    if possible:
        a, b = event["listing_id_a"], event["listing_id_b"]
        lines.append(f"Same house? manage_dwellings.py confirm {a} {b}, reject {a} {b}, or neighbours {a} {b}")

    return PushMessage(
        title=title,
        message=_fit("\n".join(lines)),
        priority=PRIORITY_HOT if event.get("hot") else PRIORITY_DEFAULT,
        tags=["house", "mag" if possible else "link"],
        click=f"https://www.rightmove.co.uk/properties/{other['listing_id']}",
    )


# ---------------------------------------------------------------------------
# Alerts about the watchlist check itself (FR-2.13, NFR-2)
# ---------------------------------------------------------------------------

_LONDON = ZoneInfo("Europe/London")


def build_check_failing_push(event: Dict[str, Any]) -> PushMessage:
    """FR-2.13: the light checks of one listing keep failing. event is a
    row of the failing checks query: listing_id, check_errors, street,
    display_address, agent, reason, hot."""
    errors = event.get("check_errors") or 0
    lines = [
        f"The last {errors} checks of this listing failed in a row.",
        "Its state is unchanged, and it is checked again on every run until a check works.",
        f"Agent: {event.get('agent') or 'not known'}",
    ]
    if event.get("reason"):
        lines.append(f"Reason: {event['reason']}")
    lines.append('The worker logs name each error: "Watchlist check failed" or "read no price or status".')
    return PushMessage(
        title=f"Watchlist: {place_name(event)}, checks failing",
        message=_fit("\n".join(lines)),
        priority=PRIORITY_HOT if event.get("hot") else PRIORITY_DEFAULT,
        tags=["warning"],
        click=f"https://www.rightmove.co.uk/properties/{event['listing_id']}",
    )


def build_backoff_push(event: Dict[str, Any]) -> PushMessage:
    """NFR-2: Rightmove refused a check, and the watchlist pauses. event
    holds until (UTC) and http_status, as parse_backoff_key() gives."""
    status = event.get("http_status")
    until = event["until"].astimezone(_LONDON)
    refused = f"HTTP {status}" if status else "a refusal"
    return PushMessage(
        title=f"Watchlist paused: Rightmove returned {refused}",
        message=(
            f"Watchlist checks stop until {until:%H:%M} on {until:%a %d %b} (London time). "
            "Nothing is retried before then. The daily scrape is not affected."
        ),
        priority=PRIORITY_HOT,
        tags=["warning", "no_entry_sign"],
    )
