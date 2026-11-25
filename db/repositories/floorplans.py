"""
Stored floorplans (FR-7.15, FR-7.16): listing_floorplans, one row per plan
the floorplan task stored in MinIO, with the URL it came from and the map
of its wall lines (utils/floorplan_walls.py; NULL until made, and for a
file that is not an image).
"""
from typing import Dict, List, Optional, Sequence, Set, Tuple

import asyncpg

# FR-7.17: two candidates whose plans overlay at least this well are a
# floorplan match (db/floorplan_matching.py). A setting
# (floorplan.min_overlay, db/app_settings.py); this is its default. On 24
# November 2026 no pair of different houses overlaid above 0.38 on wall
# lines, and plans of one house shared the drawing at 1.00.
MIN_OVERLAY = 0.5


def overlay_text(score: float) -> str:
    """'floorplans overlay at 0.97 of 1.00': 1.00 is the same drawing."""
    return f"floorplans overlay at {score:.2f} of 1.00"

# FR-7.15: listings whose floorplans the backfill reads, as photo matching
# would compare them (FR-4.2, FR-7.7): live, off the market for at most 90
# days, or of a watched house, and with no floorplan stored yet. $1 limits
# the count, oldest listing first.
BACKFILL_SQL = """
    SELECT l.listing_id
    FROM listings l
    JOIN v_listing_latest v  ON v.listing_id = l.listing_id
    LEFT JOIN statuses st    ON st.id = v.status_id
    WHERE NOT EXISTS (SELECT 1 FROM listing_floorplans f WHERE f.listing_id = l.listing_id)
      AND (COALESCE(UPPER(st.name), '') <> 'OFF THE MARKET'
           OR v.created_at > now() - interval '90 days'
           OR EXISTS (SELECT 1 FROM watchlist w WHERE w.active AND w.dwelling_id = l.dwelling_id))
    ORDER BY l.listing_id
    LIMIT $1
"""


async def stored_urls(conn: asyncpg.Connection, listing_id: str) -> Set[str]:
    """The URLs of the listing's stored floorplans."""
    rows = await conn.fetch("SELECT source_url FROM listing_floorplans WHERE listing_id = $1", listing_id)
    return {r["source_url"] for r in rows}


async def new_urls(conn: asyncpg.Connection, listing_id: str, urls: Sequence[str]) -> List[str]:
    """The URLs of these that the listing has no stored floorplan for, in
    the order given."""
    if not urls:
        return []
    stored = await stored_urls(conn, listing_id)
    return [u for u in urls if u not in stored]


async def record(conn: asyncpg.Connection, listing_id: str,
                 rows: Sequence[Tuple[str, str, Optional[bytes]]]) -> int:
    """Store (image_key, source_url, walls) rows; a key stored before
    keeps its row. Returns the rows added."""
    added = 0
    for key, url, walls in rows:
        result = await conn.execute(
            """INSERT INTO listing_floorplans (listing_id, image_key, source_url, walls) VALUES ($1, $2, $3, $4)
               ON CONFLICT (listing_id, image_key) DO NOTHING""",
            listing_id, key, url, walls,
        )
        added += result.endswith(" 1")
    return added


async def walls_for(conn: asyncpg.Connection, listing_ids: Sequence[str]) -> Dict[str, List[Tuple[str, bytes]]]:
    """{listing_id: [(image_key, walls), ...]} for the plans of these
    listings that have a wall map, in key order."""
    rows = await conn.fetch(
        """SELECT listing_id, image_key, walls FROM listing_floorplans
           WHERE listing_id = ANY($1::text[]) AND walls IS NOT NULL
           ORDER BY listing_id, image_key""",
        list(listing_ids),
    )
    result: Dict[str, List[Tuple[str, bytes]]] = {}
    for r in rows:
        result.setdefault(r["listing_id"], []).append((r["image_key"], bytes(r["walls"])))
    return result


async def to_map(conn: asyncpg.Connection, everything: bool = False,
                 limit: Optional[int] = None) -> List[Tuple[str, str]]:
    """(listing_id, image_key) of the plans without a wall map, or of
    every plan."""
    rows = await conn.fetch(
        """SELECT listing_id, image_key FROM listing_floorplans
           WHERE $1 OR walls IS NULL
           ORDER BY listing_id, image_key
           LIMIT $2""",
        everything, limit,
    )
    return [(r["listing_id"], r["image_key"]) for r in rows]


async def set_walls(conn: asyncpg.Connection, listing_id: str, image_key: str, walls: Optional[bytes]) -> None:
    await conn.execute(
        "UPDATE listing_floorplans SET walls = $3 WHERE listing_id = $1 AND image_key = $2",
        listing_id, image_key, walls,
    )


async def with_walls(conn: asyncpg.Connection) -> List[str]:
    """The listings with at least one plan that has a wall map."""
    rows = await conn.fetch(
        "SELECT DISTINCT listing_id FROM listing_floorplans WHERE walls IS NOT NULL ORDER BY listing_id")
    return [r["listing_id"] for r in rows]


# FR-7.17: pairs of listings known to be one house, because they are in
# one dwelling, with a wall map on both sides; for the threshold.
SAME_HOUSE_PAIRS_SQL = """
    SELECT a.listing_id AS listing_id_a, b.listing_id AS listing_id_b
    FROM listings a
    JOIN listings b ON b.dwelling_id = a.dwelling_id AND b.listing_id > a.listing_id
    WHERE EXISTS (SELECT 1 FROM listing_floorplans f WHERE f.listing_id = a.listing_id AND f.walls IS NOT NULL)
      AND EXISTS (SELECT 1 FROM listing_floorplans f WHERE f.listing_id = b.listing_id AND f.walls IS NOT NULL)
    ORDER BY 1, 2
"""

# Pairs rejected or marked as neighbours by hand: different houses, with a
# wall map on both sides.
MARKED_APART_SQL = """
    SELECT m.listing_id_a, m.listing_id_b, m.status
    FROM listing_matches m
    WHERE m.status <> 'active'
      AND EXISTS (SELECT 1 FROM listing_floorplans f WHERE f.listing_id = m.listing_id_a AND f.walls IS NOT NULL)
      AND EXISTS (SELECT 1 FROM listing_floorplans f WHERE f.listing_id = m.listing_id_b AND f.walls IS NOT NULL)
    ORDER BY 1, 2
"""


async def same_house_pairs(conn: asyncpg.Connection) -> List[Tuple[str, str]]:
    return [(r["listing_id_a"], r["listing_id_b"]) for r in await conn.fetch(SAME_HOUSE_PAIRS_SQL)]


async def marked_apart(conn: asyncpg.Connection) -> Dict[Tuple[str, str], str]:
    """{(listing, listing): 'rejected' or 'neighbour'}, the pair in ID order."""
    return {(r["listing_id_a"], r["listing_id_b"]): r["status"] for r in await conn.fetch(MARKED_APART_SQL)}


async def to_backfill(conn: asyncpg.Connection, limit: Optional[int] = None) -> List[str]:
    """Listings to read the floorplans of (BACKFILL_SQL)."""
    rows = await conn.fetch(BACKFILL_SQL, limit)
    return [r["listing_id"] for r in rows]
