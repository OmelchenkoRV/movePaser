"""
Relist, duplicate listing and possible match: derived from a dwelling's
listings, never stored (FR-4.9, FR-4.11, FR-4.12).

For a listing L in a dwelling:

- duplicate listing: another listing of the house is live and comes from
  a different agent (or one whose agent is not known);
- relisted: another listing of the house went off the market before L
  was first seen, unless that one looks like a completed sale: Sold STC,
  Under Offer or Reserved, then off the market at least 45 days later.
  A sold house coming back is a new sale, not a relist (FR-4.11);
- possible match: an active POSSIBLE match with a listing of another
  house.
"""
from datetime import timedelta
from typing import Dict, List, Sequence, Tuple

import asyncpg

SALE_AGREED = {"SOLD STC", "UNDER OFFER", "RESERVED"}
OFF_THE_MARKET = "OFF THE MARKET"
COMPLETED_SALE_AFTER = timedelta(days=45)

DUPLICATE_LISTING = "duplicate_listing"
RELISTED = "relisted"
POSSIBLE_MATCH = "possible_match"

# Every listing of the dwellings of $1 (text[]), with its agent and its
# status history, oldest first.
_MEMBERS_SQL = """
    SELECT l.listing_id, l.dwelling_id, l.agent_id,
           COALESCE(array_agg(s.created_at ORDER BY s.created_at)
                    FILTER (WHERE s.id IS NOT NULL), '{}') AS times,
           COALESCE(array_agg(UPPER(COALESCE(st.name, '')) ORDER BY s.created_at)
                    FILTER (WHERE s.id IS NOT NULL), '{}') AS statuses
    FROM listings l
    LEFT JOIN listing_snapshots s ON s.listing_id = l.listing_id
    LEFT JOIN statuses st         ON st.id = s.status_id
    WHERE l.dwelling_id IN (SELECT dwelling_id FROM listings WHERE listing_id = ANY($1::text[]))
    GROUP BY l.listing_id, l.dwelling_id, l.agent_id
"""

_POSSIBLE_SQL = """
    SELECT listing_id_a, listing_id_b FROM listing_matches
    WHERE status = 'active' AND confidence = 'POSSIBLE'
      AND (listing_id_a = ANY($1::text[]) OR listing_id_b = ANY($1::text[]))
"""


def completed_sale(history: Sequence[Tuple]) -> bool:
    """True when a listing ended as a sale: its last status before OFF THE
    MARKET was an agreed sale that held for at least 45 days. history is
    [(created_at, STATUS)], oldest first."""
    if not history or history[-1][1] != OFF_THE_MARKET:
        return False
    off_at = history[-1][0]
    start = None
    for created_at, status in reversed(history[:-1]):
        if status == OFF_THE_MARKET:
            continue
        if status not in SALE_AGREED:
            break
        start = created_at
    return start is not None and off_at - start >= COMPLETED_SALE_AFTER


def _summary(row) -> Dict:
    history = list(zip(row["times"], row["statuses"]))
    return {
        "listing_id": row["listing_id"],
        "dwelling_id": row["dwelling_id"],
        "agent_id": row["agent_id"],
        "first_seen": history[0][0] if history else None,
        "live": not history or history[-1][1] != OFF_THE_MARKET,
        "off_market_at": history[-1][0] if history and history[-1][1] == OFF_THE_MARKET else None,
        "completed_sale": completed_sale(history),
    }


def relations_of(listing: Dict, others: Sequence[Dict]) -> List[str]:
    """The relation badges of one listing, given the other listings of its
    house (summaries as built by _summary)."""
    badges = []
    for other in others:
        if listing["live"] and other["live"] and (listing["agent_id"] is None or other["agent_id"] is None
                              or other["agent_id"] != listing["agent_id"]):
            badges.append(DUPLICATE_LISTING)
            break
    for other in others:
        if (other["off_market_at"] is not None and listing["first_seen"] is not None
                and other["off_market_at"] <= listing["first_seen"] and not other["completed_sale"]):
            badges.append(RELISTED)
            break
    return badges


async def relations_for(conn: asyncpg.Connection, listing_ids: Sequence[str]) -> Dict[str, List[str]]:
    """{listing_id: [badge, ...]} for the given listings; listings with no
    relation are left out."""
    ids = sorted(set(listing_ids))
    if not ids:
        return {}
    members = [_summary(r) for r in await conn.fetch(_MEMBERS_SQL, ids)]
    by_dwelling: Dict[int, List[Dict]] = {}
    for member in members:
        by_dwelling.setdefault(member["dwelling_id"], []).append(member)

    result: Dict[str, List[str]] = {}
    for member in members:
        if member["listing_id"] not in ids:
            continue
        others = [m for m in by_dwelling[member["dwelling_id"]] if m["listing_id"] != member["listing_id"]]
        badges = relations_of(member, others)
        if badges:
            result[member["listing_id"]] = badges

    for row in await conn.fetch(_POSSIBLE_SQL, ids):
        for listing_id in (row["listing_id_a"], row["listing_id_b"]):
            if listing_id in ids and POSSIBLE_MATCH not in result.get(listing_id, []):
                result.setdefault(listing_id, []).append(POSSIBLE_MATCH)
    return result
