"""
Neighbours (FR-4.13): two houses marked by hand as different houses next
to each other.

The mark is the listing_matches row of the pair the person named, with
status 'neighbour'. It holds between the two houses, so a house that
later gets another listing still has its neighbour, and no match through
other listings merges them (DwellingRepository._merge_listings). Like a
rejected pair, the pair itself is never matched again: the matchers
leave a row that is not active as it is.

Each house shows the other as a comparable: the neighbour's listings
with their price and status, as v_dwelling_latest lists them (live
first, then the cheapest), in the house view of manage_dwellings.py, on
the email card and in the match push.
"""
import json
from typing import Dict, List, Sequence

import asyncpg

NEIGHBOUR = "neighbour"

# Pairs of houses marked as neighbours, both ways round. A mark between
# two listings of one house (merged later by hand) is left out.
_PAIRS = """
    WITH marks AS (
        SELECT la.dwelling_id AS a, lb.dwelling_id AS b
        FROM listing_matches m
        JOIN listings la ON la.listing_id = m.listing_id_a
        JOIN listings lb ON lb.listing_id = m.listing_id_b
        WHERE m.status = 'neighbour'
          AND la.dwelling_id <> lb.dwelling_id
    ),
    pairs AS (
        SELECT a AS dwelling_id, b AS neighbour_id FROM marks
        UNION
        SELECT b, a FROM marks
    )
"""

_NEIGHBOUR_COLUMNS = """
           p.neighbour_id AS dwelling_id,
           dv.paon, dv.saon, dv.street, dv.postcode,
           dv.listings
"""

# The neighbours of the houses of the listings in $1 (text[]).
NEIGHBOURS_OF_LISTINGS_SQL = _PAIRS + f"""
    SELECT l.listing_id AS of_key, {_NEIGHBOUR_COLUMNS}
    FROM listings l
    JOIN pairs p              ON p.dwelling_id = l.dwelling_id
    JOIN v_dwelling_latest dv ON dv.dwelling_id = p.neighbour_id
    WHERE l.listing_id = ANY($1::text[])
    ORDER BY l.listing_id, p.neighbour_id
"""

# The neighbours of the houses in $1 (bigint[]).
NEIGHBOURS_OF_DWELLINGS_SQL = _PAIRS + f"""
    SELECT p.dwelling_id AS of_key, {_NEIGHBOUR_COLUMNS}
    FROM pairs p
    JOIN v_dwelling_latest dv ON dv.dwelling_id = p.neighbour_id
    WHERE p.dwelling_id = ANY($1::bigint[])
    ORDER BY p.dwelling_id, p.neighbour_id
"""


def _grouped(rows) -> Dict:
    result: Dict = {}
    for row in rows:
        house = dict(row)
        key = house.pop("of_key")
        listings = house["listings"]
        house["listings"] = (json.loads(listings) if isinstance(listings, str) else listings) or []
        result.setdefault(key, []).append(house)
    return result


async def neighbours_of_listings(conn: asyncpg.Connection, listing_ids: Sequence[str]) -> Dict[str, List[Dict]]:
    """{listing_id: [neighbour house, ...]} for listings whose house has
    neighbours. A neighbour house is a dict with dwelling_id, paon, saon,
    street, postcode and listings, each listing with listing_id, agent,
    branch_id, status, price, live and is_auction."""
    if not listing_ids:
        return {}
    return _grouped(await conn.fetch(NEIGHBOURS_OF_LISTINGS_SQL, list(listing_ids)))


async def neighbours_of_dwellings(conn: asyncpg.Connection, dwelling_ids: Sequence[int]) -> Dict[int, List[Dict]]:
    """{dwelling_id: [neighbour house, ...]}, as neighbours_of_listings()."""
    if not dwelling_ids:
        return {}
    return _grouped(await conn.fetch(NEIGHBOURS_OF_DWELLINGS_SQL, list(dwelling_ids)))
