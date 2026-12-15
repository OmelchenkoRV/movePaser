-- A listing's price from similar-size listings near it: ad-hoc valuation,
-- not used by the pipeline. Create the functions once (psql -f, or run the
-- file in DataGrip), then:
--
--   SELECT * FROM neighbour_comps('93547062', 1.0) ORDER BY price_per_m2;  -- the comparables
--   SELECT * FROM estimate_price('93547062', 1.0);                         -- the estimate
--   SELECT * FROM estimate_price('93547062', 1.0, 0.15, 3, false);         -- by total area instead
--   SELECT * FROM offer_price('93547062', p_refurb_cost => 27000);          -- the most to offer (below)
--   SELECT * FROM refurb_estimate('93547062');                             -- the works its viewings found
--
-- Areas come from the totals printed on the floorplans (listing_floorplans,
-- area_source TOTAL). By default the living area is used, the total less
-- the garage and porch (Alembic 043), as an EPC or a surveyor measures;
-- p_living => false uses the total, garage and porch included. A listing
-- without the area chosen is left out. Prices are asking prices.

DROP FUNCTION IF EXISTS estimate_price(text, double precision, double precision, integer);
DROP FUNCTION IF EXISTS estimate_price(text, double precision, double precision, integer, boolean);
DROP FUNCTION IF EXISTS neighbour_comps(text, double precision, double precision);
DROP FUNCTION IF EXISTS neighbour_comps(text, double precision, double precision, boolean);

CREATE FUNCTION neighbour_comps(
    p_listing_id text,
    p_radius_km  double precision DEFAULT 1.0,   -- search radius
    p_size_tol   double precision DEFAULT 0.15,  -- 0.15 = area within ±15% of the listing's
    p_living     boolean          DEFAULT true   -- living area (true) or total area (false)
) RETURNS TABLE (
    listing_id      text,
    display_address text,
    property_type   text,
    bedrooms        text,
    price           bigint,
    status          text,
    total_sqft      integer,
    living_sqft     integer,
    m2              numeric,    -- of the area chosen
    price_per_m2    numeric,
    distance_km     numeric,
    url             text
) LANGUAGE sql STABLE AS $$
WITH fp AS (
    SELECT lf.listing_id,
           max(lf.area_sqft)        AS total_sqft,
           max(lf.living_area_sqft) AS living_sqft
    FROM listing_floorplans lf
    WHERE lf.area_source = 'TOTAL'
    GROUP BY lf.listing_id
), area AS (
    SELECT fp.*, CASE WHEN p_living THEN fp.living_sqft ELSE fp.total_sqft END AS sqft
    FROM fp
), me AS (
    SELECT s.latitude, s.longitude, s.offer_type, s.dwelling_id, a.sqft
    FROM properties_summary s
    JOIN area a ON a.listing_id = s.listing_id
    WHERE s.listing_id = p_listing_id AND a.sqft IS NOT NULL
), near AS (
    SELECT p.listing_id, p.dwelling_id, p.display_address, p.property_type,
           p.bedrooms, p.price, p.status, p.url, p.created_at,
           a.total_sqft, a.living_sqft, a.sqft,
           6371 * 2 * asin(sqrt(
               power(sin(radians(p.latitude - me.latitude) / 2), 2)
               + cos(radians(me.latitude)) * cos(radians(p.latitude))
               * power(sin(radians(p.longitude - me.longitude) / 2), 2))) AS km
    FROM properties_summary p
    JOIN area a ON a.listing_id = p.listing_id
    CROSS JOIN me
    WHERE p.listing_id <> p_listing_id
      AND p.offer_type IS NOT DISTINCT FROM me.offer_type          -- sales with sales
      AND (me.dwelling_id IS NULL
           OR p.dwelling_id IS DISTINCT FROM me.dwelling_id)        -- not the same house
      AND p.price > 0
      AND a.sqft BETWEEN me.sqft * (1 - p_size_tol) AND me.sqft * (1 + p_size_tol)
      -- cheap box first, exact distance below
      AND abs(p.latitude  - me.latitude)  < p_radius_km / 111.0
      AND abs(p.longitude - me.longitude) < p_radius_km / (111.0 * cos(radians(me.latitude)))
)
SELECT DISTINCT ON (coalesce(n.dwelling_id::text, n.listing_id))     -- each house once
       n.listing_id::text,
       n.display_address,
       n.property_type::text,
       n.bedrooms::text,
       n.price,
       n.status::text,
       n.total_sqft,
       n.living_sqft,
       round(n.sqft / 10.764, 1),
       round(n.price / (n.sqft / 10.764)),
       round(n.km::numeric, 2),
       n.url
