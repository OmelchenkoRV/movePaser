"""
Dwellings: one row per house (FR-8). A dwelling is reached through any
of its listings.

Membership changes here, one at a time under an advisory lock:

- merge (FR-4.7, FR-8.4, FR-1.6): a MATCH moves the listings of the newer
  dwelling to the older one, which keeps its own details and takes those
  it lacks (its type set by hand among them, Alembic 053, and its own
  certificate, one set by hand first, Alembic 064); the newer is
  marked merged_into the older. A watch on the
  newer moves across unless the older is already watched, and so does a
  verdict (FR-8.14). Viewings and findings all move across (FR-11.1).
- split (FR-4.8, FR-1.7): a rejected match, or a pair marked as
  neighbours (FR-4.13), rebuilds the dwelling from the MATCH rows still
  active between its listings. The group holding the
  oldest listing keeps the dwelling and its details; every other group
  gets back the dwelling it was merged from when that is unambiguous, or
  a new one. The watch follows the listing it was added through, the
  verdict the listing it was given on (FR-8.14), and a viewing, with its
  findings, the listing it was booked through.

Membership can always be rebuilt from listing_matches, so these rows
hold no history of their own.
"""
import logging
from typing import Dict, List, Optional, Sequence

import asyncpg

from db.repositories.house_condition import MERGE_CONDITION_SQL
from db.repositories.listings import LATEST_ADDRESS_SQL
from db.repositories.matches import MATCH, ordered_pair
from db.repositories.neighbours import NEIGHBOUR
from db.repositories.verdicts import SPLIT_VERDICT_SQL, merge_verdicts
from db.repositories.viewings import MERGE_VIEWINGS_SQL, SPLIT_VIEWINGS_SQL
from db.repositories.watchlist import MERGE_WATCH_SQL, SPLIT_WATCH_SQL
from utils.address_parts import normalise_house_number, split_house_number

logger = logging.getLogger(__name__)

_MEMBERSHIP_LOCK_SQL = "SELECT pg_advisory_xact_lock(hashtext('dwellings:membership'))"

# FR-8.9: where a hand-entered address detail came from. LISTING is set
# only by the scraper (FR-8.6).
ADDRESS_SOURCES = ("VIEWING", "PHOTO", "EPC", "LAND_REGISTRY", "OTHER")

_DETAIL_FIELDS = ("paon", "saon", "street", "postcode", "uprn", "notes")


class MergeRefused(ValueError):
    """Two dwellings that must not be merged."""


class HouseNumbersDiffer(MergeRefused):
    """Two dwellings with different known house numbers (FR-8.5)."""


class MarkedNeighbours(MergeRefused):
    """Two dwellings with a pair of listings marked as neighbours
    (FR-4.13). pair is that pair, as (listing_id_a, listing_id_b)."""

    def __init__(self, message: str, pair: tuple):
        super().__init__(message)
        self.pair = pair


# FR-4.13: a neighbour mark between listings of dwellings $1 and $2, other
# than the pair ($3, $4) being merged.
_NEIGHBOUR_MARK_SQL = """
    SELECT m.listing_id_a, m.listing_id_b
    FROM listing_matches m
    JOIN listings la ON la.listing_id = m.listing_id_a
    JOIN listings lb ON lb.listing_id = m.listing_id_b
    WHERE m.status = 'neighbour'
      AND ((la.dwelling_id = $1 AND lb.dwelling_id = $2) OR (la.dwelling_id = $2 AND lb.dwelling_id = $1))
      AND NOT (m.listing_id_a = $3 AND m.listing_id_b = $4)
    ORDER BY m.listing_id_a, m.listing_id_b
    LIMIT 1
"""


