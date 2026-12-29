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
  sales before that day only (estimate_price's p_as_of); a variant may
  convert its area (p_area_factor), value it at its own certificate's
  (p_area_m2: how much a house's true area is worth, as a listing names
  no house to find its certificate by), leave a house without an area
  unvalued rather than value it at the usual one for houses like it
  (p_typical_area false), value a listed area far above the usual one as
  listed or capped elsewhere (p_area_cap), or carry the House Price Index
  on to the day at its recent pace (p_trend), move it toward the level
  of the sales next to the house (p_estate), or cap it at a multiple of
  its street's highest sale (p_street_cap, FR-12.16), or value it at its
  plan's area though its own certificate is known (p_own_certificate
  false, FR-12.17), or take the sales their certificates call mid-terrace
  for terraced ones (p_certificate_type, FR-12.18), or leave a garage its
  plan gives no size for in the area (p_typical_garage false, FR-12.19),
  or weigh the sales by how near their houses are to it in age
  (p_age_scale, FR-12.20), the house's own built year house_built's or
  the one its own sale's certificate gives (p_built_year: what a known
  age is worth).
  The index is read as
  published by that day: its months to 2 months before. Estimates are
  stored uncalibrated (p_calibration 1).
- calibration (FR-12.12): the median of what the houses sold for over
  their estimates, the factor estimate_price multiplies an estimate from
  sales by once stored as valuation.calibration; the error with it; and,
  to show it holds for houses it was not fitted on, the factor fitted on
  the earlier half of the houses by the day their sales were agreed,
  applied to the later half.
- gap (FR-12.14): the houses by how far the calibrated estimate was above
  their asking price, with how they sold against it and the model's
  bias: whether a model far above the asking price found a bargain or
  missed what the agent priced in.
- expected sale price (FR-12.14): the asking price moved toward the
  estimate, sold ≈ asking × shift × (estimate / asking)^weight, fitted by
  least squares on the logs; its error beside the asking price's alone,
  and fitted on the earlier half, applied to the later half.
- by age (FR-12.20): the houses by when they were built, as their own
  sales' certificates say: whether the model overvalues the old and
  undervalues the new.
- condition (FR-12.15): the houses by the condition, layout, construction
  and use their descriptions named as at the day their sales were
  agreed, how far below the calibrated estimate they sold against the
  rest, and their bias with the dictionary's works and discounts off.
- store and report: a variant's rows, replacing its last run's, and their
  error against the prices the houses sold for, beside the asking prices'
  own error, the sold houses' certificate area over the floorplan area
  the model used, the error by where the area came from, against the
  model as it is on the houses both valued, and for listed areas well
  above the usual one.

Needs db/estimate_price.sql's functions. db is a pool or a connection.
"""
from datetime import date
from typing import Dict, List, Optional, Sequence

PAIR_KM = 0.6
COMPLETES_AFTER = 14        # days: a sale completes weeks after it is agreed
COMPLETES_WITHIN = 270      # days
PRICE_FROM, PRICE_TO = 0.85, 1.05
LARGE = 1.2                 # a listed area this far above the usual one is reported apart
AREA_CAP = 1.2              # estimate_price's p_area_cap default
CALIBRATION = 1.0           # valuation.calibration with none stored: none
CALIBRATION_MIN_HOUSES = 30  # fewer valued from sales: the calibration and the sale fit are not stored
ESTATE_KM, ESTATE_K = 0.3, 3  # estimate_price's p_estate_km and p_estate_k defaults
AGE_SCALE = 25              # years apart at which --age counts a sale for a third (FR-12.20)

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
SELECT c.dwelling_id, c.listing_id, c.agreed_on, c.asking, c.transaction_id, c.sold_price, c.sold_on, c.epc_m2,
       ec.built_year AS epc_built_year      -- when its own certificate says it was built (FR-12.20)
FROM candidates c
JOIN sold_prices sp ON sp.transaction_id = c.transaction_id
LEFT JOIN epc_certificates ec ON ec.certificate_id = sp.epc_certificate_id
WHERE for_house = 1 AND for_sale = 1
ORDER BY agreed_on, dwelling_id
"""

