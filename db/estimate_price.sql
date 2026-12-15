-- A listing's price from similar-size listings near it: ad-hoc valuation,
-- not used by the pipeline. Create the functions once (psql -f, or run the
-- file in DataGrip), then:
--
--   SELECT * FROM neighbour_comps('93547062', 1.0) ORDER BY price_per_m2;  -- the comparables
--   SELECT * FROM estimate_price('93547062');                              -- the estimate
--   SELECT * FROM estimate_price('93547062', 2.0, 0.25);                   -- a search of your own
--   SELECT * FROM estimate_price('93547062', p_living => false);           -- by total area instead
--   SELECT * FROM offer_price('93547062', p_refurb_cost => 27000);          -- the most to offer (below)
--   SELECT * FROM refurb_estimate('93547062');                             -- the works its viewings found
--
-- A house's area is the one its plans give it, as the location rule
-- settles it (v_plan_sizes, Alembic 047): by default the living area, the
-- total less the garage and porch (Alembic 043), as an EPC or a surveyor
-- measures; p_living => false takes the total. Where the plans settle no
-- area, the agent's size counts instead (area_from says which); a house
-- with neither is left out. Prices are asking prices.
--
-- estimate_price looks for comparables within 1 km and 15% of the area;
-- with fewer than p_min_comps it widens the search to 2 km and 25%, then
-- 3 km and 25%, and says which it used (radius_km, size_tol). A radius or
-- a tolerance passed searches that once.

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
    total_sqft      integer,    -- the size its plans give it, or NULL
    living_sqft     integer,    -- the living area its plans give it, or NULL
    m2              numeric,    -- of the area chosen
    price_per_m2    numeric,
    distance_km     numeric,
    url             text,
    area_from       text        -- plan, or agent: the agent's size, the plans settling none
) LANGUAGE sql STABLE AS $$
WITH area AS (
    SELECT s.*,
           ps.size_sqft   AS plan_total,
           ps.living_sqft AS plan_living,
           coalesce(CASE WHEN p_living THEN ps.living_sqft ELSE ps.size_sqft END,
                    NULLIF(s.size, 0))::numeric AS sqft,
           CASE WHEN (CASE WHEN p_living THEN ps.living_sqft ELSE ps.size_sqft END) IS NOT NULL THEN 'plan'
                WHEN s.size > 0 THEN 'agent' END AS area_from
    FROM properties_summary s
    LEFT JOIN v_plan_sizes ps ON ps.listing_id = s.listing_id
), me AS (
    SELECT a.latitude, a.longitude, a.offer_type, a.dwelling_id, a.sqft
    FROM area a
    WHERE a.listing_id = p_listing_id AND a.sqft IS NOT NULL
), near AS (
    SELECT p.listing_id, p.dwelling_id, p.display_address, p.property_type,
           p.bedrooms, p.price, p.status, p.url, p.created_at,
           p.plan_total, p.plan_living, p.sqft, p.area_from,
           6371 * 2 * asin(sqrt(
               power(sin(radians(p.latitude - me.latitude) / 2), 2)
               + cos(radians(me.latitude)) * cos(radians(p.latitude))
               * power(sin(radians(p.longitude - me.longitude) / 2), 2))) AS km
    FROM area p
    CROSS JOIN me
    WHERE p.listing_id <> p_listing_id
      AND p.offer_type IS NOT DISTINCT FROM me.offer_type          -- sales with sales
      AND (me.dwelling_id IS NULL
           OR p.dwelling_id IS DISTINCT FROM me.dwelling_id)        -- not the same house
      AND p.price > 0
      AND p.sqft BETWEEN me.sqft * (1 - p_size_tol) AND me.sqft * (1 + p_size_tol)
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
       n.plan_total,
       n.plan_living,
       round(n.sqft / 10.764, 1),
       round(n.price / (n.sqft / 10.764)),
       round(n.km::numeric, 2),
       n.url,
       n.area_from
FROM near n
WHERE n.km <= p_radius_km
ORDER BY coalesce(n.dwelling_id::text, n.listing_id), n.created_at DESC;  -- latest listing
$$;


CREATE FUNCTION estimate_price(
    p_listing_id text,
    p_radius_km  double precision DEFAULT NULL,  -- NULL: 1 km, widened when too few
    p_size_tol   double precision DEFAULT NULL,  -- NULL: 0.15, widened when too few
    p_min_comps  integer          DEFAULT 3,     -- fewer comparables: no estimate
    p_living     boolean          DEFAULT true
) RETURNS TABLE (
    listing_id          text,
    asking_price        bigint,
    total_m2            numeric,   -- the size its plans give it, or NULL
    living_m2           numeric,   -- the living area its plans give it, or NULL
    comps               integer,
    median_price_per_m2 numeric,
    estimate            numeric,   -- median £/m² × the listing's area
    estimate_low        numeric,   -- 25th percentile £/m² × area
    estimate_high       numeric,   -- 75th percentile £/m² × area
    asking_vs_estimate  numeric,   -- % the asking price is above (+) or below (-) the estimate
    area_m2             numeric,   -- the area valued
    area_from           text,      -- plan, or agent: the agent's size, the plans settling none
    radius_km           double precision,  -- the search that gave the comparables
    size_tol            double precision
) LANGUAGE sql STABLE AS $$
WITH me AS (
    SELECT s.price,
           ps.size_sqft / 10.764   AS total_m2,
           ps.living_sqft / 10.764 AS living_m2,
           coalesce(CASE WHEN p_living THEN ps.living_sqft ELSE ps.size_sqft END,
                    NULLIF(s.size, 0))::numeric / 10.764 AS m2,
           CASE WHEN (CASE WHEN p_living THEN ps.living_sqft ELSE ps.size_sqft END) IS NOT NULL THEN 'plan'
                WHEN s.size > 0 THEN 'agent' END AS area_from
    FROM properties_summary s
    LEFT JOIN v_plan_sizes ps ON ps.listing_id = s.listing_id
    WHERE s.listing_id = p_listing_id
), steps (step, km, tol) AS (
    SELECT * FROM (VALUES (1, 1.0::float8, 0.15::float8), (2, 2.0, 0.25), (3, 3.0, 0.25)) v
    WHERE p_radius_km IS NULL AND p_size_tol IS NULL
    UNION ALL
    SELECT 1, coalesce(p_radius_km, 1.0), coalesce(p_size_tol, 0.15)
    WHERE p_radius_km IS NOT NULL OR p_size_tol IS NOT NULL
), tried AS (
    SELECT s.step, s.km, s.tol, c.*
    FROM steps s
    CROSS JOIN LATERAL (
        SELECT count(*)::int AS n,
               percentile_cont(0.25) WITHIN GROUP (ORDER BY nc.price_per_m2) AS q1,
               percentile_cont(0.50) WITHIN GROUP (ORDER BY nc.price_per_m2) AS q2,
               percentile_cont(0.75) WITHIN GROUP (ORDER BY nc.price_per_m2) AS q3
        FROM neighbour_comps(p_listing_id, s.km, s.tol, p_living) nc
    ) c
), c AS (                       -- the first search with enough, else the widest
    SELECT * FROM tried
    ORDER BY tried.n >= p_min_comps DESC,
             CASE WHEN tried.n >= p_min_comps THEN tried.step ELSE -tried.step END
    LIMIT 1
), ok AS (
    SELECT c.n, c.km, c.tol, me.price, me.total_m2, me.living_m2, me.m2, me.area_from,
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
       round((100 * (ok.price / (ok.q2 * ok.m2) - 1))::numeric, 1),
       round(ok.m2, 1),
       ok.area_from,
       ok.km,
       ok.tol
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
    p_radius_km        double precision DEFAULT NULL,    -- NULL: widened when too few (estimate_price)
    p_size_tol         double precision DEFAULT NULL,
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
    asking_vs_max   numeric,    -- % the asking price is above (+) or below (-) max_offer
    comps           integer,    -- the estimate's comparables, and the search that found them
    radius_km       double precision,
    size_tol        double precision,
    area_from       text        -- plan, or agent: the agent's size, the plans settling none
) LANGUAGE sql STABLE AS $$
WITH e AS (
    SELECT * FROM estimate_price(p_listing_id, p_radius_km, p_size_tol, p_min_comps, p_living)
), r AS (
    SELECT * FROM refurb_estimate(p_listing_id)
), v AS (
    SELECT e.asking_price,
           e.estimate,
           e.comps, e.radius_km, e.size_tol, e.area_from,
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
       round(100 * (best.asking_price::numeric / NULLIF(best.max_offer, 0) - 1), 1),
       best.comps,
       best.radius_km,
       best.size_tol,
       best.area_from
FROM best;
$$;