FROM near n
WHERE n.km <= p_radius_km
ORDER BY coalesce(n.dwelling_id::text, n.listing_id), n.created_at DESC;  -- latest listing
$$;


CREATE FUNCTION estimate_price(
    p_listing_id text,
    p_radius_km  double precision DEFAULT 1.0,
    p_size_tol   double precision DEFAULT 0.15,
    p_min_comps  integer          DEFAULT 3,     -- fewer comparables: no estimate
    p_living     boolean          DEFAULT true
) RETURNS TABLE (
    listing_id          text,
    asking_price        bigint,
    total_m2            numeric,
    living_m2           numeric,
    comps               integer,
    median_price_per_m2 numeric,
    estimate            numeric,   -- median £/m² × the listing's area
    estimate_low        numeric,   -- 25th percentile £/m² × area
    estimate_high       numeric,   -- 75th percentile £/m² × area
    asking_vs_estimate  numeric    -- % the asking price is above (+) or below (-) the estimate
) LANGUAGE sql STABLE AS $$
WITH me AS (
    SELECT s.price,
           max(lf.area_sqft) / 10.764        AS total_m2,
           max(lf.living_area_sqft) / 10.764 AS living_m2
    FROM properties_summary s
    JOIN listing_floorplans lf
      ON lf.listing_id = s.listing_id AND lf.area_source = 'TOTAL'
    WHERE s.listing_id = p_listing_id
    GROUP BY s.price
), c AS (
    SELECT count(*)::int AS n,
           percentile_cont(0.25) WITHIN GROUP (ORDER BY nc.price_per_m2) AS q1,
           percentile_cont(0.50) WITHIN GROUP (ORDER BY nc.price_per_m2) AS q2,
           percentile_cont(0.75) WITHIN GROUP (ORDER BY nc.price_per_m2) AS q3
    FROM neighbour_comps(p_listing_id, p_radius_km, p_size_tol, p_living) nc
), ok AS (
    SELECT c.n, me.price, me.total_m2, me.living_m2,
           CASE WHEN p_living THEN me.living_m2 ELSE me.total_m2 END AS m2,
           CASE WHEN c.n >= p_min_comps THEN c.q1 END AS q1,
           CASE WHEN c.n >= p_min_comps THEN c.q2 END AS q2,
           CASE WHEN c.n >= p_min_comps THEN c.q3 END AS q3
    FROM me CROSS JOIN c
)
SELECT p_listing_id,
       ok.price,
       round(ok.total_m2, 1),
       round(ok.living_m2, 1),
       ok.n,
       round(ok.q2::numeric),
       round((ok.q2 * ok.m2)::numeric, -3),
       round((ok.q1 * ok.m2)::numeric, -3),
       round((ok.q3 * ok.m2)::numeric, -3),
       round((100 * (ok.price / (ok.q2 * ok.m2) - 1))::numeric, 1)
FROM ok;
$$;


-- ---------------------------------------------------------------------------
-- Stamp Duty Land Tax on a home in England or Northern Ireland, rates from
-- 1 April 2025: 0% to £125,000, 2% to £250,000, 5% to £925,000, 10% to
-- £1.5m, 12% above. First-time buyers: 0% to £300,000 and 5% to £500,000,
-- no relief above £500,000. Higher rates (an additional home, or a new
-- home bought before the old one is sold): 5% more on the whole price,
-- refunded if the previous main home is sold within 3 years. Rounded down
-- to the pound, as HMRC does. Change the bands here when the rates change.
--
--   SELECT stamp_duty(321500);                -- 6,075
--   SELECT stamp_duty(321500, true);          -- higher rates: 22,150
-- ---------------------------------------------------------------------------

DROP FUNCTION IF EXISTS stamp_duty(numeric, boolean, boolean);

CREATE FUNCTION stamp_duty(
    p_price            numeric,
    p_higher_rates     boolean DEFAULT false,
    p_first_time_buyer boolean DEFAULT false
) RETURNS numeric LANGUAGE sql IMMUTABLE AS $$
SELECT floor(CASE
    WHEN p_first_time_buyer AND NOT p_higher_rates AND p_price <= 500000
        THEN 0.05 * greatest(p_price - 300000, 0)
    ELSE 0.02 * least(greatest(p_price - 125000, 0), 125000)
       + 0.05 * least(greatest(p_price - 250000, 0), 675000)
       + 0.10 * least(greatest(p_price - 925000, 0), 575000)
       + 0.12 * greatest(p_price - 1500000, 0)
       + CASE WHEN p_higher_rates AND p_price >= 40000 THEN 0.05 * p_price ELSE 0 END
END)
$$;