VALUE_SQL = """
SELECT basis, estimate, estimate_low, estimate_high, sold_comps, area_m2, area_from, typical_m2,
       condition, works, layout, layout_discount, construction, construction_discount, house_use, use_discount,
       street_sales, street_median, street_high, street_factor, built_year, built_from
FROM estimate_price($1, p_as_of => $2::date, p_area_factor => $3::numeric, p_area_m2 => $4::numeric,
                    p_typical_area => $5::boolean, p_area_cap => $6::numeric, p_trend => $7::boolean,
                    p_calibration => 1, p_estate => $8::boolean, p_estate_km => $9::float8,
                    p_estate_k => $10::numeric, p_certificate_area => $11::boolean,
                    p_street_cap => $12::numeric, p_own_certificate => $13::boolean,
                    p_certificate_type => $14::boolean, p_typical_garage => $15::boolean,
                    p_age_scale => $16::numeric, p_built_year => $17::integer)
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

ERR = "estimate / sold_price - 1"
SOLD = "basis = 'sold' AND estimate IS NOT NULL"

BY_AREA_SQL = f"""
SELECT area_from, count(*) AS houses,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY abs({ERR})) AS error,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY {ERR}) AS bias,
       count(epc_m2) AS sized,          -- the area valued against the house's own certificate's
       percentile_cont(0.5) WITHIN GROUP (ORDER BY abs(area_m2 / epc_m2 - 1)) FILTER (WHERE epc_m2 > 0) AS size_error
FROM valuation_backtest WHERE variant = $1 AND {SOLD}
GROUP BY area_from ORDER BY count(*) DESC
"""

COMPARE_SQL = f"""
WITH a AS (SELECT dwelling_id, {ERR} AS err FROM valuation_backtest WHERE variant = $1 AND {SOLD}),
     b AS (SELECT dwelling_id, {ERR} AS err FROM valuation_backtest WHERE variant = $2 AND {SOLD})
SELECT count(*) AS houses,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY abs(a.err)) AS error,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY a.err) AS bias,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY abs(b.err)) AS base_error,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY b.err) AS base_bias
FROM a JOIN b USING (dwelling_id)
"""

LARGE_SQL = f"""
SELECT area_from = 'capped' OR area_m2 / area_factor > {LARGE} * typical_m2 AS large, count(*) AS houses,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY abs({ERR})) AS error,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY {ERR}) AS bias
FROM valuation_backtest
WHERE variant = $1 AND {SOLD} AND area_from IN ('plan', 'plan less garage', 'agent', 'capped') AND typical_m2 IS NOT NULL
GROUP BY 1 ORDER BY 1 DESC
"""

# FR-12.16: the houses valued above their street's highest sale (with at
# least STREET_MIN sold there), the rest with a street, and those without:
# how far the calibrated estimate was off the price each sold for, and how
# far the estimate was over the street's highest.
STREET_MIN = 3              # estimate_price's sales on the street the cap needs
STREET_SQL = f"""
SELECT CASE WHEN coalesce(street_sales, 0) < {STREET_MIN} THEN 'few'
            WHEN estimate * $2 > street_high THEN 'above' ELSE 'within' END AS street,
       count(*) AS houses,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY abs(estimate * $2 / sold_price - 1)) AS error,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY estimate * $2 / sold_price - 1) AS bias,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY estimate * $2 / street_high - 1)
           FILTER (WHERE street_high > 0) AS over_high,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY sold_price / street_high - 1)
           FILTER (WHERE street_high > 0) AS sold_over_high
FROM valuation_backtest WHERE variant = $1 AND {SOLD}
GROUP BY 1 ORDER BY 1
"""

# FR-12.20: the houses by when their own sales' certificates say they were
# built: how far the calibrated estimate was off the price each sold for.
AGE_SQL = f"""
SELECT CASE WHEN ec.built_year < 1930 THEN 0 WHEN ec.built_year < 1983 THEN 1 ELSE 2 END AS age,
       count(*) AS houses,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY abs(b.estimate * $2 / b.sold_price - 1)) AS error,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY b.estimate * $2 / b.sold_price - 1) AS bias
FROM valuation_backtest b
JOIN sold_prices sp ON sp.transaction_id = b.transaction_id
JOIN epc_certificates ec ON ec.certificate_id = sp.epc_certificate_id
WHERE b.variant = $1 AND b.basis = 'sold' AND b.estimate IS NOT NULL AND ec.built_year IS NOT NULL
GROUP BY 1 ORDER BY 1
"""
AGE_BANDS = ("before 1930", "1930 to 1982", "1983 on")

# Of how many houses the model knew an age (house_built), and how near it
# was to their own sales' certificates'.
AGE_KNOWN_SQL = """
SELECT count(*) AS houses, count(b.built_year) AS known,
       count(*) FILTER (WHERE b.built_year IS NOT NULL AND ec.built_year IS NOT NULL) AS checked,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY abs(b.built_year - ec.built_year)) AS years_off
