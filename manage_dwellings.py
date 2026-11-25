"""
Dwelling Management CLI (FR-8.3, FR-8.9, FR-4.8, FR-4.13)

A dwelling is the house; each listing is one agent's advert of it. Any
listing ID of the house, or its Rightmove URL, addresses the dwelling.

Usage:
    python manage_dwellings.py show <listing_id>
    python manage_dwellings.py set <listing_id> [--number 14] [--flat "Flat 2"] [--street "Tyle Road"]
                                   [--postcode "RG30 4TF"] [--uprn 310012345] [--notes TEXT] [--source VIEWING]
    python manage_dwellings.py confirm <listing_id> <other_listing_id> [--force]
    python manage_dwellings.py reject <listing_id> <other_listing_id>
    python manage_dwellings.py neighbours <listing_id> <other_listing_id>
    python manage_dwellings.py possible
    python manage_dwellings.py verdict <listing_id> [REJECT [--reason TEXT] | --clear]

set       --source says where an address detail came from: VIEWING, PHOTO,
          EPC, LAND_REGISTRY or OTHER. It is required with any address
          detail and not needed for --notes alone. "-" clears a field.
confirm   the two listings are one house: stores a MANUAL match and merges
          their dwellings. Refused when both have different house numbers,
          unless --force.
reject    they are different houses: the pair is never matched again, and
          a dwelling that holds both is split back.
neighbours  they are different houses next to each other: as reject, and
          besides no match merges the two houses, and each house shows the
          other's listings with their price and status, as a comparable.
          confirm on the same pair lifts the mark.
possible  possible matches waiting for confirm or reject.
verdict   a judgement on the house, shown on every listing of it, including
          one matched to it later (FR-8.12 to FR-8.15). REJECT leaves the
          house out of the daily email. Without a verdict, shows the
          house's verdict; --clear removes it.
"""
import argparse
import asyncio
import json
import os
import sys
from typing import Optional

import asyncpg

from db.config import DB_CONFIG
from db.repositories.dwellings import ADDRESS_SOURCES, DwellingRepository, HouseNumbersDiffer, MarkedNeighbours
from db.repositories.matches import MatchRepository
from db.repositories.neighbours import neighbours_of_dwellings
from db.repositories.photos import share_text
from db.repositories.relations import DUPLICATE_LISTING, POSSIBLE_MATCH, RELISTED, relations_for
from db.repositories.verdicts import CHANGED, CLEARED, NO_DWELLING, VERDICTS, VerdictRepository
from db.repositories.watchlist import WatchlistRepository
from manage_watchlist import UsageError, fmt_interval, fmt_price, fmt_time, parse_listing_id

_RELATION_LABELS = {
    DUPLICATE_LISTING: "duplicate listing",
    RELISTED: "relisted",
    POSSIBLE_MATCH: "possible match",
}

_FIELD_OPTIONS = {
    "number": "paon", "flat": "saon", "street": "street",
    "postcode": "postcode", "uprn": "uprn", "notes": "notes",
}


def fmt_dwelling(d: dict) -> str:
    parts = [p for p in (d.get("saon"), " ".join(x for x in (d.get("paon"), d.get("street")) if x),
                         d.get("postcode")) if p]
    return ", ".join(parts) or "(no address)"


async def _dwelling_or_fail(pool, listing_id: str) -> Optional[dict]:
    dwelling = await DwellingRepository(pool).for_listing(listing_id)
    if dwelling is None:
        print(f"Listing {listing_id} has no dwelling yet: it gets one at its first live scrape.")
    return dwelling