class DwellingRepository:
    """Dwellings and the listings that belong to them."""

    def __init__(self, pool: asyncpg.Pool):
        self.pool = pool

    async def for_listing(self, listing_id: str) -> Optional[Dict]:
        """The dwelling a listing belongs to, or None if the listing has no
        listings row yet."""
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """SELECT d.id, d.paon, d.saon, d.street, d.postcode, d.notes
                   FROM listings l
                   JOIN dwellings d ON d.id = l.dwelling_id
                   WHERE l.listing_id = $1""",
                listing_id,
            )
        return dict(row) if row else None

    async def get(self, dwelling_id: int) -> Optional[Dict]:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow("SELECT * FROM dwellings WHERE id = $1", dwelling_id)
        return dict(row) if row else None

    async def members(self, dwelling_id: int) -> List[Dict]:
        """The dwelling's listings with agent, latest price, status and
        auction flag (FR-3.9), and when each was first and last seen."""
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """SELECT l.listing_id, ag.name AS agent, v.price, st.name AS status, v.is_auction,
                          COALESCE(UPPER(st.name) <> 'OFF THE MARKET', true) AS live,
                          first.first_seen, v.created_at AS last_seen
                   FROM listings l
                   LEFT JOIN agents ag           ON ag.id = l.agent_id
                   LEFT JOIN v_listing_latest v  ON v.listing_id = l.listing_id
                   LEFT JOIN statuses st         ON st.id = v.status_id
                   LEFT JOIN LATERAL (
                       SELECT min(created_at) AS first_seen
                       FROM listing_snapshots s WHERE s.listing_id = l.listing_id
                   ) first ON true
                   WHERE l.dwelling_id = $1
                   ORDER BY first.first_seen NULLS LAST, l.listing_id""",
                dwelling_id,
            )
        return [dict(r) for r in rows]

    async def set_details(self, dwelling_id: int, source: Optional[str] = None, **details) -> Dict:
        """Set address details or notes by hand (FR-8.3, FR-8.9). Address
        details need their source; notes alone do not. Returns the row."""
        unknown = set(details) - set(_DETAIL_FIELDS)
        if unknown:
            raise ValueError(f"Unknown dwelling details: {', '.join(sorted(unknown))}")
        if "paon" in details:
            details["paon"] = normalise_house_number(details["paon"])
        address_changed = any(k != "notes" for k in details)
        if address_changed and source not in ADDRESS_SOURCES:
            raise ValueError(f"An address detail needs its source: one of {', '.join(ADDRESS_SOURCES)}")
        if not details:
            raise ValueError("Nothing to set")

        columns = list(details)
        assignments = [f"{c} = ${i + 2}" for i, c in enumerate(columns)]
        values = [details[c] for c in columns]
        if address_changed:
            assignments.append(f"address_source = ${len(values) + 2}")
            values.append(source)
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                f"UPDATE dwellings SET {', '.join(assignments)}, updated_at = now() "
                f"WHERE id = $1 AND merged_into IS NULL RETURNING *",
                dwelling_id, *values,
            )
        if row is None:
            raise LookupError(f"No dwelling {dwelling_id}")
        logger.info("Dwelling details set", extra={"dwelling_id": dwelling_id, "fields": ",".join(columns),
                                                   "address_source": source if address_changed else None})
        return dict(row)

    # -- Merge ---------------------------------------------------------------

    async def merge_listings(self, listing_a: str, listing_b: str, allow_different_numbers: bool = False) -> Optional[int]:
        """Put two listings in one dwelling (FR-4.7). Returns the surviving
        dwelling, or None when either listing has no listings row.

        Raises HouseNumbersDiffer when both dwellings have a house number
        and they differ, unless allow_different_numbers (a person
        confirming by hand) is set (FR-8.5), and MarkedNeighbours when
        another pair of their listings is marked as neighbours (FR-4.13).
        """
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute(_MEMBERSHIP_LOCK_SQL)
                return await self._merge_listings(conn, listing_a, listing_b, allow_different_numbers)

    async def confirm(self, listing_a: str, listing_b: str, allow_different_numbers: bool = False) -> Optional[int]:
        """FR-4.8: store a MANUAL match, active again if it was rejected,
        and merge. Returns the surviving dwelling."""
        a, b = ordered_pair(listing_a, listing_b)
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute(_MEMBERSHIP_LOCK_SQL)
                survivor = await self._merge_listings(conn, a, b, allow_different_numbers)
                if survivor is None:
                    return None
                await conn.execute(
                    """INSERT INTO listing_matches (listing_id_a, listing_id_b, confidence, match_basis)
                       VALUES ($1, $2, 'MATCH', 'MANUAL')
                       ON CONFLICT (listing_id_a, listing_id_b) DO UPDATE
                          SET confidence = 'MATCH', match_basis = 'MANUAL', status = 'active', updated_at = now()""",
                    a, b,
                )
        logger.info("Match confirmed by hand", extra={"listing_id_a": a, "listing_id_b": b, "dwelling_id": survivor})
        return survivor

    async def _merge_listings(self, conn, listing_a: str, listing_b: str, allow_different_numbers: bool) -> Optional[int]:
        rows = await conn.fetch(
            """SELECT l.listing_id, d.id, d.created_at, d.paon
               FROM listings l JOIN dwellings d ON d.id = l.dwelling_id
               WHERE l.listing_id = ANY($1::text[])""",
            [listing_a, listing_b],
        )
        if len(rows) < 2:
            return None
        first, second = rows
        if first["id"] == second["id"]:
            return first["id"]
        older, newer = sorted(rows, key=lambda r: (r["created_at"], r["id"]))
        numbers = {normalise_house_number(r["paon"]) for r in rows}
        if len(numbers) == 2 and None not in numbers and not allow_different_numbers:
            raise HouseNumbersDiffer(
                f"Dwellings {older['id']} and {newer['id']} have different house numbers "
                f"({older['paon']} and {newer['paon']})"
            )
        mark = await conn.fetchrow(_NEIGHBOUR_MARK_SQL, older["id"], newer["id"], *ordered_pair(listing_a, listing_b))
        if mark is not None:
            raise MarkedNeighbours(
                f"Dwellings {older['id']} and {newer['id']} are neighbours: listings "
                f"{mark['listing_id_a']} and {mark['listing_id_b']} are marked so",
                (mark["listing_id_a"], mark["listing_id_b"]),
            )
        await _merge_dwellings(conn, older["id"], newer["id"])
        logger.info(
            "Dwellings merged",
            extra={"dwelling_id": older["id"], "merged_dwelling_id": newer["id"],
                   "listing_id_a": listing_a, "listing_id_b": listing_b},
        )
        return older["id"]

    # -- Split ---------------------------------------------------------------

    async def reject(self, listing_a: str, listing_b: str) -> Dict:
        """FR-4.8: mark the pair rejected (a later run will not match it
        again) and, when both listings share a dwelling, rebuild it from
        its remaining active MATCH rows. Returns {'dwelling_ids': [...]}:
        the dwellings that now hold the two listings."""
        result = await self._set_apart(listing_a, listing_b, "rejected")
        a, b = ordered_pair(listing_a, listing_b)
        logger.info("Match rejected by hand", extra={"listing_id_a": a, "listing_id_b": b})
        return result

    async def mark_neighbours(self, listing_a: str, listing_b: str) -> Dict:
        """FR-4.13: mark the pair as neighbours, two different houses next
        to each other. As after a reject, the pair is not matched again and
        a dwelling that holds both is rebuilt; besides, no merge joins
        their two houses, and each shows the other as a comparable.
        Returns {'dwelling_ids': [...]} as reject() does."""
        result = await self._set_apart(listing_a, listing_b, NEIGHBOUR)
        a, b = ordered_pair(listing_a, listing_b)
        logger.info("Listings marked as neighbours by hand", extra={"listing_id_a": a, "listing_id_b": b})
        return result

    async def _set_apart(self, listing_a: str, listing_b: str, status: str) -> Dict:
        a, b = ordered_pair(listing_a, listing_b)
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute(_MEMBERSHIP_LOCK_SQL)
                await conn.execute(
                    """INSERT INTO listing_matches (listing_id_a, listing_id_b, confidence, match_basis, status)
                       VALUES ($1, $2, 'POSSIBLE', 'MANUAL', $3)
                       ON CONFLICT (listing_id_a, listing_id_b) DO UPDATE
                          SET status = EXCLUDED.status, updated_at = now()""",
                    a, b, status,
                )
                dwellings = await conn.fetch(
                    "SELECT listing_id, dwelling_id FROM listings WHERE listing_id = ANY($1::text[])", [a, b])
                ids = {r["dwelling_id"] for r in dwellings}
                if len(dwellings) == 2 and len(ids) == 1:
                    await _rebuild(conn, ids.pop())
                after = await conn.fetch(
                    "SELECT dwelling_id FROM listings WHERE listing_id = ANY($1::text[]) ORDER BY listing_id", [a, b])
        return {"dwelling_ids": [r["dwelling_id"] for r in after]}