FROM valuation_backtest b
JOIN sold_prices sp ON sp.transaction_id = b.transaction_id
LEFT JOIN epc_certificates ec ON ec.certificate_id = sp.epc_certificate_id
WHERE b.variant = $1 AND b.basis = 'sold' AND b.estimate IS NOT NULL
"""

# The factor (median sale price over estimate) on all the houses, and on
# the earlier half by the day their sales were agreed applied to the later
# half: estimate × f / sold - 1 is (1 + err) × f - 1.
CALIBRATION_SQL = f"""
WITH b AS (
    SELECT sold_price / estimate AS ratio, {ERR} AS err,
           row_number() OVER (ORDER BY agreed_on, dwelling_id) AS k, count(*) OVER () AS n
    FROM valuation_backtest WHERE variant = $1 AND {SOLD} AND estimate > 0
), fit AS (
    SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY ratio) AS factor,
           percentile_cont(0.5) WITHIN GROUP (ORDER BY ratio) FILTER (WHERE k <= n / 2) AS early_factor
    FROM b
)
SELECT fit.factor, fit.early_factor, count(*) AS houses,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY abs((1 + err) * fit.factor - 1)) AS error,
       avg((abs((1 + err) * fit.factor - 1) <= 0.10)::int) AS within_10,
       avg((abs((1 + err) * fit.factor - 1) <= 0.20)::int) AS within_20,
       count(*) FILTER (WHERE k > n / 2) AS later,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY err) FILTER (WHERE k > n / 2) AS later_bias,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY abs(err)) FILTER (WHERE k > n / 2) AS later_error,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY (1 + err) * fit.early_factor - 1)
           FILTER (WHERE k > n / 2) AS later_bias_calibrated,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY abs((1 + err) * fit.early_factor - 1))
           FILTER (WHERE k > n / 2) AS later_error_calibrated
FROM b CROSS JOIN fit
GROUP BY fit.factor, fit.early_factor
"""

GAP_SQL = f"""
WITH b AS (
    SELECT estimate * $2 / asking_price - 1 AS gap, sold_price::numeric / asking_price - 1 AS sold_vs_asking,
           estimate * $2 / sold_price - 1 AS err
    FROM valuation_backtest WHERE variant = $1 AND {SOLD} AND asking_price > 0
)
SELECT CASE WHEN gap < 0 THEN 0 WHEN gap < 0.10 THEN 1 WHEN gap < 0.20 THEN 2 ELSE 3 END AS band,
       count(*) AS houses,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY sold_vs_asking) AS sold_vs_asking,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY err) AS bias
FROM b GROUP BY 1 ORDER BY 1
"""
GAP_BANDS = ("below its asking price", "0-10% above", "10-20% above", "over 20% above")

# ln(sold / asking) = ln(shift) + weight × ln(estimate / asking): the
# expected price over the sold one is exp(c + w x - y).
SALE_FIT_SQL = f"""
WITH b AS (
    SELECT ln(sold_price::numeric / asking_price)::float8 AS y, ln(estimate / asking_price)::float8 AS x,
           row_number() OVER (ORDER BY agreed_on, dwelling_id) AS k, count(*) OVER () AS n
    FROM valuation_backtest WHERE variant = $1 AND {SOLD} AND estimate > 0 AND asking_price > 0
), fit AS (
    SELECT regr_slope(y, x) AS w, regr_intercept(y, x) AS c,
           regr_slope(y, x) FILTER (WHERE k <= n / 2) AS w_early,
           regr_intercept(y, x) FILTER (WHERE k <= n / 2) AS c_early
    FROM b
)
SELECT fit.w AS weight, exp(fit.c) AS shift, fit.w_early AS early_weight, exp(fit.c_early) AS early_shift,
       count(*) AS houses,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY abs(exp(fit.c + fit.w * x - y) - 1)) AS error,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY abs(exp(-y) - 1)) AS asking_error,
       avg((abs(exp(fit.c + fit.w * x - y) - 1) <= 0.05)::int) AS within_5,
       count(*) FILTER (WHERE k > n / 2) AS later,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY abs(exp(fit.c_early + fit.w_early * x - y) - 1))
           FILTER (WHERE k > n / 2) AS later_error,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY abs(exp(-y) - 1)) FILTER (WHERE k > n / 2) AS later_asking_error
