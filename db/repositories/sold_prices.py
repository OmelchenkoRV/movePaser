"""
Sold prices (FR-12, Alembic 048): HM Land Registry's Price Paid Data for
the postcode districts the house search covers, in sold_prices.

- districts: the postcode districts of the postcodes the listings were
  placed in (places, from their coordinates), which a load keeps.
- apply: a batch of a Price Paid file's rows, by transaction ID: an
  addition or a change stores the sale, and changes nothing when it
  holds what is stored already, so a file loaded twice changes nothing;
  a deletion removes it. A sale whose postcode changes loses its
  coordinates, and one whose address changes loses its certificate's
  floor area and the certificate, to be found again.
- without_coordinates and set_coordinates: the postcodes whose sales have
  no coordinates or local authority yet, and both once looked up (FR-12.3,
  FR-12.6, Alembic 051), marked postcode_retired when only Royal Mail's
  retired postcodes knew them (Alembic 049); areas_by_sector gives a sale
  whose postcode gave no local authority the one most of its postcode
  sector's sales lie in.
- area_codes, store_index and index_summary: the local authorities of the
  sales, and the UK House Price Index for them (house_price_index).
- set_house_type: the Land Registry type of a listing's house, set by hand
  where nothing else says it (dwellings.sale_type, Alembic 053).
"""
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

import asyncpg

from utils.hpi import Point
from utils.price_paid import Sale, district

# The columns a row of the file sets; the rest are found later.
_COLUMNS = ("transaction_id", "price", "sold_on", "postcode", "paon", "saon", "street", "property_type",
            "new_build", "tenure", "category")
_TYPES = ("uuid", "integer", "date", "text", "text", "text", "text", "text", "boolean", "text", "text")

_UPSERT_SQL = f"""
    INSERT INTO sold_prices AS s ({", ".join(_COLUMNS)})
    SELECT * FROM unnest({", ".join(f"${i}::{t}[]" for i, t in enumerate(_TYPES, start=1))})
    ON CONFLICT (transaction_id) DO UPDATE SET
        {", ".join(f"{c} = EXCLUDED.{c}" for c in _COLUMNS[1:])},
        latitude  = CASE WHEN s.postcode = EXCLUDED.postcode THEN s.latitude END,
        longitude = CASE WHEN s.postcode = EXCLUDED.postcode THEN s.longitude END,
        postcode_retired = s.postcode_retired AND s.postcode = EXCLUDED.postcode,
        area_code = CASE WHEN s.postcode = EXCLUDED.postcode THEN s.area_code END,
        floor_m2 = CASE WHEN (s.postcode, s.paon, s.saon) IS NOT DISTINCT FROM
                             (EXCLUDED.postcode, EXCLUDED.paon, EXCLUDED.saon) THEN s.floor_m2 END,
        epc_lodged_on = CASE WHEN (s.postcode, s.paon, s.saon) IS NOT DISTINCT FROM
                                  (EXCLUDED.postcode, EXCLUDED.paon, EXCLUDED.saon) THEN s.epc_lodged_on END,
        epc_certificate_id = CASE WHEN (s.postcode, s.paon, s.saon) IS NOT DISTINCT FROM
                                       (EXCLUDED.postcode, EXCLUDED.paon, EXCLUDED.saon)
                                  THEN s.epc_certificate_id END,
        updated_at = now()
    WHERE ({", ".join(f"s.{c}" for c in _COLUMNS[1:])})
          IS DISTINCT FROM ({", ".join(f"EXCLUDED.{c}" for c in _COLUMNS[1:])})
    RETURNING (xmax = 0) AS added
"""


@dataclass
class Applied:
    """What a batch did to sold_prices."""
    added: int = 0
    changed: int = 0
    unchanged: int = 0
    deleted: int = 0

    def __iadd__(self, other: "Applied") -> "Applied":
        self.added += other.added
        self.changed += other.changed
        self.unchanged += other.unchanged
        self.deleted += other.deleted
        return self