async def _merge_dwellings(conn, older: int, newer: int) -> None:
    """The merge statements (FR-4.7, FR-8.4, FR-1.6), inside the caller's
    transaction."""
    await conn.execute(
        """UPDATE dwellings o
              SET paon     = COALESCE(o.paon, n.paon),
                  saon     = COALESCE(o.saon, n.saon),
                  street   = COALESCE(o.street, n.street),
                  postcode = COALESCE(o.postcode, n.postcode),
                  uprn     = COALESCE(o.uprn, n.uprn),
                  notes    = COALESCE(o.notes, n.notes),
                  sale_type = COALESCE(o.sale_type, n.sale_type),
                  epc_certificate_id = CASE WHEN o.epc_by_hand OR NOT n.epc_by_hand
                                            THEN COALESCE(o.epc_certificate_id,
                                                          CASE WHEN NOT o.epc_by_hand THEN n.epc_certificate_id END)
                                            ELSE n.epc_certificate_id END,
                  epc_by_hand = o.epc_by_hand OR n.epc_by_hand,
                  address_source = CASE WHEN o.paon IS NULL AND n.paon IS NOT NULL THEN n.address_source
                                        ELSE COALESCE(o.address_source, n.address_source) END,
                  updated_at = now()
             FROM dwellings n
            WHERE o.id = $1 AND n.id = $2""",
        older, newer,
    )
    for sql in MERGE_WATCH_SQL:
        await conn.execute(sql, older, newer)
    await merge_verdicts(conn, older, newer)
    for sql in MERGE_VIEWINGS_SQL + MERGE_CONDITION_SQL:
        await conn.execute(sql, older, newer)
    await conn.execute("UPDATE listings SET dwelling_id = $1 WHERE dwelling_id = $2", older, newer)
    await conn.execute("UPDATE dwellings SET merged_into = $1, updated_at = now() WHERE id = $2", older, newer)