FROM b CROSS JOIN fit
WHERE fit.w IS NOT NULL
GROUP BY fit.w, fit.c, fit.w_early, fit.c_early
"""

# Each condition, layout, construction and use against the houses that
# named none: how far over their prices the calibrated estimate ($2) was
# per m² (a condition), in pounds (a layout) or as a share of the
# estimate (a construction or use), less the same for the rest, is what
# the level cost them; and the bias with the dictionary's figures off.
CONDITION_SQL = f"""
WITH b AS (
    SELECT condition, layout, construction, house_use, estimate * $2 AS est, sold_price, area_m2,
           coalesce(works, 0) + coalesce(layout_discount, 0) + coalesce(construction_discount, 0)
               + coalesce(use_discount, 0) AS off
    FROM valuation_backtest WHERE variant = $1 AND {SOLD} AND area_m2 > 0
), rest AS (
    SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY (est - sold_price) / area_m2) AS over_m2,
           percentile_cont(0.5) WITHIN GROUP (ORDER BY est - sold_price) AS over,
           percentile_cont(0.5) WITHIN GROUP (ORDER BY sold_price / est) AS sold_share
    FROM b WHERE condition IS NULL AND layout IS NULL AND construction IS NULL AND house_use IS NULL
), named AS (
    SELECT 'condition' AS aspect, condition AS level, b.* FROM b WHERE condition IS NOT NULL
    UNION ALL
    SELECT 'layout', layout, b.* FROM b WHERE layout IS NOT NULL
    UNION ALL
    SELECT 'construction', construction, b.* FROM b WHERE construction IS NOT NULL
    UNION ALL
    SELECT 'use', house_use, b.* FROM b WHERE house_use IS NOT NULL
)
SELECT n.aspect, n.level, count(*) AS houses,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY n.est / n.sold_price - 1) AS bias,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY (n.est - n.off) / n.sold_price - 1) AS bias_after,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY (n.est - n.sold_price) / n.area_m2) - min(rest.over_m2)
           AS cost_per_m2,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY n.est - n.sold_price) - min(rest.over) AS cost,
       1 - percentile_cont(0.5) WITHIN GROUP (ORDER BY n.sold_price / n.est) / min(rest.sold_share) AS share,
       (SELECT lv.cost_per_m2 FROM house_condition_levels lv WHERE lv.level = n.level) AS dictionary_per_m2,
       (SELECT lv.amount FROM house_condition_levels lv WHERE lv.level = n.level) AS dictionary_amount,
       (SELECT lv.share FROM house_condition_levels lv WHERE lv.level = n.level) AS dictionary_share
