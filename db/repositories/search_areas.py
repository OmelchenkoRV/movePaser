"""
The searches of the daily scrape, one row of search_areas each (FR-10.8).

The rules of a search are SearchDefinition's (scraper/search_urls.py):
add() and update() build one from the new values before they write, so
a value that breaks a rule raises ValueError and nothing is written. The
table's checks repeat the rules for anything that writes without this
repository.

A search is found by its name, whatever its case: "reading" is Reading.
An area's first search is named after it; another has a name of its own.

search_listings says which searches found a listing, written by phase 1
before it stores the listing. A search with notify off is quiet: a listing
that only quiet searches found is left out of the daily email, unless its
house is watched. Switching notify on brings in their changes from then on.
"""
from typing import Dict, List, Optional, Sequence, Set

import asyncpg

from scraper.search_urls import SearchDefinition

_COLUMNS = ("name, area, region_id, max_price, min_bedrooms, max_bedrooms, property_types, enabled, "
            "notify, created_at, updated_at")

# The listings $2 (text[]) that search $1 found. A quiet search leaves out
# one stored before, with no search on record: a search of before
# search_listings found it, and it stays in the email.
FOUND_SQL = """
    INSERT INTO search_listings (search_id, listing_id)
    SELECT s.id, t.listing_id
    FROM search_areas s
    CROSS JOIN (SELECT DISTINCT unnest($2::text[]) AS listing_id) t
    WHERE lower(s.name) = lower($1)
      AND (s.notify
           OR NOT EXISTS (SELECT 1 FROM listing_state ls WHERE ls.listing_id = t.listing_id)
           OR EXISTS (SELECT 1 FROM search_listings o WHERE o.listing_id = t.listing_id))
    ON CONFLICT DO NOTHING
"""

# Those of the listings in $1 (text[]) that only quiet searches found and
# whose house is not watched.
QUIET_LISTINGS_SQL = """
    SELECT sl.listing_id
    FROM search_listings sl
    JOIN search_areas s ON s.id = sl.search_id
    WHERE sl.listing_id = ANY($1::text[])
      AND NOT EXISTS (SELECT 1 FROM listings l
                      JOIN watchlist w ON w.dwelling_id = l.dwelling_id AND w.active
                      WHERE l.listing_id = sl.listing_id)
    GROUP BY sl.listing_id
    HAVING NOT bool_or(s.notify)
"""


async def quiet_listings(conn, listing_ids: Sequence[str]) -> Set[str]:
    """The listings of a quiet search, to leave out of the daily email."""
    if not listing_ids:
        return set()
    return {r["listing_id"] for r in await conn.fetch(QUIET_LISTINGS_SQL, list(listing_ids))}


def definition(row: Dict) -> SearchDefinition:
    return SearchDefinition(
        area=row["area"], region_id=row["region_id"], max_price=row["max_price"],
        min_bedrooms=row["min_bedrooms"], property_types=tuple(row["property_types"]), enabled=row["enabled"],
        max_bedrooms=row["max_bedrooms"], name=row["name"], notify=row["notify"],
    )


class SearchAreaRepository:
    def __init__(self, pool: asyncpg.Pool):
        self.pool = pool

    async def all(self) -> List[Dict]:
        """Every search, in the order they were added."""
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(f"SELECT {_COLUMNS} FROM search_areas ORDER BY id")
        return [dict(r) for r in rows]

    async def enabled(self) -> List[SearchDefinition]:
        """The searches the daily scrape runs."""
        return [definition(row) for row in await self.all() if row["enabled"]]

    async def get(self, name: str) -> Optional[Dict]:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(f"SELECT {_COLUMNS} FROM search_areas WHERE lower(name) = lower($1)", name)
        return dict(row) if row else None

    async def add(self, search: SearchDefinition) -> Optional[Dict]:
        """Store a new search. Returns None when there is one of its name."""
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                f"""INSERT INTO search_areas (area, region_id, max_price, min_bedrooms, property_types, enabled,
                                              max_bedrooms, name, notify)
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
                    ON CONFLICT ((lower(name))) DO NOTHING
                    RETURNING {_COLUMNS}""",
                search.area, search.region_id, search.max_price, search.min_bedrooms,
                list(search.property_types), search.enabled, search.max_bedrooms, search.name,
                search.notify,
            )
        return dict(row) if row else None

    async def update(self, name: str, enabled: Optional[bool] = None,
                     max_price: Optional[int] = None, notify: Optional[bool] = None) -> Optional[Dict]:
        """Switch a search or its email on or off and change its price cap. Returns None
        when there is no such search; raises ValueError for a cap the rules
        refuse."""
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                row = await conn.fetchrow(
                    f"SELECT {_COLUMNS} FROM search_areas WHERE lower(name) = lower($1) FOR UPDATE", name)
                if row is None:
                    return None
                changed = dict(row)
                if enabled is not None:
                    changed["enabled"] = enabled
                if max_price is not None:
                    changed["max_price"] = max_price
                if notify is not None:
                    changed["notify"] = notify
                definition(changed)                       # the rules, before anything is written
                row = await conn.fetchrow(
                    f"""UPDATE search_areas SET enabled = $2, max_price = $3, notify = $4, updated_at = now()
                        WHERE lower(name) = lower($1)
                        RETURNING {_COLUMNS}""",
                    name, changed["enabled"], changed["max_price"], changed["notify"],
                )
        return dict(row)

    async def found(self, name: str, listing_ids: Sequence[str]) -> None:
        """Record that a search found these listings. Call it before they
        are stored: FOUND_SQL tells a new listing by its being unknown."""
        async with self.pool.acquire() as conn:
            await conn.execute(FOUND_SQL, name, list(listing_ids))
