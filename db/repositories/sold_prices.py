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
  floor area, to be found again.
- without_coordinates and set_coordinates: the postcodes whose sales have
  no coordinates yet, and their coordinates once looked up (FR-12.3),
  marked postcode_retired when only Royal Mail's retired postcodes knew
  them (Alembic 049).
"""
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

import asyncpg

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
        floor_m2 = CASE WHEN (s.postcode, s.paon, s.saon) IS NOT DISTINCT FROM
                             (EXCLUDED.postcode, EXCLUDED.paon, EXCLUDED.saon) THEN s.floor_m2 END,
        epc_lodged_on = CASE WHEN (s.postcode, s.paon, s.saon) IS NOT DISTINCT FROM
                                  (EXCLUDED.postcode, EXCLUDED.paon, EXCLUDED.saon) THEN s.epc_lodged_on END,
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
        """The postcodes of sales that have no coordinates yet."""
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT DISTINCT postcode FROM sold_prices WHERE latitude IS NULL ORDER BY postcode LIMIT $1", limit)
        return [r["postcode"] for r in rows]

    async def set_coordinates(self, found: Dict[str, Tuple[float, float]], retired: bool = False) -> int:
        """Give the sales of each postcode its coordinates, marked as a
        retired postcode's when they are (Alembic 049). Returns the sales
        that took them."""
        if not found:
            return 0
        postcodes = list(found)
        async with self.pool.acquire() as conn:
            result = await conn.execute(
                """UPDATE sold_prices s SET latitude = f.lat, longitude = f.lon, postcode_retired = $4
                   FROM unnest($1::text[], $2::float8[], $3::float8[]) AS f(postcode, lat, lon)
                   WHERE s.postcode = f.postcode AND s.latitude IS NULL""",
                postcodes, [found[p][0] for p in postcodes], [found[p][1] for p in postcodes], retired)
        return int(result.split()[-1])

    async def summary(self) -> List[Dict]:
        """Sales by postcode district: how many, of category A, the first and
        last date, how many have coordinates, how many of those are a
        retired postcode's, and how many have a floor area."""
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """SELECT split_part(postcode, ' ', 1) AS district, count(*) AS sales,
                          count(*) FILTER (WHERE category = 'A') AS category_a,
                          min(sold_on) AS first, max(sold_on) AS last,
                          count(latitude) AS located,
                          count(*) FILTER (WHERE postcode_retired) AS retired,
                          count(floor_m2) AS sized
                   FROM sold_prices GROUP BY 1 ORDER BY 1""")
        return [dict(r) for r in rows]
