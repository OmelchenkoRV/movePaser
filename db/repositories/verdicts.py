"""
Verdicts (FR-8.12 to FR-8.15): a judgement on a house, stored once per
dwelling in dwelling_verdicts and read by listing through
v_listing_verdicts (Alembic 023). Every listing of the house shows the
verdict, including one matched to it later.

The only verdict today is REJECT: the daily email leaves the house out
(FR-6.3). It is set by hand with manage_dwellings.py.

On a merge the surviving dwelling keeps its own verdict, or takes the
other's when it has none; two different verdicts are logged before the
newer one is dropped (FR-8.14, FR-8.4). When a match is rejected and the
dwelling splits, the verdict goes with the listing it was given on.
"""
import logging
from typing import Dict, List, Optional, Sequence

import asyncpg

logger = logging.getLogger(__name__)

REJECT = "REJECT"
VERDICTS = (REJECT,)

# The verdicts of the listings in $1 (text[]).
VERDICTS_FOR_LISTINGS_SQL = """
    SELECT listing_id, dwelling_id, verdict, reason, given_on_listing_id, created_at, updated_at
    FROM v_listing_verdicts
    WHERE listing_id = ANY($1::text[])
"""

# FR-6.3: active possible matches of the listings in $1 (text[]) whose other
# listing belongs to a rejected house. Returns the pair as (listing_id,
# rejected_listing_id).
REJECTED_POSSIBLE_MATCHES_SQL = """
    SELECT x.listing_id, x.other_id AS rejected_listing_id
    FROM listing_matches m
    CROSS JOIN LATERAL (VALUES (m.listing_id_a, m.listing_id_b),
                               (m.listing_id_b, m.listing_id_a)) AS x(listing_id, other_id)
    JOIN v_listing_verdicts v ON v.listing_id = x.other_id AND v.verdict = 'REJECT'
    WHERE m.status = 'active' AND m.confidence = 'POSSIBLE'
      AND x.listing_id = ANY($1::text[])
    ORDER BY x.listing_id, x.other_id
"""

# FR-8.14: both verdicts of a merge, survivor $1 and newer $2, to report a
# conflict before one is dropped.
MERGE_VERDICTS_SQL = """
    SELECT dwelling_id, verdict, reason, given_on_listing_id
    FROM dwelling_verdicts WHERE dwelling_id IN ($1, $2)
"""

# FR-8.14: when dwelling $2 (newer) is merged into $1 (older), its verdict
# moves to the survivor unless the survivor has one. Run in order, inside
# the merge transaction.
MERGE_VERDICT_SQL = (
    """UPDATE dwelling_verdicts SET dwelling_id = $1, updated_at = now()
       WHERE dwelling_id = $2
         AND NOT EXISTS (SELECT 1 FROM dwelling_verdicts WHERE dwelling_id = $1)""",
    "DELETE FROM dwelling_verdicts WHERE dwelling_id = $2 AND dwelling_id <> $1",
)

# FR-8.14: after a rejected match splits dwelling $1, its verdict stays with
# the dwelling that holds the listing it was given on. Run inside the split
# transaction, after the listings have moved.
SPLIT_VERDICT_SQL = """
    UPDATE dwelling_verdicts v
       SET dwelling_id = l.dwelling_id, updated_at = now()
      FROM listings l
     WHERE v.dwelling_id = $1
       AND l.listing_id = v.given_on_listing_id
       AND l.dwelling_id <> $1
       AND NOT EXISTS (SELECT 1 FROM dwelling_verdicts o WHERE o.dwelling_id = l.dwelling_id)
"""

# Outcomes of set().
SET = "set"
CHANGED = "changed"
CLEARED = "cleared"
NO_VERDICT = "no_verdict"
NO_DWELLING = "no_dwelling"