FROM named n CROSS JOIN rest
GROUP BY n.aspect, n.level
ORDER BY n.aspect, n.level
"""

BY_QUARTER_SQL = f"""
SELECT to_char(agreed_on, 'YYYY "Q"Q') AS quarter, count(*) AS houses,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY abs({ERR})) AS error,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY {ERR}) AS bias
FROM valuation_backtest WHERE variant = $1 AND {SOLD}
GROUP BY 1 ORDER BY 1
"""

WORST_SQL = """
SELECT b.listing_id, s.display_address, b.asking_price, b.sold_price, b.sold_on, b.estimate,
       round(100 * (b.estimate / b.sold_price - 1), 1) AS error_pct, b.area_m2, b.area_from, b.epc_m2,
       b.typical_m2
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

    async def value(self, listing_id: str, as_of: date, area_factor: float = 1.0, area_m2: Optional[float] = None,
                    typical_area: bool = True, area_cap: Optional[float] = AREA_CAP,
                    trend: bool = False, estate: bool = False, estate_km: float = ESTATE_KM,
                    estate_k: float = ESTATE_K, certificate_area: bool = True,
                    street_cap: Optional[float] = None, own_certificate: bool = True,
                    certificate_type: bool = False, typical_garage: bool = True,
                    age_scale: Optional[float] = None, built_year: Optional[int] = None) -> Optional[Dict]:
        row = await self.db.fetchrow(VALUE_SQL, listing_id, as_of, area_factor, area_m2, typical_area, area_cap, trend,
                                     estate, estate_km, estate_k, certificate_area, street_cap, own_certificate,
                                     certificate_type, typical_garage, age_scale, built_year)
        return dict(row) if row else None

    async def store(self, variant: str, area_factor: float, rows: Sequence[Dict]) -> int:
        await self.db.execute("DELETE FROM valuation_backtest WHERE variant = $1", variant)
        if rows:
            await self.db.executemany(
                """INSERT INTO valuation_backtest
                       (variant, dwelling_id, listing_id, transaction_id, agreed_on, asking_price, sold_price,
                        sold_on, basis, estimate, estimate_low, estimate_high, sold_comps, area_m2, area_from,
                        area_factor, epc_m2, typical_m2, condition, works, layout, layout_discount,
                        construction, construction_discount, house_use, use_discount,
                        street_sales, street_median, street_high, street_factor, built_year, built_from)
                   VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18,
                           $19, $20, $21, $22, $23, $24, $25, $26, $27, $28, $29, $30, $31, $32)""",
                [(variant, r["dwelling_id"], r["listing_id"], r["transaction_id"], r["agreed_on"], r["asking"],
                  r["sold_price"], r["sold_on"], r.get("basis"), r.get("estimate"), r.get("estimate_low"),
                  r.get("estimate_high"), r.get("sold_comps"), r.get("area_m2"), r.get("area_from"),
                  1 if r.get("area_from") in ("given", "own certificate") else area_factor, r["epc_m2"], r.get("typical_m2"),
                  r.get("condition"), r.get("works"), r.get("layout"), r.get("layout_discount"),
                  r.get("construction"), r.get("construction_discount"), r.get("house_use"),
                  r.get("use_discount"), r.get("street_sales"), r.get("street_median"), r.get("street_high"),
                  r.get("street_factor"), r.get("built_year"), r.get("built_from"))
                 for r in rows])
        return len(rows)

    async def report(self, variant: str) -> Dict:
        return dict(await self.db.fetchrow(REPORT_SQL, variant))

    async def by_area(self, variant: str) -> List[Dict]:
        return [dict(r) for r in await self.db.fetch(BY_AREA_SQL, variant)]

    async def calibration(self, variant: str) -> Optional[Dict]:
        """The calibration factor and how it does (CALIBRATION_SQL); None
        when no house was valued from sales."""
        row = await self.db.fetchrow(CALIBRATION_SQL, variant)
        return dict(row) if row else None

    async def gap(self, variant: str, factor: float) -> List[Dict]:
        """The houses by how far the estimate × factor was above their
        asking price (GAP_SQL), each band named."""
        return [{**dict(r), "label": GAP_BANDS[r["band"]]}
                for r in await self.db.fetch(GAP_SQL, variant, factor)]

    async def sale_fit(self, variant: str) -> Optional[Dict]:
        """The expected sale price's weight and shift and how they do
        (SALE_FIT_SQL); None with fewer than two houses to fit."""
        row = await self.db.fetchrow(SALE_FIT_SQL, variant)
        return dict(row) if row else None

    async def conditions(self, variant: str, factor: float) -> List[Dict]:
        """Each condition and layout the descriptions named, against the
        houses that named neither (CONDITION_SQL)."""
        return [dict(r) for r in await self.db.fetch(CONDITION_SQL, variant, factor)]

    async def by_quarter(self, variant: str) -> List[Dict]:
        """The error by the quarter the sales were agreed in: a bias growing
        with time is a market moving faster than the index shows."""
        return [dict(r) for r in await self.db.fetch(BY_QUARTER_SQL, variant)]

    async def compare(self, variant: str, base: str = "current") -> Optional[Dict]:
        """The variant's error and the base's on the houses both valued
        from sold prices; None when they share none."""
        row = dict(await self.db.fetchrow(COMPARE_SQL, variant, base))
        return row if row["houses"] else None

    async def by_street(self, variant: str, factor: float) -> List[Dict]:
        """The houses valued above their street's highest sale, within it,
        and with too few sold there to tell (STREET_SQL), the estimates
        times factor, the calibration."""
        return [dict(r) for r in await self.db.fetch(STREET_SQL, variant, factor)]

    async def by_age(self, variant: str, factor: float) -> List[Dict]:
        """The error by when the houses were built (AGE_SQL), the estimates
        times factor, the calibration, each band named."""
        return [{**dict(r), "label": AGE_BANDS[r["age"]]} for r in await self.db.fetch(AGE_SQL, variant, factor)]

    async def age_known(self, variant: str) -> Dict:
        return dict(await self.db.fetchrow(AGE_KNOWN_SQL, variant))

    async def large(self, variant: str) -> List[Dict]:
        return [dict(r) for r in await self.db.fetch(LARGE_SQL, variant)]

    async def worst(self, variant: str, limit: int) -> List[Dict]:
        return [dict(r) for r in await self.db.fetch(WORST_SQL, variant, limit)]