def _components(listing_ids: Sequence[str], edges: Sequence[tuple]) -> List[List[str]]:
    """Groups of listings joined by MATCH edges (union-find)."""
    parent = {x: x for x in listing_ids}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b in edges:
        if a in parent and b in parent:
            parent[find(a)] = find(b)
    groups: Dict[str, List[str]] = {}
    for x in listing_ids:
        groups.setdefault(find(x), []).append(x)
    return list(groups.values())


async def _rebuild(conn, dwelling_id: int) -> None:
    """Split a dwelling by its remaining active MATCH rows (FR-4.8)."""
    members = await conn.fetch(
        """SELECT l.listing_id,
                  (SELECT min(created_at) FROM listing_snapshots s WHERE s.listing_id = l.listing_id) AS first_seen
           FROM listings l WHERE l.dwelling_id = $1""",
        dwelling_id,
    )
    order = {r["listing_id"]: (r["first_seen"] is None, r["first_seen"], r["listing_id"]) for r in members}
    ids = sorted(order, key=order.get)
    edges = await conn.fetch(
        """SELECT listing_id_a, listing_id_b FROM listing_matches
           WHERE status = 'active' AND confidence = $2
             AND listing_id_a = ANY($1::text[]) AND listing_id_b = ANY($1::text[])""",
        ids, MATCH,
    )
    groups = _components(ids, [(e["listing_id_a"], e["listing_id_b"]) for e in edges])
    if len(groups) < 2:
        return
    groups.sort(key=lambda g: min(order[x] for x in g))
    others = groups[1:]                      # the first holds the oldest listing and keeps the dwelling

    merged_from = [r["id"] for r in await conn.fetch(
        "SELECT id FROM dwellings WHERE merged_into = $1 ORDER BY id", dwelling_id)]
    for group in others:
        if len(others) == 1 and len(merged_from) == 1:
            target = merged_from[0]
            await conn.execute("UPDATE dwellings SET merged_into = NULL, updated_at = now() WHERE id = $1", target)
        else:
            oldest = min(group, key=order.get)
            address = await conn.fetchrow(LATEST_ADDRESS_SQL, oldest)
            paon, street = split_house_number(address["building"] if address else None)
            target = await conn.fetchval(
                """INSERT INTO dwellings (paon, street, postcode, address_source)
                   VALUES ($1, $2, $3, CASE WHEN $1::text IS NOT NULL THEN 'LISTING' END)
                   RETURNING id""",
                paon, street, address["postcode"] if address else None,
            )
        await conn.execute(
            "UPDATE listings SET dwelling_id = $1 WHERE listing_id = ANY($2::text[])", target, group)
        logger.info("Dwelling split", extra={"dwelling_id": dwelling_id, "new_dwelling_id": target,
                                             "listing_ids": ",".join(group)})
    await conn.execute(SPLIT_WATCH_SQL, dwelling_id)
    await conn.execute(SPLIT_VERDICT_SQL, dwelling_id)
    for sql in SPLIT_VIEWINGS_SQL:
        await conn.execute(sql, dwelling_id)