-- ---------------------------------------------------------------------------
-- A house's refurbishment estimate from what its viewings found (FR-11.4,
-- FR-11.5; findings, Alembic 046): the sums of the low and of the high
-- costs of its open and confirmed findings, optional ones left out. It is
-- provisional while a counted finding is serious or a deal-breaker, waits
-- for a specialist, or has no cost; why says which. Any listing of the
-- house names it. db/repositories/viewings.py reads the same.
--
--   SELECT * FROM refurb_estimate('93547062');
-- ---------------------------------------------------------------------------

DROP FUNCTION IF EXISTS refurb_estimate(text);

CREATE FUNCTION refurb_estimate(p_listing_id text)
RETURNS TABLE (
    dwelling_id  bigint,
    low          integer,
    high         integer,
    findings     integer,       -- the findings counted
    provisional  boolean,
    why          text[]         -- what makes it provisional
) LANGUAGE sql STABLE AS $$
WITH house AS (
    SELECT l.dwelling_id FROM listings l WHERE l.listing_id = p_listing_id
), counted AS (
    SELECT f.* FROM findings f JOIN house h ON h.dwelling_id = f.dwelling_id
    WHERE f.status IN ('open', 'confirmed') AND NOT f.optional
), reasons AS (
    SELECT r, c.id FROM counted c, LATERAL unnest(ARRAY[
        CASE WHEN c.severity IN ('serious', 'deal_breaker')
             THEN replace(c.severity, '_', '-') || ': ' || c.description END,
        CASE WHEN c.specialist IS NOT NULL THEN c.specialist || ' to look first: ' || c.description END,
        CASE WHEN c.cost_low IS NULL THEN 'no cost yet: ' || c.description END]) AS r
    WHERE r IS NOT NULL
)
SELECT h.dwelling_id,
       (SELECT coalesce(sum(c.cost_low), 0) FROM counted c)::integer,
       (SELECT coalesce(sum(c.cost_high), 0) FROM counted c)::integer,
       (SELECT count(*) FROM counted)::integer,
       EXISTS (SELECT 1 FROM reasons),
       coalesce((SELECT array_agg(r ORDER BY id, r) FROM reasons), '{}')
FROM house h;
$$;


-- ---------------------------------------------------------------------------
-- The most to offer for a listing, so that the price, the stamp duty on it,
-- the works, the legal fees and the survey leave a safety margin under what
-- the house will be worth:
--
--     max_offer + stamp_duty(max_offer) + works + legal + survey + margin <= value
--
-- value is the estimate (estimate_price) less the gap between asking and
-- sold prices, or your own figure (p_value), e.g. what the street's done-up
-- houses sold for. Stamp duty is worked out at the offer itself unless
-- p_stamp_duty fixes it. Offers go in steps of £500; the opening offer is
-- p_opening_gap below the most, rounded down to £1,000. No max_offer when
-- the costs and the margin leave nothing.
--
-- The works are p_refurb_cost when it is passed; else the house's estimate
-- (refurb_estimate, FR-11.7): the middle of its range, or its high end with
-- p_refurb_high; none without p_needs_refurb. refurb_from says which, and
-- refurb_provisional whether the estimate used is provisional.
--
--   SELECT * FROM offer_price('93547062');                          -- the works its viewings found
--   SELECT * FROM offer_price('93547062', p_refurb_high => true);   -- their high end
--   SELECT * FROM offer_price('93547062', p_refurb_cost => 27000);
--   SELECT * FROM offer_price('96025164', p_refurb_cost => 52000, p_higher_rates => true);
--   SELECT * FROM offer_price('96271953', p_needs_refurb => false, p_value => 360000);
-- ---------------------------------------------------------------------------

DROP FUNCTION IF EXISTS offer_price(text, boolean, numeric, numeric, numeric, numeric, boolean, boolean, numeric,
                                    numeric, numeric, numeric, double precision, double precision, integer, boolean);
DROP FUNCTION IF EXISTS offer_price(text, boolean, numeric, boolean, numeric, numeric, numeric, boolean, boolean,
                                    numeric, numeric, numeric, numeric, double precision, double precision, integer,
                                    boolean);

