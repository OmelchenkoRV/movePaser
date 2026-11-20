"""
The searches of the daily scrape, one row of search_areas each (FR-10.8).

The rules of a search are SearchDefinition's (scraper/search_urls.py):
add() and update() build one from the new values before they write, so
a value that breaks a rule raises ValueError and nothing is written. The
table's checks repeat the rules for anything that writes without this
repository.

An area is found whatever its case: "reading" is Reading.
"""
from typing import Dict, List, Optional

import asyncpg

from scraper.search_urls import SearchDefinition

_COLUMNS = "area, region_id, max_price, min_bedrooms, property_types, enabled, created_at, updated_at"


def definition(row: Dict) -> SearchDefinition:
    return SearchDefinition(
        area=row["area"], region_id=row["region_id"], max_price=row["max_price"],
        min_bedrooms=row["min_bedrooms"], property_types=tuple(row["property_types"]), enabled=row["enabled"],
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

    async def get(self, area: str) -> Optional[Dict]:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(f"SELECT {_COLUMNS} FROM search_areas WHERE lower(area) = lower($1)", area)
        return dict(row) if row else None

    async def add(self, search: SearchDefinition) -> Optional[Dict]:
        """Store a new search. Returns None when the area has one already."""
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                f"""INSERT INTO search_areas (area, region_id, max_price, min_bedrooms, property_types, enabled)
                    VALUES ($1, $2, $3, $4, $5, $6)
                    ON CONFLICT ((lower(area))) DO NOTHING
                    RETURNING {_COLUMNS}""",
                search.area, search.region_id, search.max_price, search.min_bedrooms,
                list(search.property_types), search.enabled,
            )
        return dict(row) if row else None

    async def update(self, area: str, enabled: Optional[bool] = None,
                     max_price: Optional[int] = None) -> Optional[Dict]:
        """Switch a search on or off and change its price cap. Returns None
        when there is no such area; raises ValueError for a cap the rules
        refuse."""
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                row = await conn.fetchrow(
                    f"SELECT {_COLUMNS} FROM search_areas WHERE lower(area) = lower($1) FOR UPDATE", area)
                if row is None:
                    return None
                changed = dict(row)
                if enabled is not None:
                    changed["enabled"] = enabled
                if max_price is not None:
                    changed["max_price"] = max_price
                definition(changed)                       # the rules, before anything is written
                row = await conn.fetchrow(
                    f"""UPDATE search_areas SET enabled = $2, max_price = $3, updated_at = now()
                        WHERE lower(area) = lower($1)
                        RETURNING {_COLUMNS}""",
                    area, changed["enabled"], changed["max_price"],
                )
        return dict(row)
