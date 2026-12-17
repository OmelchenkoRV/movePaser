"""
A house's condition, layout, construction and use set by hand (FR-12.15,
Alembic 062, house_condition_set).

house_condition in db/estimate_price.sql finds them in the house's
listings' descriptions and, for a 2+1, its plans (FR-7.23). A level set
here on the house overrides what was found for its aspect; set with no
level, the house has none of that aspect, as when a plan was read wrong.
The row belongs to the house (dwelling), so a relisting keeps it; a merge
moves it to the house kept unless that has its own for the aspect
(MERGE_CONDITION_SQL, run by db/repositories/dwellings.py). A split
leaves it with the house kept.
"""
from typing import Dict, List, Optional

import asyncpg

ASPECTS = ("condition", "layout", "construction", "use")

MERGE_CONDITION_SQL = (
    """INSERT INTO house_condition_set (dwelling_id, aspect, level, note, set_at)
       SELECT $1, aspect, level, note, set_at FROM house_condition_set WHERE dwelling_id = $2
       ON CONFLICT (dwelling_id, aspect) DO NOTHING""",
    "DELETE FROM house_condition_set WHERE dwelling_id = $2 AND $1::bigint IS NOT NULL",
)


async def levels(conn: asyncpg.Connection) -> Dict[str, str]:
    """Each level of house_condition_levels, with its aspect."""
    return {r["level"]: r["aspect"] for r in await conn.fetch("SELECT level, aspect FROM house_condition_levels")}


async def dwelling_of(conn: asyncpg.Connection, listing_id: str) -> Optional[int]:
    return await conn.fetchval("SELECT dwelling_id FROM listings WHERE listing_id = $1", listing_id)


async def set_condition(conn: asyncpg.Connection, dwelling_id: int, aspect: str, level: Optional[str],
                        note: Optional[str] = None) -> None:
    """Set an aspect of a house by hand: a level, or None for none."""
    await conn.execute(
        """INSERT INTO house_condition_set (dwelling_id, aspect, level, note) VALUES ($1, $2, $3, $4)
           ON CONFLICT (dwelling_id, aspect) DO UPDATE SET level = EXCLUDED.level, note = EXCLUDED.note,
                                                           set_at = now()""",
        dwelling_id, aspect, level, note)


async def forget_condition(conn: asyncpg.Connection, dwelling_id: int, aspect: str) -> bool:
    """Leave an aspect of a house to its descriptions and plans again."""
    result = await conn.execute("DELETE FROM house_condition_set WHERE dwelling_id = $1 AND aspect = $2",
                                dwelling_id, aspect)
    return result.endswith(" 1")


async def set_by_hand(conn: asyncpg.Connection, dwelling_id: int) -> List[asyncpg.Record]:
    return await conn.fetch(
        "SELECT aspect, level, note, set_at FROM house_condition_set WHERE dwelling_id = $1 ORDER BY aspect",
        dwelling_id)