CREATE FUNCTION offer_price(
    p_listing_id       text,
    p_needs_refurb     boolean          DEFAULT true,
    p_refurb_cost      numeric          DEFAULT NULL,    -- the works; NULL: the house's estimate
    p_refurb_high      boolean          DEFAULT false,   -- the estimate's high end, not its middle
    p_legal_fees       numeric          DEFAULT 2000,    -- conveyancing, searches, disbursements
    p_survey           numeric          DEFAULT 700,
    p_stamp_duty       numeric          DEFAULT NULL,    -- NULL: worked out at the offer
    p_higher_rates     boolean          DEFAULT false,
    p_first_time_buyer boolean          DEFAULT false,
    p_margin           numeric          DEFAULT 15000,   -- kept under the value for surprises
    p_sold_discount    numeric          DEFAULT 0.04,    -- asking prices over sold prices
    p_value            numeric          DEFAULT NULL,    -- your own value; NULL: from the estimate
    p_opening_gap      numeric          DEFAULT 0.03,    -- the opening offer, below the most
    p_radius_km        double precision DEFAULT 1.0,
    p_size_tol         double precision DEFAULT 0.15,
    p_min_comps        integer          DEFAULT 3,
    p_living           boolean          DEFAULT true
) RETURNS TABLE (
    listing_id      text,
    asking_price    bigint,
    estimate        numeric,    -- estimate_price, from the comparables' asking prices
    value           numeric,    -- what it will be worth: p_value, or the estimate less p_sold_discount
    refurb_cost     numeric,
    refurb_from     text,       -- passed, estimate (the house's findings) or none
    refurb_provisional boolean, -- the estimate used is provisional (refurb_estimate)
    stamp_duty      numeric,    -- at max_offer
    legal_fees      numeric,
    survey          numeric,
    margin          numeric,
    all_in          numeric,    -- max_offer and every cost
    max_offer       numeric,
    opening_offer   numeric,
    asking_vs_max   numeric     -- % the asking price is above (+) or below (-) max_offer
) LANGUAGE sql STABLE AS $$
WITH e AS (
    SELECT * FROM estimate_price(p_listing_id, p_radius_km, p_size_tol, p_min_comps, p_living)
), r AS (
    SELECT * FROM refurb_estimate(p_listing_id)
), v AS (
    SELECT e.asking_price,
           e.estimate,
           round(coalesce(p_value, e.estimate * (1 - p_sold_discount))) AS value,
           CASE WHEN NOT p_needs_refurb THEN 0
                WHEN p_refurb_cost IS NOT NULL THEN p_refurb_cost
                WHEN p_refurb_high THEN coalesce(r.high, 0)
                ELSE coalesce((r.low + r.high) / 2.0, 0) END AS refurb,
           CASE WHEN NOT p_needs_refurb THEN 'none'
                WHEN p_refurb_cost IS NOT NULL THEN 'passed'
                WHEN coalesce(r.findings, 0) > 0 THEN 'estimate'
                ELSE 'none' END AS refurb_from,
           p_needs_refurb AND p_refurb_cost IS NULL AND coalesce(r.provisional, false) AS refurb_provisional
    FROM (SELECT 1) one LEFT JOIN e ON true LEFT JOIN r ON true
), budget AS (                  -- what the price and its stamp duty may take together
    SELECT v.*, v.value - v.refurb - p_legal_fees - p_survey - p_margin AS for_price
    FROM v
), best AS (
    SELECT b.*,
           (SELECT max(g * 500)::numeric
            FROM generate_series(0, greatest(floor(b.for_price / 500), -1)::integer) g
            WHERE g * 500 + coalesce(p_stamp_duty, stamp_duty(g * 500, p_higher_rates, p_first_time_buyer))
                  <= b.for_price) AS max_offer
    FROM budget b
)
SELECT p_listing_id,
       best.asking_price,
       best.estimate,
       best.value,
       best.refurb,
       best.refurb_from,
       best.refurb_provisional,
       coalesce(p_stamp_duty, stamp_duty(best.max_offer, p_higher_rates, p_first_time_buyer)),
       p_legal_fees,
       p_survey,
       p_margin,
       best.max_offer + coalesce(p_stamp_duty, stamp_duty(best.max_offer, p_higher_rates, p_first_time_buyer))
           + best.refurb + p_legal_fees + p_survey,
       best.max_offer,
       floor(best.max_offer * (1 - p_opening_gap) / 1000) * 1000,
       round(100 * (best.asking_price::numeric / NULLIF(best.max_offer, 0) - 1), 1)
FROM best;
$$;