async def show(pool, listing_id: str) -> int:
    found = await _dwelling_or_fail(pool, listing_id)
    if found is None:
        return 1
    dwellings = DwellingRepository(pool)
    d = await dwellings.get(found["id"])
    members = await dwellings.members(d["id"])
    ids = [m["listing_id"] for m in members]
    async with pool.acquire() as conn:
        relations = await relations_for(conn, ids)
        neighbours = (await neighbours_of_dwellings(conn, [d["id"]])).get(d["id"], [])
    matches = await MatchRepository(pool).for_listings(ids)
    watch = await WatchlistRepository(pool).get(d["id"])
    verdict = await VerdictRepository(pool).for_listing(listing_id)

    source = f"  (number from {d['address_source']})" if d.get("paon") and d.get("address_source") else ""
    print(f"\nHouse {d['id']}: {fmt_dwelling(d)}{source}")
    if d.get("uprn"):
        print(f"  UPRN: {d['uprn']}")
    if d.get("notes"):
        print(f"  Notes: {d['notes']}")
    if verdict:
        print(f"  {fmt_verdict(verdict)}")
    if watch and watch["active"]:
        hot = f", hourly until {fmt_time(watch['hot_until'])}" if watch.get("hot_until") else ""
        reason = f". Reason: {watch['reason']}" if watch.get("reason") else ""
        print(f"  Watched since {fmt_time(watch['added_at'])}, every {fmt_interval(watch['check_every'])}{hot}{reason}")

    print("  Listings:")
    for m in members:
        status = (m["status"] or "available") if m["live"] else "off the market"
        tags = ", ".join((["auction"] if m.get("is_auction") else [])
                         + [_RELATION_LABELS[r] for r in relations.get(m["listing_id"], [])])
        print(f"    {m['listing_id']:<11} {(m['agent'] or '(agent not recorded)'):<32.32} "
              f"{fmt_price(m['price']):>10}  {status:<14} first seen {fmt_time(m['first_seen'])}"
              + (f"   {tags}" if tags else ""))

    if neighbours:
        print("  Neighbours, marked by hand:")
        for house in neighbours:
            print(f"    House {house['dwelling_id']}: {fmt_dwelling(house)}")
            for x in house["listings"]:
                print(f"      {x['listing_id']:<11} {(x.get('agent') or '(agent not recorded)'):<32.32} "
                      f"{fmt_price(x.get('price')):>10}  {_status_text(x)}")

    if matches:
        print("  Matches:")
        for m in matches:
            sign = "=" if m["confidence"] == "MATCH" else "~"
            photos = f" ({share_text(m['photo_matches'], m.get('photos_compared'))})" if m.get("photo_matches") else ""
            print(f"    {m['listing_id_a']} {sign} {m['listing_id_b']}   {m['confidence']} by {m['match_basis']}{photos}, "
                  f"{m['status']} since {fmt_time(m['updated_at'])}")
    print()
    return 0


def _status_text(listing: dict) -> str:
    """A listing's status as the house view shows it."""
    if not listing.get("live", True):
        return "off the market"
    return (listing.get("status") or "available") + (", auction" if listing.get("is_auction") else "")


async def set_details(pool, listing_id: str, source: Optional[str], values: dict) -> int:
    found = await _dwelling_or_fail(pool, listing_id)
    if found is None:
        return 1
    details = {_FIELD_OPTIONS[k]: (None if v == "-" else v) for k, v in values.items() if v is not None}
    try:
        d = await DwellingRepository(pool).set_details(found["id"], source=source, **details)
    except ValueError as e:
        raise UsageError(str(e)) from None
    print(f"House {d['id']}: {fmt_dwelling(d)}" + (f"  (number from {d['address_source']})" if d.get("paon") else ""))
    return 0


async def confirm(pool, listing_a: str, listing_b: str, force: bool) -> int:
    if listing_a == listing_b:
        raise UsageError("Give two different listings")
    try:
        survivor = await DwellingRepository(pool).confirm(listing_a, listing_b, allow_different_numbers=force)
    except HouseNumbersDiffer as e:
        print(f"Refused: {e}. If they really are one house, run again with --force.")
        return 1
    except MarkedNeighbours as e:
        a, b = e.pair
        print(f"Refused: {e}. If they really are one house, confirm {a} {b} first: that lifts the mark.")
        return 1
    if survivor is None:
        print("Refused: both listings need a dwelling; a listing gets one at its first live scrape.")
        return 1
    print(f"Listings {listing_a} and {listing_b} are one house now: house {survivor}.")
    return 0


async def reject(pool, listing_a: str, listing_b: str) -> int:
    if listing_a == listing_b:
        raise UsageError("Give two different listings")
    result = await DwellingRepository(pool).reject(listing_a, listing_b)
    houses = result["dwelling_ids"]
    if len(houses) == 2 and houses[0] != houses[1]:
        print(f"Rejected: {min(listing_a, listing_b)} is in house {houses[0]}, "
              f"{max(listing_a, listing_b)} in house {houses[1]}. They will not be matched again.")
    else:
        print("Rejected: they will not be matched again.")
    return 0


async def neighbours(pool, listing_a: str, listing_b: str) -> int:
    if listing_a == listing_b:
        raise UsageError("Give two different listings")
    result = await DwellingRepository(pool).mark_neighbours(listing_a, listing_b)
    houses = result["dwelling_ids"]
    a, b = sorted((listing_a, listing_b))
    where = (f"{a} is in house {houses[0]}, {b} in house {houses[1]}. "
             if len(houses) == 2 and houses[0] != houses[1] else "")
    print(f"Marked as neighbours: {where}They will not be matched again, no match merges their houses, "
          f"and each house shows the other as a comparable.")
    return 0


