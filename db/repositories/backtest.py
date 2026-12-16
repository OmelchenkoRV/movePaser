"""
The valuation backtest (Alembic 054, manage_sold_prices.py backtest): how
far estimate_price's values are from what houses really sold for.

- pairs: each house whose listing went sale agreed, linked to its own Land
  Registry sale: same street (street_key) and type (listing_sale_type),
  within PAIR_KM of the listing's pin, not a new build, completed
  COMPLETES_AFTER to COMPLETES_WITHIN after the first day a listing of it
  showed sale agreed, at PRICE_FROM to PRICE_TO of its asking price then.
  A house with two such sales, or a sale two houses could be, is left out:
  only certain pairs count.
- value: the house's estimate as at the day its sale was agreed, from
  sales before that day only (estimate_price's p_as_of).
- store and report: a variant's rows, replacing its last run's, and their
  error against the prices the houses sold for, beside the asking prices'
  own error, and the sold houses' certificate area over the floorplan area
  the model used.

Needs db/estimate_price.sql's functions. db is a pool or a connection.
"""
from datetime import date
from typing import Dict, List, Optional, Sequence

PAIR_KM = 0.6
COMPLETES_AFTER = 14        # days: a sale completes weeks after it is agreed
COMPLETES_WITHIN = 270      # days
PRICE_FROM, PRICE_TO = 0.85, 1.05

PAIRS_SQL = f"""
WITH agreed AS (            -- each house's first sale agreed, by any of its listings
    SELECT DISTINCT ON (l.dwelling_id)
           l.dwelling_id, l.listing_id AS agreed_listing, ls.created_at AS agreed_at
    FROM listings l
    JOIN listing_snapshots ls ON ls.listing_id = l.listing_id
    JOIN statuses st ON st.id = ls.status_id
    WHERE upper(st.name) IN ('SOLD STC', 'UNDER OFFER', 'RESERVED')
    ORDER BY l.dwelling_id, ls.created_at
), house AS (
    SELECT a.dwelling_id, a.agreed_at::date AS agreed_on, s.listing_id, s.latitude, s.longitude,
           street_key(d.street) AS street,
           (SELECT t.kind FROM listing_sale_type(s.listing_id) t) AS kind,
           (SELECT ls.price FROM listing_snapshots ls
            WHERE ls.listing_id = a.agreed_listing AND ls.price IS NOT NULL
              AND ls.created_at <= a.agreed_at + interval '1 day'
            ORDER BY ls.created_at DESC LIMIT 1) AS asking
    FROM agreed a
    JOIN dwellings d ON d.id = a.dwelling_id
    JOIN properties_summary s ON s.dwelling_id = a.dwelling_id
    WHERE d.street IS NOT NULL AND s.latitude IS NOT NULL
), sales AS (
    SELECT sp.transaction_id, sp.price, sp.sold_on, sp.floor_m2, sp.property_type::text AS kind,
           street_key(sp.street) AS street, sp.latitude, sp.longitude
    FROM sold_prices sp
    WHERE sp.category = 'A' AND NOT sp.new_build AND sp.latitude IS NOT NULL AND sp.street IS NOT NULL
      AND sp.sold_on >= (SELECT min(agreed_on) FROM house) + {COMPLETES_AFTER}
), candidates AS (
    SELECT h.dwelling_id, h.listing_id, h.agreed_on, h.asking,
           x.transaction_id, x.price AS sold_price, x.sold_on, x.floor_m2 AS epc_m2,
           count(*) OVER (PARTITION BY h.dwelling_id) AS for_house,
           count(*) OVER (PARTITION BY x.transaction_id) AS for_sale
    FROM house h
    JOIN sales x
      ON x.street = h.street AND x.kind = h.kind
     AND x.sold_on BETWEEN h.agreed_on + {COMPLETES_AFTER} AND h.agreed_on + {COMPLETES_WITHIN}
     AND x.price BETWEEN {PRICE_FROM} * h.asking AND {PRICE_TO} * h.asking
     AND 6371 * 2 * asin(sqrt(
             power(sin(radians(x.latitude - h.latitude) / 2), 2)
             + cos(radians(h.latitude)) * cos(radians(x.latitude))
             * power(sin(radians(x.longitude - h.longitude) / 2), 2))) <= {PAIR_KM}
    WHERE h.asking IS NOT NULL AND h.kind IN ('D', 'S', 'T', 'F')
)
SELECT dwelling_id, listing_id, agreed_on, asking, transaction_id, sold_price, sold_on, epc_m2
FROM candidates
WHERE for_house = 1 AND for_sale = 1
ORDER BY agreed_on, dwelling_id
"""