async def merge_verdicts(conn: asyncpg.Connection, older: int, newer: int) -> None:
    """The verdict statements of a merge, inside the caller's transaction."""
    rows = {r["dwelling_id"]: r for r in await conn.fetch(MERGE_VERDICTS_SQL, older, newer)}
    kept, dropped = rows.get(older), rows.get(newer)
    if kept is not None and dropped is not None:
        log = logger.warning if kept["verdict"] != dropped["verdict"] else logger.info
        log(
            "Two verdicts on merged houses; the surviving house keeps its own",
            extra={"dwelling_id": older, "verdict": kept["verdict"],
                   "merged_dwelling_id": newer, "dropped_verdict": dropped["verdict"],
                   "dropped_reason": dropped["reason"],
                   "dropped_given_on_listing_id": dropped["given_on_listing_id"]},
        )
    for sql in MERGE_VERDICT_SQL:
        await conn.execute(sql, older, newer)


async def verdicts_for(conn: asyncpg.Connection, listing_ids: Sequence[str]) -> Dict[str, Dict]:
    """{listing_id: verdict row} for the listings that have one."""
    ids = sorted(set(listing_ids))
    if not ids:
        return {}
    return {r["listing_id"]: dict(r) for r in await conn.fetch(VERDICTS_FOR_LISTINGS_SQL, ids)}


async def rejected_possible_matches(conn: asyncpg.Connection, listing_ids: Sequence[str]) -> Dict[str, List[str]]:
    """FR-6.3: {listing_id: [listing of a rejected house, ...]} for the
    listings with an active possible match to a rejected house."""
    ids = sorted(set(listing_ids))
    if not ids:
        return {}
    result: Dict[str, List[str]] = {}
    for row in await conn.fetch(REJECTED_POSSIBLE_MATCHES_SQL, ids):
        result.setdefault(row["listing_id"], []).append(row["rejected_listing_id"])
    return result


class VerdictRepository:
    """dwelling_verdicts, reached through any listing of the house."""

    def __init__(self, pool: asyncpg.Pool):
        self.pool = pool

    async def for_listings(self, listing_ids: Sequence[str]) -> Dict[str, Dict]:
        async with self.pool.acquire() as conn:
            return await verdicts_for(conn, listing_ids)

    async def for_listing(self, listing_id: str) -> Optional[Dict]:
        return (await self.for_listings([listing_id])).get(listing_id)

    async def set(self, listing_id: str, verdict: str, reason: Optional[str] = None) -> str:
        """Give the house of `listing_id` a verdict (FR-8.14). The listing is
        stored as the one it was given on. Returns SET, CHANGED (the house
        had a verdict, now replaced) or NO_DWELLING."""
        if verdict not in VERDICTS:
            raise ValueError(f"Unknown verdict {verdict!r}: one of {', '.join(VERDICTS)}")
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """INSERT INTO dwelling_verdicts (dwelling_id, verdict, reason, given_on_listing_id)
                   SELECT l.dwelling_id, $2, $3, l.listing_id FROM listings l WHERE l.listing_id = $1
                   ON CONFLICT (dwelling_id) DO UPDATE
                      SET verdict = EXCLUDED.verdict, reason = EXCLUDED.reason,
                          given_on_listing_id = EXCLUDED.given_on_listing_id, updated_at = now()
                   RETURNING dwelling_id, (xmax <> 0) AS replaced""",
                listing_id, verdict, reason,
            )
        if row is None:
            return NO_DWELLING
        logger.info("Verdict set", extra={"listing_id": listing_id, "dwelling_id": row["dwelling_id"],
                                          "verdict": verdict})
        return CHANGED if row["replaced"] else SET

    async def clear(self, listing_id: str) -> str:
        """Remove the verdict of the house of `listing_id`. Returns CLEARED,
        NO_VERDICT or NO_DWELLING."""
        async with self.pool.acquire() as conn:
            dwelling_id = await conn.fetchval("SELECT dwelling_id FROM listings WHERE listing_id = $1", listing_id)
            if dwelling_id is None:
                return NO_DWELLING
            result = await conn.execute("DELETE FROM dwelling_verdicts WHERE dwelling_id = $1", dwelling_id)
        if result.endswith(" 0"):
            return NO_VERDICT
        logger.info("Verdict cleared", extra={"listing_id": listing_id, "dwelling_id": dwelling_id})
        return CLEARED

    async def rejected_possible_matches(self, listing_ids: Sequence[str]) -> Dict[str, List[str]]:
        async with self.pool.acquire() as conn:
            return await rejected_possible_matches(conn, listing_ids)