async def possible(pool) -> int:
    rows = await MatchRepository(pool).possible()
    if not rows:
        print("No possible matches are waiting.")
        return 0
    print()
    for row in rows:
        basis = row["match_basis"].lower().replace("_", " ")
        if row["match_basis"] == "PHOTO_HASH" and row.get("photo_matches"):
            basis += f": {share_text(row['photo_matches'], row.get('photos_compared'))}"
        print(f"{row['listing_id_a']} ~ {row['listing_id_b']}   by {basis}, found {fmt_time(row['detected_at'])}")
        for listing_id, side in ((row["listing_id_a"], row["a"]), (row["listing_id_b"], row["b"])):
            side = side if isinstance(side, dict) else json.loads(side)
            print(f"    {listing_id:<11} {(side.get('building') or '-'):<28.28} {side.get('bedrooms') or '?'} bed  "
                  f"{fmt_price(side.get('price')):>10}  {(side.get('status') or 'available'):<14} "
                  f"{side.get('agent') or '(agent not recorded)'} (house {side.get('dwelling_id')})")
    print(f"\nTotal: {len(rows)}. Decide with: confirm <id> <id>, reject <id> <id>, or neighbours <id> <id>")
    return 0


def fmt_verdict(v: dict) -> str:
    reason = f". Reason: {v['reason']}" if v.get("reason") else ""
    return f"Verdict: {v['verdict']}, given on {v['given_on_listing_id']} {fmt_time(v['updated_at'])}{reason}"


async def verdict(pool, listing_id: str, value: Optional[str], reason: Optional[str], clear: bool) -> int:
    repo = VerdictRepository(pool)
    if clear:
        outcome = await repo.clear(listing_id)
        if outcome == NO_DWELLING:
            await _dwelling_or_fail(pool, listing_id)
            return 1
        print("Verdict removed." if outcome == CLEARED else "The house has no verdict.")
        return 0
    if value is None:
        if reason is not None:
            raise UsageError("--reason goes with a verdict: verdict <listing_id> REJECT --reason TEXT")
        current = await repo.for_listing(listing_id)
        if current is None:
            if await _dwelling_or_fail(pool, listing_id) is None:
                return 1
            print("The house has no verdict.")
        else:
            print(fmt_verdict(current))
        return 0

    found = await _dwelling_or_fail(pool, listing_id)
    if found is None:
        return 1
    outcome = await repo.set(listing_id, value, reason)
    if outcome == NO_DWELLING:
        return 1
    print(f"House {found['id']}: {value}" + (" (replaces the earlier verdict)" if outcome == CHANGED else "") + ".")
    if value == "REJECT":
        print("Its listings are left out of the daily email, including any listing matched to it later.")
        watch = await WatchlistRepository(pool).get(found["id"])
        if watch and watch["active"]:
            print("The house is still watched: pushes go on until you run manage_watchlist.py rm.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    s = sub.add_parser("show", help="the house with its listings and matches")
    s.add_argument("listing_id")

    st = sub.add_parser("set", help="set the house number, address details or notes")
    st.add_argument("listing_id")
    st.add_argument("--number", help="house number or name (PAON)")
    st.add_argument("--flat", help="flat or unit (SAON)")
    st.add_argument("--street")
    st.add_argument("--postcode")
    st.add_argument("--uprn")
    st.add_argument("--notes")
    st.add_argument("--source", type=str.upper, choices=ADDRESS_SOURCES,
                    help="where the address detail came from")

    c = sub.add_parser("confirm", help="the two listings are one house")
    c.add_argument("listing_id")
    c.add_argument("other_listing_id")
    c.add_argument("--force", action="store_true", help="merge even if the house numbers differ")

    r = sub.add_parser("reject", help="the two listings are different houses")
    r.add_argument("listing_id")
    r.add_argument("other_listing_id")

    n = sub.add_parser("neighbours", help="the two listings are different houses next to each other")
    n.add_argument("listing_id")
    n.add_argument("other_listing_id")

    sub.add_parser("possible", help="possible matches waiting for a decision")

    v = sub.add_parser("verdict", help="show, set or clear the verdict on the house")
    v.add_argument("listing_id")
    v.add_argument("verdict", nargs="?", type=str.upper, choices=VERDICTS)
    v.add_argument("--reason")
    v.add_argument("--clear", action="store_true", help="remove the verdict")
    return parser


async def run(args) -> int:
    pool = await asyncpg.create_pool(**DB_CONFIG, min_size=1, max_size=2)
    try:
        if args.command == "possible":
            return await possible(pool)
        listing_id = parse_listing_id(args.listing_id)
        if args.command == "show":
            return await show(pool, listing_id)
        if args.command == "verdict":
            if args.clear and (args.verdict or args.reason):
                raise UsageError("--clear takes no verdict or reason")
            return await verdict(pool, listing_id, args.verdict, args.reason, args.clear)
        if args.command == "set":
            values = {k: getattr(args, k) for k in _FIELD_OPTIONS}
            if all(v is None for v in values.values()):
                raise UsageError("Nothing to set: give --number, --flat, --street, --postcode, --uprn or --notes")
            return await set_details(pool, listing_id, args.source, values)
        other = parse_listing_id(args.other_listing_id)
        if args.command == "confirm":
            return await confirm(pool, listing_id, other, args.force)
        if args.command == "neighbours":
            return await neighbours(pool, listing_id, other)
        return await reject(pool, listing_id, other)
    finally:
        await pool.close()


def main() -> int:
    from utils.logging_config import setup_logging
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