VALUE_SQL = """
SELECT basis, estimate, estimate_low, estimate_high, sold_comps, area_m2, area_from
FROM estimate_price($1, p_as_of => $2::date, p_area_factor => $3::numeric)
"""

REPORT_SQL = """
WITH r AS (
    SELECT *, estimate / sold_price - 1 AS err, asking_price::numeric / sold_price - 1 AS asking_err,
           epc_m2 / NULLIF(area_m2 / area_factor, 0) AS area_ratio
    FROM valuation_backtest WHERE variant = $1
)
SELECT count(*) AS houses,
       count(*) FILTER (WHERE basis = 'sold' AND estimate IS NOT NULL) AS valued,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY abs(err)) FILTER (WHERE basis = 'sold') AS error,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY err) FILTER (WHERE basis = 'sold') AS bias,
       avg((abs(err) <= 0.10)::int) FILTER (WHERE basis = 'sold') AS within_10,
       avg((abs(err) <= 0.20)::int) FILTER (WHERE basis = 'sold') AS within_20,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY abs(asking_err)) FILTER (WHERE basis = 'sold') AS asking_error,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY asking_err) FILTER (WHERE basis = 'sold') AS asking_bias,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY area_ratio)
           FILTER (WHERE area_from = 'plan' AND area_ratio IS NOT NULL) AS area_ratio,
       count(area_ratio) FILTER (WHERE area_from = 'plan') AS area_pairs
FROM r
"""

WORST_SQL = """
SELECT b.listing_id, s.display_address, b.asking_price, b.sold_price, b.sold_on, b.estimate,
       round(100 * (b.estimate / b.sold_price - 1), 1) AS error_pct, b.area_m2, b.epc_m2
FROM valuation_backtest b
LEFT JOIN properties_summary s ON s.listing_id = b.listing_id
WHERE b.variant = $1 AND b.basis = 'sold' AND b.estimate IS NOT NULL
ORDER BY abs(b.estimate / b.sold_price - 1) DESC
LIMIT $2
"""


class BacktestRepository:
    def __init__(self, db):
        self.db = db

    async def pairs(self) -> List[Dict]:
        return [dict(r) for r in await self.db.fetch(PAIRS_SQL)]

    async def value(self, listing_id: str, as_of: date, area_factor: float = 1.0) -> Optional[Dict]:
        row = await self.db.fetchrow(VALUE_SQL, listing_id, as_of, area_factor)
        return dict(row) if row else None

    async def store(self, variant: str, area_factor: float, rows: Sequence[Dict]) -> int:
        await self.db.execute("DELETE FROM valuation_backtest WHERE variant = $1", variant)
        if rows:
            await self.db.executemany(
                """INSERT INTO valuation_backtest
                       (variant, dwelling_id, listing_id, transaction_id, agreed_on, asking_price, sold_price,
                        sold_on, basis, estimate, estimate_low, estimate_high, sold_comps, area_m2, area_from,
                        area_factor, epc_m2)
                   VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17)""",
                [(variant, r["dwelling_id"], r["listing_id"], r["transaction_id"], r["agreed_on"], r["asking"],
                  r["sold_price"], r["sold_on"], r.get("basis"), r.get("estimate"), r.get("estimate_low"),
                  r.get("estimate_high"), r.get("sold_comps"), r.get("area_m2"), r.get("area_from"), area_factor,
                  r["epc_m2"]) for r in rows])
        return len(rows)

    async def report(self, variant: str) -> Dict:
        return dict(await self.db.fetchrow(REPORT_SQL, variant))

    async def worst(self, variant: str, limit: int) -> List[Dict]:
        return [dict(r) for r in await self.db.fetch(WORST_SQL, variant, limit)]