class SoldPriceRepository:
    """sold_prices: the Land Registry's sales, by transaction ID."""

    def __init__(self, pool: asyncpg.Pool):
        self.pool = pool

    async def districts(self) -> List[str]:
        """The postcode districts of the postcodes the listings were placed
        in, sorted."""
        async with self.pool.acquire() as conn:
            names = await conn.fetch("SELECT DISTINCT name FROM places WHERE place_type = 'postcode'")
        return sorted({d for d in (district(r["name"]) for r in names) if d})

    async def apply(self, sales: Sequence[Sale]) -> Applied:
        """Apply a batch of a file's rows in one transaction. A transaction
        ID twice in the batch counts as its last row."""
        last: Dict = {}
        for sale in sales:
            last.pop(sale.transaction_id, None)
            last[sale.transaction_id] = sale
        stored = [s for s in last.values() if s.status != "D"]
        gone = [s.transaction_id for s in last.values() if s.status == "D"]
        applied = Applied()
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                if stored:
                    rows = await conn.fetch(_UPSERT_SQL, *[[getattr(s, c) for s in stored] for c in _COLUMNS])
                    applied.added = sum(1 for r in rows if r["added"])
                    applied.changed = len(rows) - applied.added
                    applied.unchanged = len(stored) - len(rows)
                if gone:
                    applied.deleted = len(await conn.fetch(
                        "DELETE FROM sold_prices WHERE transaction_id = ANY($1::uuid[]) RETURNING 1", gone))
        return applied

    async def without_coordinates(self, limit: Optional[int] = None) -> List[str]:
        """The postcodes of sales that have no coordinates or no local
        authority yet."""
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """SELECT DISTINCT postcode FROM sold_prices WHERE latitude IS NULL OR area_code IS NULL
                   ORDER BY postcode LIMIT $1""", limit)
        return [r["postcode"] for r in rows]

    async def set_coordinates(self, found: Dict[str, Sequence], retired: bool = False) -> int:
        """Give the sales of each postcode its coordinates and local
        authority, found as (latitude, longitude[, area_code]), marked as a
        retired postcode's when they are (Alembic 049). Returns the sales
        that took them."""
        if not found:
            return 0
        postcodes = list(found)
        areas = [found[p][2] if len(found[p]) > 2 else None for p in postcodes]
        async with self.pool.acquire() as conn:
            result = await conn.execute(
                """UPDATE sold_prices s SET latitude = f.lat, longitude = f.lon, postcode_retired = $4,
                                            area_code = coalesce(f.area, s.area_code)
                   FROM unnest($1::text[], $2::float8[], $3::float8[], $5::text[]) AS f(postcode, lat, lon, area)
                   WHERE s.postcode = f.postcode
                     AND (s.latitude IS NULL OR (s.area_code IS NULL AND f.area IS NOT NULL))""",
                postcodes, [found[p][0] for p in postcodes], [found[p][1] for p in postcodes], retired, areas)
        return int(result.split()[-1])

    async def areas_by_sector(self) -> int:
        """Give the located sales without a local authority, a retired
        postcode's, the one most sales of their postcode sector (RG2 1 of
        RG2 1AT) lie in. Returns the sales given one."""
        async with self.pool.acquire() as conn:
            result = await conn.execute(
                """WITH counted AS (
                       SELECT substring(postcode FROM '^[^ ]+ [0-9]') AS sector, area_code, count(*) AS n
                       FROM sold_prices WHERE area_code IS NOT NULL GROUP BY 1, 2
                   ), most AS (
                       SELECT DISTINCT ON (sector) sector, area_code FROM counted ORDER BY sector, n DESC, area_code
                   )
                   UPDATE sold_prices s SET area_code = most.area_code
                   FROM most
                   WHERE s.area_code IS NULL AND s.latitude IS NOT NULL
                     AND substring(s.postcode FROM '^[^ ]+ [0-9]') = most.sector""")
        return int(result.split()[-1])

    async def area_codes(self) -> Set[str]:
        """The local authorities the sales lie in."""
        async with self.pool.acquire() as conn:
            rows = await conn.fetch("SELECT DISTINCT area_code FROM sold_prices WHERE area_code IS NOT NULL")
        return {r["area_code"] for r in rows}

    async def store_index(self, points: Iterable[Point]) -> int:
        """Store the House Price Index's figures, a revised one replacing
        the one stored. Returns the figures stored."""
        points = list(points)
        if not points:
            return 0
        async with self.pool.acquire() as conn:
            await conn.execute(
                """INSERT INTO house_price_index (area_code, month, property_type, hpi)
                   SELECT * FROM unnest($1::text[], $2::date[], $3::text[], $4::numeric[])
                   ON CONFLICT (area_code, month, property_type) DO UPDATE SET hpi = EXCLUDED.hpi""",
                [p.area_code for p in points], [p.month for p in points], [p.property_type for p in points],
                [p.hpi for p in points])
        return len(points)

    async def index_summary(self) -> Dict:
        """The index stored: the areas, the first and the latest month, and
        the sales whose area has none."""
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """SELECT count(DISTINCT area_code) AS areas, min(month) AS first, max(month) AS last
                   FROM house_price_index""")
            unindexed = await conn.fetchval(
                """SELECT count(*) FROM sold_prices s
                   WHERE s.area_code IS NOT NULL
                     AND NOT EXISTS (SELECT 1 FROM house_price_index h WHERE h.area_code = s.area_code)""")
        return {**dict(row), "unindexed": unindexed}

    async def set_house_type(self, listing_id: str, kind: Optional[str]) -> Optional[Dict]:
        """Set, or clear with None, the type of the house a listing belongs
        to. Returns its dwelling and the type it had, or None for a listing
        not stored."""
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """UPDATE dwellings d SET sale_type = $2, updated_at = now()
                   FROM (SELECT id, sale_type FROM dwellings
                         WHERE id = (SELECT dwelling_id FROM listings WHERE listing_id = $1)
                         FOR UPDATE) before
                   WHERE d.id = before.id
                   RETURNING d.id AS dwelling_id, before.sale_type AS was""",
                listing_id, kind)
        return dict(row) if row else None

    async def summary(self) -> List[Dict]:
        """Sales by postcode district: how many, of category A, the first and
        last date, how many have coordinates, how many of those are a
        retired postcode's, how many have a local authority and how many a
        floor area."""
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """SELECT split_part(postcode, ' ', 1) AS district, count(*) AS sales,
                          count(*) FILTER (WHERE category = 'A') AS category_a,
                          min(sold_on) AS first, max(sold_on) AS last,
                          count(latitude) AS located,
                          count(*) FILTER (WHERE postcode_retired) AS retired,
                          count(area_code) AS with_area,
                          count(floor_m2) AS sized
                   FROM sold_prices GROUP BY 1 ORDER BY 1""")
        return [dict(r) for r in rows]
