-- A listing's price from similar-size listings near it: ad-hoc valuation,
-- not used by the pipeline. Create the functions once (psql -f, or run the
-- file in DataGrip), then:
--
--   SELECT * FROM neighbour_comps('93547062', 1.0) ORDER BY price_per_m2;  -- the comparables for sale
--   SELECT * FROM sold_comps('93547062');                                  -- the sales near it
--   SELECT * FROM estimate_price('93547062');                              -- the estimate
--   SELECT * FROM estimate_price('93547062', 2.0, 0.25);                   -- a search of your own
--   SELECT * FROM estimate_price('93547062', p_living => false);           -- by total area instead
--   SELECT * FROM estimate_price('93547062', p_street_cap => 1.1);         -- at most 1.1 × its street's highest
--   SELECT * FROM estimate_price('93547062', p_own_certificate => false);  -- at its plan's area, not its EPC's
--   SELECT * FROM estimate_price('93547062', p_certificate_type => true);  -- mid-terraces by their EPC's form
--   SELECT * FROM estimate_price('93547062', p_typical_garage => false);   -- an unsized garage left in
--   SELECT * FROM estimate_price('93547062', p_age_scale => 25);           -- by the sales near its age first
--   SELECT * FROM house_built('93547062');                                 -- when it was built, and what says so
--   SELECT * FROM offer_price('93547062', p_refurb_cost => 27000);          -- the most to offer (below)
--   SELECT * FROM refurb_estimate('93547062');                             -- the works its viewings found
--
-- A house's area is the one its plans give it, as the location rule
-- settles it (v_plan_sizes, Alembic 047): by default the living area, the
-- total less the garage and porch (Alembic 043), as an EPC or a surveyor
-- measures; p_living => false takes the total. Where the plans settle no
-- area, the agent's size counts instead (area_from says which); a house
-- with neither is left out. A house whose own certificate is known
-- (dwellings.epc_certificate_id, FR-12.17) is valued at its floor area
-- instead (area_from 'own certificate'), in the sales' own measure, so
-- p_area_factor and p_area_cap leave it as it is; certificate_m2 gives
-- it, lodged by the day valued, even when another area is valued.
-- p_own_certificate => false values from the plans as before.
--
-- A plan that names a garage without its size leaves the garage in the
-- living area (listing_floorplans.living_area_exact false), or in it
-- unsaid when only the room graph saw one: in December 2026 that was 72 of
-- 1,522 homes, their plans about 10% over their certificates, and five
-- that sold were valued about 11% too high. garage_to_take_off gives the
-- typical garage to take off such a plan (FR-12.19), the median of the
-- garages plans do give sizes for: area_from 'plan less garage', garage_m2
-- what was taken off. p_typical_garage => false leaves it in. The stored
-- living area is left as it is, as listings are matched by it (FR-4.14).
--
-- A plan that counts a garden office or another building apart from the
-- house has it taken off too (FR-12.21, outbuilding_m2): a certificate
-- leaves it out, and one of 9.6 m² valued a two-bedroom house of 49 m² a
-- fifth too high. area_from is then 'plan less outbuilding', and
-- outbuilding_m2 what was taken off.
--
-- A flat an agent lists as a house ("top-floor apartment", listed semi-
-- detached) is valued from flats' sales (FR-12.22, described_as_flat).
--
-- estimate_price values a house from what similar houses near it sold for
-- (sold_comps, FR-12.4, FR-12.5) when it finds at least p_min_comps, and
-- from asking prices (neighbour_comps) otherwise; basis says which, and
-- sold_comps and asking_comps how many of each it found. A sale's area is
-- its Energy Performance Certificate's total floor area (FR-12.2), which
-- leaves a garage out, so the living area is the like-for-like one. Sales
-- are category A, of the house's type (listing_sale_type: p_type, else the
-- one set on the house by hand, the listing's, another listing's of the
-- house, or its description's) and
-- from the last 24 months, their prices brought to today by the UK House
-- Price Index (FR-12.6), the estimate and its range their weighted
-- quartiles: nearer sales weigh more, and a sale on the house's own street
-- or in its postcode counts double (FR-12.7). Each search looks within 1 km and 15% of the area first;
-- with fewer than p_min_comps it widens to 2 km and 25%, then 3 km and
-- 25%, and says which it used (radius_km, size_tol). A radius or a
-- tolerance passed searches that once.
--
-- For the backtest (manage_sold_prices.py backtest) both value a house as
-- at a past date, p_as_of: only sales before it, brought to its month of
-- the index. p_area_factor converts the house's area to the certificates'
-- measure before the sales are searched and the estimate made from them,
-- as a floorplan's area is not an EPC's (0.95: the EPC's is 5% smaller);
-- an estimate from asking prices compares plans with plans, and is not
-- converted.
--
-- p_area_m2 values the house at an area given in the certificates'
-- measure instead of its own (its own EPC's, say; area_from given), as is.
-- A house whose listings give no area is valued at the usual area of
-- houses like it (typical_area): by the certificates of its own postcode
-- (certificate_area; area_from certificates), else of houses for sale near
-- it (area_from typical), its range from that area's quartiles: the
-- backtest found these no further from the prices houses sold for than
-- listed areas (manage_sold_prices.py backtest, December 2026).
-- p_certificate_area => false takes the listings' only, p_typical_area =>
-- false leaves such a house unvalued, as before. The usual area (typical_m2) is returned for any
-- house, to show a listed area far from it. A listed area above
-- p_area_cap (1.2) times the usual one is valued at the cap (area_from
-- capped): the backtest found such areas 20% too high, and 13% capped,
-- with no other house changed; p_area_cap => NULL values them as listed.
--
-- p_trend carries the House Price Index on past its latest month to the
-- day valued, at the pace the area's index moved over its last 6 months
-- (at most 6 months on): the index lags the market by its publication
-- and by completions, so in a falling market sales brought only to its
-- latest month stay too high. Valued as at a past day (p_as_of), the
-- index is read as published by then: its months up to 2 months before.
--
-- An estimate from sales is calibrated (FR-12.12): times the median of
-- what houses sold for over their estimates in the backtest, stored by
-- manage_sold_prices.py backtest --calibrate as the setting
-- valuation.calibration (0.5 to 1.5; none stored: 1). The backtest of
-- December 2026 found estimates a steady 7% above the prices, quarter
-- after quarter, and a factor fitted on the earlier half of the houses
-- took the later half's bias to about nothing. p_calibration passes
-- another (1: none); calibration says the factor applied. The range is
-- calibrated with it; median_price_per_m2 stays the sales' own.
--
-- p_estate (FR-12.13) moves an estimate from sales toward the level of the
-- sales right next to the house: those on its street or in its postcode,
-- or within p_estate_km, among the comparables. Their weighted median
-- £/m² over all the comparables', raised to n / (n + p_estate_k) for n of
-- them, multiplies the estimate and its range (estate_factor): one sale
-- next door moves it a quarter of the way, three half. A house on an
-- estate that sells below the streets around it is valued nearer its
-- neighbours' prices than the 1 km median.
--
-- expected_price (FR-12.14) is what the house is likely to sell for: its
-- asking price moved toward the uncalibrated estimate from sales,
-- asking × shift × (estimate / asking)^weight, the weight and shift fitted
-- by the backtest on what houses sold for and stored as the settings
-- valuation.sale_weight and valuation.sale_shift (backtest --calibrate;
-- none stored: 0 and 1, the asking price itself). The agent's price
-- carries what the model cannot see (condition, a busy road, the
-- construction), so it is the better guide to a sale; the estimate stays
-- the independent check. NULL for an estimate from asking prices.
--
-- condition, layout, construction and use (FR-12.15) are what the house's
-- descriptions name (house_condition): the works its condition needs,
-- cost_per_m2 × the area valued, raised by the setting
-- valuation.works_inflation (5% a year) from the day the dictionary priced
-- it to the day valued; what a layout such as a "2+1" takes off; and the
-- share of the estimate a non-standard construction, or a house converted
-- to flats or let as an HMO (use), takes off. p_works
-- passes the works' whole amount, or p_works_per_m2 their rate, instead
-- of the dictionary's (works_from passed), also for a house whose
-- descriptions name none. The estimate stays the value of a house in the
-- state, construction and use of the sales it is made from; value_as_is
-- is it less all four. offer_price takes the works off when no viewing
-- has found any, and the layout's, construction's and use's off the
-- value.
--
-- street_sales, street_median and street_high (FR-12.16) are what houses
-- on its own street sold for: every house but a flat, of any type and
-- size, category A, in the 5 years before the day valued, within 1 km of
-- its pin (a street of the same name elsewhere is another street), each
-- at today's prices by the House Price Index as the comparables are. The
-- comparables are houses of its own type and size within 1 km, so a house
-- on a street that sells below the streets around it, or one whose area
-- takes in an attic room on a street of small terraces, can be valued
-- above anything its street has fetched: in December 2026 a 133 m² semi
-- on a street of terraces came to £485,000 from 14 semis within 1 km,
-- where the street's houses sold for £285,000 to £375,000 and it went at
-- auction for £290,000. p_street_cap caps an estimate from sales, as
-- calibrated, at that multiple of the street's highest sale, with at
-- least 3 sold there (street_factor what it multiplied the estimate, its
-- range, the shares and the expected price by; 1 otherwise). Off by
-- default: backtest --street-cap measures it, and reports how the houses
-- valued above their street's highest sale sold.
--
-- p_certificate_type (FR-12.18) takes a sale registered as detached or
-- semi-detached whose certificate says mid-terrace for a terraced one, in
-- sold_comps too: the register's type is what the conveyancer wrote, and a
-- house in the middle of a terrace of four was registered semi-detached.
-- Only that counts: a semi-detached house and an end of terrace are often
-- one house by two names. Off by default: backtest --certificate-type
-- measures it.
--
-- p_age_scale (FR-12.20) counts each sale by how near its house's age is
-- to this one's: its weight × exp(-years apart / p_age_scale), so with 25
-- a house 10 years older counts two thirds, one 50 years older an eighth
-- and a Victorian terrace against a house of 2010 a hundredth. The search,
-- by distance, type and area, stays as it is; what the sales near it in
-- age fetched per m² decides within it, and where every sale is as far
-- from it in age, or its own age is not known, nothing changes. A sale
-- whose age is not known counts as one 50 years apart. built_year is when
-- the house was built, by house_built (built_from what says so) or
-- p_built_year. In December 2026 a house of 2010 was valued at £288,000
-- from 132 sales, nearly all Victorian terraces, where the houses of its
-- own development pointed to £325,000 to £345,000. Off by default (NULL):
-- backtest --age measures it.
--
-- The asking prices near a house (neighbour_comps) are searched only when
-- too few sales are found; asking_comps is NULL when they were not.

DROP FUNCTION IF EXISTS estimate_price(text, double precision, double precision, integer);
DROP FUNCTION IF EXISTS estimate_price(text, double precision, double precision, integer, boolean);
DROP FUNCTION IF EXISTS estimate_price(text, double precision, double precision, integer, boolean, text);
DROP FUNCTION IF EXISTS estimate_price(text, double precision, double precision, integer, boolean, text, date, numeric);
DROP FUNCTION IF EXISTS estimate_price(text, double precision, double precision, integer, boolean, text, date, numeric,
                                       numeric, boolean);
DROP FUNCTION IF EXISTS estimate_price(text, double precision, double precision, integer, boolean, text, date, numeric,
                                       numeric, boolean, numeric);
DROP FUNCTION IF EXISTS estimate_price(text, double precision, double precision, integer, boolean, text, date, numeric,
                                       numeric, boolean, numeric, boolean);
DROP FUNCTION IF EXISTS estimate_price(text, double precision, double precision, integer, boolean, text, date, numeric,
                                       numeric, boolean, numeric, boolean, numeric);
DROP FUNCTION IF EXISTS estimate_price(text, double precision, double precision, integer, boolean, text, date, numeric,
                                       numeric, boolean, numeric, boolean, numeric, boolean, double precision,
                                       numeric);
DROP FUNCTION IF EXISTS estimate_price(text, double precision, double precision, integer, boolean, text, date, numeric,
                                       numeric, boolean, numeric, boolean, numeric, boolean, double precision,
                                       numeric, numeric, numeric);
DROP FUNCTION IF EXISTS estimate_price(text, double precision, double precision, integer, boolean, text, date, numeric,
                                       numeric, boolean, numeric, boolean, numeric, boolean, double precision,
                                       numeric, numeric, numeric, boolean);
DROP FUNCTION IF EXISTS estimate_price(text, double precision, double precision, integer, boolean, text, date, numeric,
                                       numeric, boolean, numeric, boolean, numeric, boolean, double precision,
                                       numeric, numeric, numeric, boolean, numeric);
DROP FUNCTION IF EXISTS estimate_price(text, double precision, double precision, integer, boolean, text, date, numeric,
                                       numeric, boolean, numeric, boolean, numeric, boolean, double precision,
                                       numeric, numeric, numeric, boolean, numeric, boolean);
DROP FUNCTION IF EXISTS estimate_price(text, double precision, double precision, integer, boolean, text, date, numeric,
                                       numeric, boolean, numeric, boolean, numeric, boolean, double precision,
                                       numeric, numeric, numeric, boolean, numeric, boolean, boolean);
DROP FUNCTION IF EXISTS estimate_price(text, double precision, double precision, integer, boolean, text, date, numeric,
                                       numeric, boolean, numeric, boolean, numeric, boolean, double precision,
                                       numeric, numeric, numeric, boolean, numeric, boolean, boolean, boolean);
DROP FUNCTION IF EXISTS estimate_price(text, double precision, double precision, integer, boolean, text, date, numeric,
                                       numeric, boolean, numeric, boolean, numeric, boolean, double precision,
                                       numeric, numeric, numeric, boolean, numeric, boolean, boolean, boolean,
                                       numeric, integer);
DROP FUNCTION IF EXISTS garage_to_take_off(text);
DROP FUNCTION IF EXISTS outbuilding_m2(text);
DROP FUNCTION IF EXISTS typical_garage_m2();
DROP FUNCTION IF EXISTS sold_comps(text, double precision, double precision, integer, boolean, text, integer);
DROP FUNCTION IF EXISTS sold_comps(text, double precision, double precision, integer, boolean, text, integer, date,
                                   numeric);
DROP FUNCTION IF EXISTS sold_comps(text, double precision, double precision, integer, boolean, text, integer, date,
                                   numeric, numeric);
DROP FUNCTION IF EXISTS sold_comps(text, double precision, double precision, integer, boolean, text, integer, date,
                                   numeric, numeric, boolean);
DROP FUNCTION IF EXISTS sold_comps(text, double precision, double precision, integer, boolean, text, integer, date,
                                   numeric, numeric, boolean, boolean);
DROP FUNCTION IF EXISTS sold_comps(text, double precision, double precision, integer, boolean, text, integer, date,
                                   numeric, numeric, boolean, boolean, numeric, integer);
DROP FUNCTION IF EXISTS house_built(text);
DROP FUNCTION IF EXISTS built_from_description(text);
DROP FUNCTION IF EXISTS certificate_form(text, text);
DROP FUNCTION IF EXISTS typical_area(text, boolean, text, integer);
DROP FUNCTION IF EXISTS typical_area(text, boolean, text, integer, boolean);
DROP FUNCTION IF EXISTS certificate_area(text, text, integer);
DROP FUNCTION IF EXISTS land_registry_type(text);
DROP FUNCTION IF EXISTS street_key(text);
DROP FUNCTION IF EXISTS listing_sale_type(text, text);
DROP FUNCTION IF EXISTS type_from_description(text);
DROP FUNCTION IF EXISTS described_as_flat(text);
DROP FUNCTION IF EXISTS neighbour_comps(text, double precision, double precision);
DROP FUNCTION IF EXISTS neighbour_comps(text, double precision, double precision, boolean);

-- apply_place_transition (db/migrate_place_transitions.sql) returns at
-- most one row, but a PL/pgSQL function is estimated at 1,000: the two in
-- properties_summary made the planner expect a million rows a house, so
-- every valuation cost millions and was compiled by JIT, about 3.7 s a
-- query. Loaded as postgres, this sets its estimate to the one row.
DO $$
DECLARE f regprocedure;
BEGIN
    FOR f IN SELECT oid::regprocedure FROM pg_proc WHERE proname = 'apply_place_transition' AND prorows > 1 LOOP
        EXECUTE format('ALTER FUNCTION %s ROWS 1', f);
    END LOOP;
END $$;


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


-- The Land Registry's property type of a listing's: D detached, S semi-
-- detached, T terraced (an end of terrace, a mews or a town house too), F a
-- flat or maisonette. NULL for a type that names none, such as a bungalow,
-- a cottage or a house: pass p_type for those.
CREATE FUNCTION land_registry_type(p_name text) RETURNS text LANGUAGE sql IMMUTABLE AS $$
SELECT CASE
    WHEN t ~ '(flat|apartment|maisonette|studio|penthouse)' THEN 'F'
    WHEN t ~ 'semi' THEN 'S'
    WHEN t ~ '(terrace|mews|town ?house)' THEN 'T'
    WHEN t ~ 'detached' THEN 'D'
END
FROM (SELECT lower(p_name) AS t) x
$$;


-- The house's type as its description gives it, where the listing's type
-- names none ("House", "Bungalow", or no type at all): the first place the
-- text calls it detached, semi-detached or terraced, with up to three
-- words before what it is ("a three bedroom semi-detached family home",
-- "an end of terrace Victorian cottage"). A detached garage, annexe or
-- workshop is not the house, and a roof terrace is not a terraced house:
-- a bare "terrace" counts only right before house, home or cottage.
CREATE FUNCTION type_from_description(p_description text) RETURNS text LANGUAGE sql IMMUTABLE AS $$
SELECT CASE
    WHEN w ~ '^semi' THEN 'S'
    WHEN w ~ 'detached' THEN 'D'
    WHEN w ~ 'terrace' THEN 'T'
END
FROM (SELECT coalesce(m[1], m[2]) AS w
      FROM (SELECT regexp_match(lower(p_description),
          '\m(?:(semi[- ]?detached|link[- ]?detached|detached|end[- ]of[- ]terrace|end[- ]terraced?'
          '|mid[- ]terraced?|terraced)[\s,-]+'
          '(?:(?!garages?\M|annexe?\M|outbuildings?\M|workshops?\M|studios?\M|offices?\M|summer\M|gardens?\M'
          '|cabins?\M|sheds?\M|barns?\M|and\M|with\M|or\M|to\M|the\M|which\M|that\M|is\M|has\M|in\M|on\M|of\M)'
          '[a-z0-9]+[\s,-]+){0,3}'
          '|(terrace)\s+)'
          '(?:house|home|bungalow|property|cottage|residence|chalet|dormer|villa|townhouse|dwelling)s?\M') AS m) x
     ) y
$$;


-- Whether a description is a flat's (FR-12.22): "a spacious top-floor
-- apartment", "this beautifully presented flat". A house that has been, or
-- could be, made into flats is none, nor is one with a flat roof or an
-- annexe: a text that speaks of several flats, or of flats on two floors,
-- is taken for a house's.
CREATE FUNCTION described_as_flat(p_description text) RETURNS boolean LANGUAGE sql IMMUTABLE AS $$
WITH t AS (
    SELECT regexp_replace(lower(regexp_replace(p_description, '([a-z0-9])([A-Z])', '\1 \2', 'g')), '\s+', ' ', 'g') AS d
), floors AS (
    SELECT DISTINCT m[1] AS floor
    FROM t, regexp_matches(t.d, '\m(top|ground|first|second|third|fourth|upper|lower|raised)[ -]floor '
                                '(?:(?!(?:and|or|with|to|the|of|house|near|landing|wc|cloakroom|bathroom|shower|extension)\M)[a-z0-9-]+,? ){0,3}(?:apartment|flat|maisonette)\M'
                                '(?! (?:roof|garden|lawn|blocks?|above|below))', 'g') m
)
SELECT coalesce((
    SELECT (SELECT count(*) FROM floors WHERE floor NOT IN ('upper', 'lower')) <= 1
           AND (EXISTS (SELECT 1 FROM floors)
                OR t.d ~ ('\mthis (?:(?!(?:house|home|property|building|terrace|cottage|is|has|was|with|and|or|to|the|that|of'
                          '|into|as|a|an|in|on|for|which)\M)[a-z0-9-]+,? ){0,5}(?:apartment|flat|maisonette)\M'
                          '(?! (?:roof|front|fronted|garden|lawn|screen|plot|blocks?|above|below))'))
           AND t.d !~ ('\m(?:flats|apartments|maisonettes|annexe?|hmo)\M.{0,40}\m(?:income|let|rent|tenan|convert|potential)'
                       '|\mconver(?:t|ted|sion|ting) (?:in)?to\M.{0,30}\m(?:flats|apartments)\M'
                       '|\m(?:two|three|four|five|[2-9]|both|separate|self[- ]contained) (?:[a-z0-9-]+ ){0,3}'
                       '(?:flats|apartments|maisonettes)\M')
    FROM t WHERE t.d IS NOT NULL), false)
$$;


-- The Land Registry type to search a listing's sales by, and where it came
-- from: given (p_type), set on the house by hand (dwellings.sale_type,
-- Alembic 053, manage_sold_prices.py type; O, other, for a house not to
-- value from house sales), F where its description is a flat's whatever
-- its type (described_as_flat), its listing's type
-- (land_registry_type), the type of another listing of the house, or the
-- house's descriptions, latest first. NULL when none says.
CREATE FUNCTION listing_sale_type(p_listing_id text, p_type text DEFAULT NULL)
RETURNS TABLE (kind text, kind_from text) LANGUAGE sql STABLE AS $$
SELECT t.kind, t.kind_from
FROM properties_summary s
CROSS JOIN LATERAL (
    SELECT upper(p_type) AS kind, 'given' AS kind_from, 1 AS o WHERE p_type IS NOT NULL
    UNION ALL
    SELECT (SELECT d.sale_type FROM dwellings d WHERE d.id = s.dwelling_id), 'house', 2
    UNION ALL
    SELECT 'F', 'described as a flat', 3
    WHERE land_registry_type(s.property_type) IS DISTINCT FROM 'F'
      AND (SELECT described_as_flat(ls.description) FROM listing_snapshots ls
           WHERE ls.listing_id = p_listing_id AND ls.description IS NOT NULL
           ORDER BY ls.created_at DESC LIMIT 1)
    UNION ALL
    SELECT land_registry_type(s.property_type), 'listing', 4
    UNION ALL
    SELECT (SELECT land_registry_type(pt.name)
            FROM listings l
            JOIN listing_snapshots ls ON ls.listing_id = l.listing_id
            JOIN property_types pt ON pt.id = ls.property_type_id
            WHERE l.dwelling_id = s.dwelling_id AND land_registry_type(pt.name) IS NOT NULL
            ORDER BY ls.created_at DESC LIMIT 1), 'another listing', 5
    UNION ALL
    SELECT (SELECT type_from_description(ls.description)
            FROM listings l
            JOIN listing_snapshots ls ON ls.listing_id = l.listing_id
            WHERE l.dwelling_id = s.dwelling_id AND type_from_description(ls.description) IS NOT NULL
            ORDER BY ls.created_at DESC LIMIT 1), 'description', 6
) t
WHERE s.listing_id = p_listing_id AND t.kind IS NOT NULL
ORDER BY t.o
LIMIT 1
$$;


-- A street name to compare a listing's with the Land Registry's: upper
-- case, no punctuation, its last word written out ("Tyle Rd" is TYLE ROAD,
-- "Chitty's Walk" CHITTYS WALK), as utils/address_parts.py compares them.
CREATE FUNCTION street_key(p_street text) RETURNS text LANGUAGE sql IMMUTABLE AS $$
SELECT CASE WHEN cardinality(w) = 0 THEN NULL ELSE array_to_string(
    w[1:cardinality(w) - 1] || CASE w[cardinality(w)]
        WHEN 'RD' THEN 'ROAD' WHEN 'ST' THEN 'STREET' WHEN 'AVE' THEN 'AVENUE' WHEN 'AV' THEN 'AVENUE'
        WHEN 'CL' THEN 'CLOSE' WHEN 'DR' THEN 'DRIVE' WHEN 'LN' THEN 'LANE' WHEN 'CRES' THEN 'CRESCENT'
        WHEN 'CRESC' THEN 'CRESCENT' WHEN 'GDNS' THEN 'GARDENS' WHEN 'CT' THEN 'COURT' WHEN 'PL' THEN 'PLACE'
        WHEN 'SQ' THEN 'SQUARE' WHEN 'TER' THEN 'TERRACE' WHEN 'TERR' THEN 'TERRACE' WHEN 'PK' THEN 'PARK'
        WHEN 'GRN' THEN 'GREEN' WHEN 'HL' THEN 'HILL' WHEN 'WY' THEN 'WAY' WHEN 'MWS' THEN 'MEWS'
        ELSE w[cardinality(w)] END, ' ') END
FROM (SELECT coalesce(regexp_split_to_array(nullif(trim(regexp_replace(
          regexp_replace(upper(p_street), '[''’]', '', 'g'), '[^A-Z0-9]+', ' ', 'g')), ''), ' '),
          '{}'::text[]) AS w) x
$$;


-- The usual area of a house like the listing's by the Energy Performance
-- Certificates around it (FR-12.10): the median floor area of the latest
-- certificate of each house (epc_certificates.kind, from its built form
-- and property type, Alembic 059) of its Land Registry type
-- (listing_sale_type) and, where both are known, of as many habitable
-- rooms as its bedrooms and one or two more, from the first of these to
-- hold at least p_min: on its own street in its postcode (scope street);
-- in its postcode (postcode); in its postcode, a semi-detached or terraced
-- house taking both (postcode, S and T: a listing and a certificate often
-- disagree on which an end house is); on its street in the other
-- postcodes of its sector, GU24 0 for GU24 0EH (street nearby), and so
-- with both (street nearby, S and T). m2_low and m2_high their quartiles.
-- An estate is built to a few sizes, often unlike the streets around it,
-- so these size a house better than listings 1 to 3 km away. The areas
-- are the certificates' measure. No row for a house with no full postcode,
-- of no type or a flat, or with too few like it: manage_sold_prices.py
-- areas reads the postcodes of listings without an area, and their
-- streets', for them.
CREATE FUNCTION certificate_area(
    p_listing_id text,
    p_type       text    DEFAULT NULL,   -- D, S or T; NULL: listing_sale_type
    p_min        integer DEFAULT 3
) RETURNS TABLE (
    m2           numeric,
    m2_low       numeric,
    m2_high      numeric,
    certificates integer,
    scope        text
) LANGUAGE sql STABLE AS $$
WITH me AS (
    SELECT upper(trim(d.postcode)) AS postcode, left(upper(trim(d.postcode)), -2) AS sector,
           street_key(d.street) AS street,
           NULLIF(regexp_replace(v.bedrooms::text, '[^0-9]', '', 'g'), '')::int AS beds,
           (SELECT t.kind FROM listing_sale_type(p_listing_id, p_type) t) AS kind
    FROM listings l
    JOIN dwellings d ON d.id = l.dwelling_id
    LEFT JOIN v_listing_latest v ON v.listing_id = l.listing_id
    WHERE l.listing_id = p_listing_id
      AND upper(trim(d.postcode)) ~ '^[A-Z]{1,2}[0-9][A-Z0-9]? [0-9][A-Z]{2}$'
), latest AS (                  -- each address of its sector once, by its latest certificate
    SELECT DISTINCT ON (c.postcode, coalesce(c.uprn, lower(concat_ws(',', c.address1, c.address2, c.address3,
                                                                     c.address4))))
           c.postcode, c.floor_m2, c.kind, c.habitable_rooms,
           ' ' || concat_ws(' | ', street_key(c.address1), street_key(c.address2), street_key(c.address3),
                            street_key(c.address4)) || ' ' AS words
    FROM me
    JOIN epc_certificates c ON left(c.postcode, -2) = me.sector     -- idx_epc_certificates_sector
    ORDER BY c.postcode, coalesce(c.uprn, lower(concat_ws(',', c.address1, c.address2, c.address3, c.address4))),
             c.lodged_on DESC NULLS LAST
), alike AS (
    SELECT l.floor_m2, l.postcode = me.postcode AS own, l.kind = me.kind AS same,
           coalesce(strpos(l.words, ' ' || me.street || ' ') > 0, false) AS on_street
    FROM latest l
    CROSS JOIN me
    WHERE me.kind IN ('D', 'S', 'T') AND l.floor_m2 > 0
      AND (l.kind = me.kind OR (me.kind IN ('S', 'T') AND l.kind IN ('S', 'T')))
      AND (l.habitable_rooms IS NULL OR me.beds IS NULL OR l.habitable_rooms BETWEEN me.beds + 1 AND me.beds + 2)
), tried AS (
    SELECT sc.scope, sc.o, count(a.floor_m2)::int AS n,
           percentile_cont(0.25) WITHIN GROUP (ORDER BY a.floor_m2) AS q1,
           percentile_cont(0.50) WITHIN GROUP (ORDER BY a.floor_m2) AS q2,
           percentile_cont(0.75) WITHIN GROUP (ORDER BY a.floor_m2) AS q3
    FROM (VALUES ('street', 1), ('postcode', 2), ('postcode, S and T', 3), ('street nearby', 4),
                 ('street nearby, S and T', 5)) sc (scope, o)
    LEFT JOIN alike a ON CASE sc.o WHEN 1 THEN a.own AND a.on_street AND a.same
                                   WHEN 2 THEN a.own AND a.same
                                   WHEN 3 THEN a.own
                                   WHEN 4 THEN a.on_street AND a.same
                                   ELSE a.on_street END
    GROUP BY sc.scope, sc.o
)
SELECT round(q2::numeric, 1), round(q1::numeric, 1), round(q3::numeric, 1), n, scope
FROM tried
WHERE n >= p_min
ORDER BY o
LIMIT 1;
$$;


-- The usual area of a house like the listing's: certificate_area's, from
-- the certificates around it (source its scope, in the certificates'
-- measure) unless p_certificates is false; else the median
-- of the areas the plans (or, without plans, the agents) give the other
-- houses for sale near it with as many bedrooms and of its Land Registry
-- type (listing_sale_type; theirs by land_registry_type), each house once
-- by the listing properties_summary shows for it (v_dwelling_latest, read
-- directly: through properties_summary's place lookups and ordering the
-- planner scanned every snapshot against every house, about 2 s a call),
-- within 1 km, else 2 km, else 3 km, wherever at least p_min are found
-- (source listings); m2_low and m2_high their quartiles, houses how many.
-- No row for a house of no type or no bedrooms, or with too few like it.
-- estimate_price values a house whose listings give no area at it, and
-- caps a listed area far above it (p_area_cap).
CREATE FUNCTION typical_area(
    p_listing_id text,
    p_living     boolean DEFAULT true,   -- living areas (true) or total areas (false)
    p_type       text    DEFAULT NULL,   -- D, S, T or F; NULL: listing_sale_type
    p_min        integer DEFAULT 5,
    p_certificates boolean DEFAULT true  -- the postcode's certificates first
) RETURNS TABLE (
    m2        numeric,
    m2_low    numeric,
    m2_high   numeric,
    houses    integer,
    radius_km double precision,
    source    text                       -- certificate_area's scope (street, postcode, ...) or listings
) LANGUAGE sql STABLE AS $$
WITH certificates AS (
    SELECT ca.* FROM certificate_area(p_listing_id, p_type) ca WHERE p_certificates
), me AS (
    SELECT s.latitude, s.longitude, s.dwelling_id, s.offer_type,
           NULLIF(regexp_replace(s.bedrooms::text, '[^0-9]', '', 'g'), '')::int AS beds,
           (SELECT t.kind FROM listing_sale_type(p_listing_id, p_type) t) AS kind
    FROM properties_summary s
    WHERE s.listing_id = p_listing_id
), near AS (                     -- one row a house: v_dwelling_latest's listing
    SELECT coalesce(CASE WHEN p_living THEN ps.living_sqft ELSE ps.size_sqft END,
                    NULLIF(p.size, 0))::numeric / 10.764 AS m2,
           6371 * 2 * asin(sqrt(
               power(sin(radians(p.latitude - me.latitude) / 2), 2)
               + cos(radians(me.latitude)) * cos(radians(p.latitude))
               * power(sin(radians(p.longitude - me.longitude) / 2), 2))) AS km
    FROM v_dwelling_latest dl
    JOIN listing_snapshots p ON p.id = dl.listing_snapshot_id
    CROSS JOIN me
    LEFT JOIN property_types pt ON pt.id = p.property_type_id
    LEFT JOIN offer_types ot ON ot.id = p.offer_type_id
    LEFT JOIN v_plan_sizes ps ON ps.listing_id = p.listing_id
    WHERE me.kind IN ('D', 'S', 'T', 'F')
      AND p.listing_id <> p_listing_id
      AND (me.dwelling_id IS NULL OR dl.dwelling_id IS DISTINCT FROM me.dwelling_id)   -- not the same house
      AND ot.name::text IS NOT DISTINCT FROM me.offer_type::text
      AND NULLIF(regexp_replace(p.bedrooms::text, '[^0-9]', '', 'g'), '')::int = me.beds
      AND land_registry_type(pt.name::text) = me.kind
      AND coalesce(CASE WHEN p_living THEN ps.living_sqft ELSE ps.size_sqft END, NULLIF(p.size, 0)) > 0
      -- cheap box first, exact distance below
      AND abs(p.latitude  - me.latitude)  < 3.0 / 111.0
      AND abs(p.longitude - me.longitude) < 3.0 / (111.0 * cos(radians(me.latitude)))
), tried AS (
    SELECT st.km, count(n.m2)::int AS n,
           percentile_cont(0.25) WITHIN GROUP (ORDER BY n.m2) AS q1,
           percentile_cont(0.50) WITHIN GROUP (ORDER BY n.m2) AS q2,
           percentile_cont(0.75) WITHIN GROUP (ORDER BY n.m2) AS q3
    FROM (VALUES (1.0::float8), (2.0), (3.0)) st (km)
    LEFT JOIN near n ON n.km <= st.km
    GROUP BY st.km
)
SELECT m2, m2_low, m2_high, houses, radius_km, source FROM (
    SELECT c.m2, c.m2_low, c.m2_high, c.certificates AS houses, NULL::float8 AS radius_km, c.scope AS source,
           0::float8 AS o
    FROM certificates c
    UNION ALL
    SELECT round(q2::numeric, 1), round(q1::numeric, 1), round(q3::numeric, 1), n, km, 'listings', km
    FROM tried
    WHERE n >= p_min
) found
ORDER BY o
LIMIT 1;
$$;


-- The usual garage (FR-12.19): the median of the garages the stored plans
-- give a size for, by the garage's printed area, else its dimensions, of 7
-- to 40 m² (a smaller one is a store, a larger a misread). 12.5 m², a
-- single garage of 5 by 2.5 m, with fewer than 20.
CREATE FUNCTION typical_garage_m2() RETURNS numeric LANGUAGE sql STABLE AS $$
WITH sized AS (
    SELECT coalesce(f.area_garage_sqft / 10.7639,
                    (SELECT sum((r->'size_m'->>0)::numeric * (r->'size_m'->>1)::numeric)
                     FROM jsonb_array_elements(CASE WHEN jsonb_typeof(f.rooms) = 'array' THEN f.rooms
                                                    ELSE '[]' END) r
                     WHERE r->>'kind' = 'garage' AND jsonb_typeof(r->'size_m') = 'array')) AS m2
    FROM listing_floorplans f
    WHERE f.area_garage_sqft IS NOT NULL OR f.rooms @> '[{"kind": "garage"}]'
)
SELECT CASE WHEN count(*) >= 20 THEN round((percentile_cont(0.5) WITHIN GROUP (ORDER BY m2))::numeric, 1)
            ELSE 12.5 END
FROM sized WHERE m2 BETWEEN 7 AND 40
$$;


-- The m² to take off a listing's living area for a garage its plans count
-- without giving its size (FR-12.19): one a plan names with no dimensions,
-- or only its room graph saw. NULL with no garage, one taken off already
-- (sized, or its area printed), a total that leaves it out or a sum of
-- rooms (its largest plan's), a garage converted to a room, and where it
-- would be over a quarter of the living area (a flat's, in a block). One in
-- a building apart whose size the room graph's model read (its apart) is
-- that size, not the typical one, up to 40%; NULL where the total leaves
-- the buildings apart out, or the settled size is the house's own plan's.
CREATE FUNCTION garage_to_take_off(p_listing_id text) RETURNS numeric LANGUAGE sql STABLE AS $$
WITH plans AS (
    SELECT f.*, CASE WHEN jsonb_typeof(f.rooms) = 'array' THEN f.rooms ELSE '[]' END AS named
    FROM listing_floorplans f WHERE f.listing_id = p_listing_id
), largest AS (
    SELECT area_source, area_excludes_garage, area_sqft, room_graph FROM plans
    WHERE area_sqft IS NOT NULL ORDER BY area_sqft DESC, image_key LIMIT 1
), garage AS (
    SELECT bool_or(p.area_garage_sqft IS NOT NULL OR EXISTS (
               SELECT 1 FROM jsonb_array_elements(p.named) r
               WHERE r->>'kind' = 'garage' AND jsonb_typeof(r->'size_m') = 'array')) AS sized,
           bool_or(EXISTS (
               SELECT 1 FROM jsonb_array_elements(p.named) r
               WHERE r->>'kind' = 'garage' AND coalesce(r->>'name', '') !~* 'conver|former')
           OR EXISTS (
               SELECT 1
               FROM jsonb_array_elements(CASE WHEN jsonb_typeof(p.room_graph->'floors') = 'array'
                                              THEN p.room_graph->'floors' ELSE '[]' END) fl,
                    jsonb_array_elements_text(CASE WHEN jsonb_typeof(fl->'rooms') = 'array'
                                                   THEN fl->'rooms' ELSE '[]' END) room
               WHERE room ~* 'garage|car ?port' AND room !~* 'conver|former')) AS there
    FROM plans p
), apart AS (                   -- garages in a building apart, as the room graph's model read them
    SELECT count(*) > 0 AS there,
           sum((r->'size_m'->>0)::numeric * (r->'size_m'->>1)::numeric) AS m2,
           coalesce(bool_and(jsonb_typeof(r->'size_m') = 'array'), false) AS sized
    FROM largest l,
         jsonb_array_elements(CASE WHEN jsonb_typeof(l.room_graph->'apart') = 'array'
                                   THEN l.room_graph->'apart' ELSE '[]' END) r
    WHERE r->>'room' ~* 'garage|car ?port' AND r->>'room' !~* 'conver|former'
)
SELECT round(t.m2, 1)
FROM largest l
CROSS JOIN garage g
CROSS JOIN apart a
JOIN v_plan_sizes ps ON ps.listing_id = p_listing_id
CROSS JOIN LATERAL (SELECT CASE WHEN a.sized THEN a.m2 ELSE typical_garage_m2() END AS m2
                    WHERE g.there AND NOT g.sized) t
WHERE l.area_source = 'TOTAL' AND NOT coalesce(l.area_excludes_garage, false)
  AND NOT (a.there AND (coalesce(l.room_graph->>'apart_counted', '') = 'no' OR ps.size_sqft < 0.98 * l.area_sqft))
  AND t.m2 <= (CASE WHEN a.sized THEN 0.4 ELSE 0.25 END) * ps.living_sqft / 10.764
$$;


-- The m² of the buildings apart from the house that its plan counts
-- (FR-12.21): a garden office, a studio, an outbuilding. They are the rooms
-- the room graph's model read as apart, at the size it read on the plan
-- (room_graph's apart); else those on a floor of their own ("outbuilding",
-- "Building 2"), or named as one, at the size OCR read. A garage is
-- garage_to_take_off's. NULL with none, under 6 m² (a shed), over 40% of the
-- living area (no house then, or a misread), and where the area the house
-- is valued at has none in it:
--   - the plans' settled size is the house's own, smaller than the largest
--     plan's, which has the other building too;
--   - the plan prints the total with its parts besides, or says its total
--     leaves them out (room_graph's apart_counted: "no").
-- Where the plan does not say, the total is taken to count them, unless the
-- house without them would be smaller than its own rooms, or its own
-- certificate's area is nearer the total than the total without them.
CREATE FUNCTION outbuilding_m2(p_listing_id text) RETURNS numeric LANGUAGE sql STABLE AS $$
WITH plan AS (                  -- the plan its area is from: the largest
    SELECT CASE WHEN jsonb_typeof(f.rooms) = 'array' THEN f.rooms ELSE '[]' END AS rooms,
           CASE WHEN jsonb_typeof(f.room_graph->'floors') = 'array' THEN f.room_graph->'floors' ELSE '[]' END AS floors,
           CASE WHEN jsonb_typeof(f.room_graph->'apart') = 'array' THEN f.room_graph->'apart' ELSE '[]' END AS apart,
           coalesce(f.room_graph->>'apart_counted', 'not stated') AS counted,
           f.area_sqft, f.area_with_parts_sqft
    FROM listing_floorplans f
    WHERE f.listing_id = p_listing_id AND f.area_sqft IS NOT NULL
    ORDER BY f.area_sqft DESC, f.image_key LIMIT 1
), drawn AS (                   -- the graph's rooms, and whether they are in a building apart
    SELECT regexp_replace(lower(room), '[^a-z0-9]', '', 'g') AS key,
           coalesce(fl->>'floor', '') ~* ('out ?-?build|building ?[2-9]|external|summer ?house|log cabin'
                                          '|garden (office|room|studio|building)'
                                          '|detached (office|studio|building|room)') AS apart
    FROM plan p,
         jsonb_array_elements(p.floors) fl,
         jsonb_array_elements_text(CASE WHEN jsonb_typeof(fl->'rooms') = 'array' THEN fl->'rooms' ELSE '[]' END) room
), seen AS (                    -- the rooms apart the model read a size of
    SELECT regexp_replace(lower(r->>'room'), '[^a-z0-9]', '', 'g') AS key,
           r->>'room' ~* 'garage|car ?port|porch' AS garage,
           (r->'size_m'->>0)::numeric * (r->'size_m'->>1)::numeric AS m2
    FROM plan p, jsonb_array_elements(p.apart) r
    WHERE jsonb_typeof(r->'size_m') = 'array' AND jsonb_array_length(r->'size_m') = 2
), sized AS (                   -- the plan's rooms with their dimensions, and whether they are apart
    SELECT z.m2, z.was_seen,
           z.name ~* 'garden (office|studio)|summer ?house|out ?-?building|log cabin'
           OR (EXISTS (SELECT 1 FROM drawn d WHERE d.apart AND starts_with(d.key, z.key))
               AND NOT EXISTS (SELECT 1 FROM drawn d WHERE NOT d.apart AND starts_with(d.key, z.key))) AS apart
    FROM (
        SELECT r.name, r.m2, r.key,
               EXISTS (SELECT 1 FROM seen WHERE starts_with(seen.key, r.key) OR starts_with(r.key, seen.key)) AS was_seen
        FROM (
            SELECT r->>'name' AS name, regexp_replace(lower(r->>'name'), '[^a-z0-9]', '', 'g') AS key,
                   (r->'size_m'->>0)::numeric * (r->'size_m'->>1)::numeric AS m2
            FROM plan p, jsonb_array_elements(p.rooms) r
            WHERE coalesce(r->>'kind', '') NOT IN ('garage', 'porch') AND length(coalesce(r->>'name', '')) > 2
              AND jsonb_typeof(r->'size_m') = 'array' AND jsonb_array_length(r->'size_m') = 2
        ) r
    ) z
), found AS (
    SELECT (SELECT sum(m2) FROM (SELECT m2 FROM seen WHERE NOT garage
                                 UNION ALL
                                 SELECT m2 FROM sized WHERE apart AND NOT was_seen) rooms) AS m2,
           (SELECT sum(m2) FROM sized WHERE NOT apart AND NOT was_seen) AS house_rooms_m2
), house AS (
    SELECT ps.size_sqft, ps.living_sqft / 10.764 AS living_m2,
           ps.living_sqft / 10.764 - coalesce(garage_to_take_off(p_listing_id), 0) AS m2,
           (SELECT ec.floor_m2 FROM listings li
            JOIN dwellings d ON d.id = li.dwelling_id
            JOIN epc_certificates ec ON ec.certificate_id = d.epc_certificate_id
            WHERE li.listing_id = p_listing_id AND ec.floor_m2 > 0) AS certificate_m2
    FROM v_plan_sizes ps WHERE ps.listing_id = p_listing_id
)
SELECT round(f.m2, 1)
FROM found f
CROSS JOIN plan p
CROSS JOIN house h
WHERE f.m2 >= 6 AND f.m2 <= 0.4 * h.living_m2
  AND h.size_sqft >= 0.98 * p.area_sqft
  AND p.area_with_parts_sqft IS NULL
  AND (p.counted = 'yes'
       OR (p.counted <> 'no'
           AND h.m2 - f.m2 >= coalesce(f.house_rooms_m2, 0)
           AND coalesce(abs(h.m2 - f.m2 - h.certificate_m2) <= abs(h.m2 - h.certificate_m2), true)))
$$;


-- A certificate's house in words, from its built form and the D, S, T or F
-- they make (epc_certificates.kind): flat, detached, semi-detached,
-- mid-terrace or end-terrace, the register giving the form by name
-- ("Mid-Terrace", "Enclosed Mid-Terrace") or by its schemas' code. NULL
-- when it says neither.
CREATE FUNCTION certificate_form(p_built_form text, p_kind text) RETURNS text LANGUAGE sql IMMUTABLE AS $$
SELECT CASE
    WHEN p_kind = 'F' THEN 'flat'
    WHEN p_kind = 'D' THEN 'detached'
    WHEN p_kind = 'S' THEN 'semi-detached'
    WHEN p_kind = 'T' AND (f ~ 'mid' OR f IN ('4', '6')) THEN 'mid-terrace'
    WHEN p_kind = 'T' AND (f ~ 'end' OR f IN ('3', '5')) THEN 'end-terrace'
    WHEN p_kind = 'T' THEN 'terraced'
END
-- "Enclosed End-Terrace": the word enclosed is not the end
FROM (SELECT replace(lower(trim(p_built_form)), 'enclosed', '') AS f) x
$$;


-- The year a description says the house was built (FR-12.20): "built in
-- 2010", "constructed circa 1965"; a decade before what the house is,
-- "a 1930s semi-detached", its middle; "Victorian terrace" 1890,
-- "Edwardian home" 1905. Not an extension's, a garage's or a loft's year,
-- not a style ("Victorian style", "1930s-style"), and not "modern", which
-- is said of kitchens. NULL when it says none.
CREATE FUNCTION built_from_description(p_description text) RETURNS integer LANGUAGE sql IMMUTABLE AS $$
WITH t AS (
    SELECT regexp_replace(lower(p_description), '\s+', ' ', 'g') AS d
), y AS (
    SELECT coalesce(
        substring(d FROM '(?<!(?:extension|extended|loft|conservatory|garage|outbuilding|annexe|annex|kitchen|orangery|summer ?house|studio)[^.!;]{0,40})'
                         '\m(?:built|constructed)(?: (?:in|circa|c\.?|around|about|approximately|during|the|year)){0,3} ?((?:1[6-9]|20)[0-9]{2})\M(?!''?s\M)')::int,
        substring(d FROM '\m(1[89][0-9]0)''?s?[ ,]+(?!style)(?:[a-z''-]+[ ,]+){0,3}(?:built|semi|detached|terrace|terraced|house|home|bungalow|property)\M')::int + 5,
        CASE WHEN d ~ '\mvictorian\M(?![ -]?(?:style|inspired))[ ,]+(?:[a-z''-]+[ ,]+){0,3}(?:mid-terrace|end-terrace|terrace|terraced|house|home|property|semi|semi-detached|villa|cottage|townhouse|residence)\M'
             THEN 1890
             WHEN d ~ '\medwardian\M(?![ -]?(?:style|inspired))[ ,]+(?:[a-z''-]+[ ,]+){0,3}(?:mid-terrace|end-terrace|terrace|terraced|house|home|property|semi|semi-detached|villa|cottage|townhouse|residence)\M'
             THEN 1905 END) AS year
    FROM t
)
SELECT year FROM y WHERE year BETWEEN 1600 AND extract(year FROM current_date) + 1
$$;


-- When a listing's house was built (FR-12.20), and what says so
-- (built_from), from the first of these that does: its own certificate
-- (epc_certificates.built_year, Alembic 066: a year, or the middle of an
-- age band, 1890 for "before 1900"); the latest description of one of its
-- listings (built_from_description); its postcode's certificates, the
-- latest of each address, when at least 3 say and two thirds of them are
-- within 20 years of their middle one, as most postcodes were built
-- together. No row when none does.
CREATE FUNCTION house_built(p_listing_id text) RETURNS TABLE (
    built_year integer,
    built_from text             -- own certificate, description or postcode
) LANGUAGE sql STABLE AS $$
WITH me AS (
    SELECT l.dwelling_id, d.epc_certificate_id,
           CASE WHEN upper(trim(d.postcode)) ~ '^[A-Z]{1,2}[0-9][A-Z0-9]? [0-9][A-Z]{2}$'
                THEN upper(trim(d.postcode)) END AS postcode
    FROM listings l
    JOIN dwellings d ON d.id = l.dwelling_id
    WHERE l.listing_id = p_listing_id
), described AS (
    SELECT built_from_description(x.description) AS year, x.created_at
    FROM (SELECT DISTINCT ON (ls.listing_id) ls.description, ls.created_at
          FROM me
          JOIN listings l ON l.dwelling_id = me.dwelling_id
          JOIN listing_snapshots ls ON ls.listing_id = l.listing_id
          WHERE ls.description IS NOT NULL
          ORDER BY ls.listing_id, ls.created_at DESC) x
), around AS (                  -- each address of its postcode once, by its latest certificate that says
    SELECT DISTINCT ON (coalesce(c.uprn, lower(concat_ws(',', c.address1, c.address2, c.address3, c.address4))))
           c.built_year AS year
    FROM me
    JOIN epc_certificates c ON c.postcode = me.postcode AND c.built_year IS NOT NULL
    ORDER BY coalesce(c.uprn, lower(concat_ws(',', c.address1, c.address2, c.address3, c.address4))),
             c.lodged_on DESC NULLS LAST
), middle AS (
    SELECT percentile_disc(0.5) WITHIN GROUP (ORDER BY year) AS year, count(*) AS n FROM around
)
SELECT x.year::int, x.source
FROM (
    SELECT c.built_year AS year, 'own certificate' AS source, 1 AS o
    FROM me JOIN epc_certificates c ON c.certificate_id = me.epc_certificate_id
    UNION ALL
    (SELECT year, 'description', 2 FROM described WHERE year IS NOT NULL ORDER BY created_at DESC LIMIT 1)
    UNION ALL
    SELECT m.year, 'postcode', 3 FROM middle m
    WHERE m.n >= 3 AND 3 * (SELECT count(*) FROM around a WHERE abs(a.year - m.year) <= 20) >= 2 * m.n
) x
WHERE x.year IS NOT NULL
ORDER BY x.o
LIMIT 1
$$;


-- The sales near a house (FR-12.4): category A, of its property type, from
-- the last p_months, with a certificate's floor area within the tolerance
-- of the house's area, nearest first. With no radius or tolerance passed it
-- searches as estimate_price does, widening while it finds fewer than
-- p_min_comps; radius_km and size_tol say which search gave each row.
--
-- Each price is brought to the latest month of the UK House Price Index
-- (FR-12.6, manage_sold_prices.py hpi): times the index of the sale's
-- local authority (area_code, Alembic 051) and type that month, over the
-- index of the month it sold in, or of the latest month before it; the
-- area's index of all properties where its type has none. A sale after
-- the latest month, or in an area without an index, keeps its price
-- (hpi_change 0, or NULL without an index). price_per_m2 is today's.
--
-- Sales on the house's own street (street_key of its dwelling's street) or
-- in its postcode (when its dwelling has a full one) come first, same_as
-- says which, then the rest nearest first (FR-12.7). weight is what a
-- sale counts for in estimate_price: 1 / (1 + km), doubled on the
-- house's own street or postcode, so a sale next door counts 1 or 2 and
-- one 2 km off 0.33.
--
-- p_area_m2 searches by an area given in the certificates' measure
-- instead of the house's (estimate_price passes the one it values).
--
-- certificate_form is a sale's by its certificate (FR-12.18), once read;
-- p_certificate_type searches by it where it says mid-terrace.
--
-- built_year is when a sale's house was built (FR-12.20), by its
-- certificate once read for it, else the year a new build sold; with
-- p_age_scale, weight is also × exp(-years apart / p_age_scale), from the
-- house's own built year: p_built_year, else house_built's. Years before
-- 1890 count as 1890, the certificates' "before 1900".
CREATE FUNCTION sold_comps(
    p_listing_id text,
    p_radius_km  double precision DEFAULT NULL,  -- NULL: 1 km, widened when too few
    p_size_tol   double precision DEFAULT NULL,  -- NULL: 0.15, widened when too few
    p_min_comps  integer          DEFAULT 3,
    p_living     boolean          DEFAULT true,  -- the house's living area (true) or total area (false)
    p_type       text             DEFAULT NULL,  -- D, S, T, F or O (other: none); NULL: listing_sale_type
    p_months     integer          DEFAULT 24,
    p_as_of      date             DEFAULT NULL,  -- value as at this day; NULL: today
    p_area_factor numeric         DEFAULT 1,     -- the house's area in the certificates' measure: area × this
    p_area_m2    numeric          DEFAULT NULL,  -- an area to search by instead, in the certificates' measure
    p_trend      boolean          DEFAULT false, -- carry the index on to the day valued at its recent pace
    p_certificate_type boolean    DEFAULT false, -- a sale its certificate calls mid-terrace is terraced (FR-12.18)
    p_age_scale  numeric          DEFAULT NULL,  -- weigh by age: × exp(-years apart / this) (FR-12.20); NULL: not
    p_built_year integer          DEFAULT NULL   -- when the house was built; NULL: house_built's
) RETURNS TABLE (
    transaction_id uuid,
    address        text,
    postcode       text,
    property_type  text,
    price          integer,     -- as sold
    price_today    integer,     -- brought to the latest month of the House Price Index (and on, p_trend)
    hpi_change     numeric,     -- % from the month it sold to the latest; NULL: no index for its area
    sold_on        date,
    new_build      boolean,
    m2             numeric,     -- the certificate's total floor area
    price_per_m2   numeric,
    distance_km    numeric,     -- to the sale's postcode
    same_as        text,        -- street or postcode: on the house's own street, or in its postcode
    weight         numeric,     -- what it counts for in estimate_price's figures
    radius_km      double precision,
    size_tol       double precision,
    trend_change   numeric,     -- % p_trend adds past the index's latest month; NULL: not asked or no index
    certificate_form text,      -- its certificate's form, certificate_form's words; NULL: not read
    built_year     integer      -- when its house was built, or the middle of its age band; NULL: not known
) LANGUAGE sql STABLE AS $$
WITH me AS (
    SELECT s.latitude, s.longitude,
           coalesce(p_area_m2,
                    (coalesce(CASE WHEN p_living THEN ps.living_sqft ELSE ps.size_sqft END,
                              NULLIF(s.size, 0))::numeric / 10.764
                     - CASE WHEN p_living AND ps.living_sqft IS NOT NULL
                            THEN coalesce(garage_to_take_off(p_listing_id), 0) + coalesce(outbuilding_m2(p_listing_id), 0)
                            ELSE 0 END)
                    * coalesce(p_area_factor, 1)) AS m2,
           (SELECT t.kind FROM listing_sale_type(p_listing_id, p_type) t) AS kind,
           street_key(d.street) AS street,
           CASE WHEN upper(trim(d.postcode)) ~ '^[A-Z]{1,2}[0-9][A-Z0-9]? [0-9][A-Z]{2}$'
                THEN upper(trim(d.postcode)) END AS postcode,
           CASE WHEN p_age_scale > 0
                THEN coalesce(p_built_year, (SELECT hb.built_year FROM house_built(p_listing_id) hb)) END AS built
    FROM properties_summary s
    LEFT JOIN v_plan_sizes ps ON ps.listing_id = s.listing_id
    LEFT JOIN dwellings d ON d.id = s.dwelling_id
    WHERE s.listing_id = p_listing_id
), steps (step, km, tol) AS (
    SELECT * FROM (VALUES (1, 1.0::float8, 0.15::float8), (2, 2.0, 0.25), (3, 3.0, 0.25)) v
    WHERE p_radius_km IS NULL AND p_size_tol IS NULL
    UNION ALL
    SELECT 1, coalesce(p_radius_km, 1.0), coalesce(p_size_tol, 0.15)
    WHERE p_radius_km IS NOT NULL OR p_size_tol IS NOT NULL
), widest AS (
    SELECT max(km) AS km, max(tol) AS tol FROM steps
), near AS (
    SELECT sp.*, certificate_form(ec.built_form, ec.kind) AS form, me.m2 AS my_m2, me.built AS my_built,
           coalesce(ec.built_year, CASE WHEN sp.new_build THEN extract(year FROM sp.sold_on) END)::int AS built,
           idx.then_hpi, idx.now_hpi, idx.trend,
           CASE WHEN sp.postcode = me.postcode THEN 'postcode'
                WHEN street_key(sp.street) = me.street THEN 'street' END AS same_as,
           sp.price * coalesce(idx.now_hpi / idx.then_hpi, 1) * coalesce(idx.trend, 1) AS today,
           6371 * 2 * asin(sqrt(
               power(sin(radians(sp.latitude - me.latitude) / 2), 2)
               + cos(radians(me.latitude)) * cos(radians(sp.latitude))
               * power(sin(radians(sp.longitude - me.longitude) / 2), 2))) AS km
    FROM sold_prices sp
    CROSS JOIN me
    CROSS JOIN widest w
    LEFT JOIN epc_certificates ec ON ec.certificate_id = sp.epc_certificate_id
    LEFT JOIN LATERAL (         -- the index of its type, else of all properties, as published by then
        SELECT (SELECT h.hpi FROM house_price_index h
                WHERE h.area_code = sp.area_code AND h.property_type = k.t AND h.month <= sp.sold_on
                ORDER BY h.month DESC LIMIT 1) AS then_hpi,
               latest.hpi AS now_hpi,
               CASE WHEN p_trend THEN      -- the last 6 months' pace, from the later of its latest month and the sale
                   power(latest.hpi / (SELECT h.hpi FROM house_price_index h
                                       WHERE h.area_code = sp.area_code AND h.property_type = k.t
                                         AND h.month <= latest.month - interval '6 months'
                                       ORDER BY h.month DESC LIMIT 1),
                         greatest(least((coalesce(p_as_of, current_date)
                                         - greatest(latest.month, sp.sold_on)) / 30.44, 6), 0) / 6.0)
               END AS trend
        FROM (VALUES (sp.property_type::text, 1), ('A', 2)) k (t, o)
        CROSS JOIN LATERAL (
            SELECT h.hpi, h.month FROM house_price_index h
            WHERE h.area_code = sp.area_code AND h.property_type = k.t
              AND (p_as_of IS NULL OR h.month <= p_as_of - interval '2 months')
            ORDER BY h.month DESC LIMIT 1
        ) latest
        ORDER BY k.o
        LIMIT 1
    ) idx ON true
    WHERE CASE WHEN p_certificate_type AND sp.property_type IN ('D', 'S')
                    AND certificate_form(ec.built_form, ec.kind) = 'mid-terrace'
               THEN 'T' ELSE sp.property_type END = me.kind
      AND me.kind <> 'O'               -- other: not valued from house sales
      AND sp.category = 'A'
      AND sp.sold_on >= coalesce(p_as_of, current_date) - make_interval(months => p_months)
      AND (p_as_of IS NULL OR sp.sold_on < p_as_of)
      AND sp.floor_m2 BETWEEN me.m2 * (1 - w.tol) AND me.m2 * (1 + w.tol)
      -- cheap box first, exact distance below
      AND abs(sp.latitude  - me.latitude)  < w.km / 111.0
      AND abs(sp.longitude - me.longitude) < w.km / (111.0 * cos(radians(me.latitude)))
), counted AS (
    SELECT st.step, st.km, st.tol,
           (SELECT count(*) FROM near n
            WHERE n.km <= st.km AND n.floor_m2 BETWEEN n.my_m2 * (1 - st.tol) AND n.my_m2 * (1 + st.tol)) AS n
    FROM steps st
), chosen AS (                  -- the first search with enough, else the widest
    SELECT * FROM counted
    ORDER BY counted.n >= p_min_comps DESC,
             CASE WHEN counted.n >= p_min_comps THEN counted.step ELSE -counted.step END
    LIMIT 1
)
SELECT n.transaction_id,
       concat_ws(', ', n.saon, CASE WHEN n.paon ~ '^[0-9]' THEN concat_ws(' ', n.paon, n.street)
                                    ELSE concat_ws(', ', n.paon, n.street) END),
       n.postcode,
       n.property_type::text,
       n.price,
       round(n.today)::integer,
       round(100 * (n.now_hpi / n.then_hpi - 1), 1),
       n.sold_on,
       n.new_build,
       round(n.floor_m2, 1),
       round(n.today / n.floor_m2),
       round(n.km::numeric, 2),
       n.same_as,
       CASE WHEN n.my_built IS NULL      -- by age: a sale 50 years apart where its age is not known
            THEN round((CASE WHEN n.same_as IS NOT NULL THEN 2 ELSE 1 END / (1 + n.km))::numeric, 3)
            ELSE greatest(round((CASE WHEN n.same_as IS NOT NULL THEN 2 ELSE 1 END / (1 + n.km)
                 * exp(-CASE WHEN n.built IS NULL THEN 50     -- greatest() would pass over the NULL
                             ELSE abs(greatest(n.built, 1890) - greatest(n.my_built, 1890)) END / p_age_scale))::numeric, 6),
                 0.000001) END,
       c.km,
       c.tol,
       round(100 * (n.trend - 1), 1),
       n.form,
       n.built
FROM near n
CROSS JOIN chosen c
WHERE n.km <= c.km AND n.floor_m2 BETWEEN n.my_m2 * (1 - c.tol) AND n.my_m2 * (1 + c.tol)
ORDER BY n.same_as IS NULL, n.km, n.sold_on DESC;
$$;


-- The condition and layout a house's descriptions name (FR-12.15): the
-- latest description of each of its listings (as at p_as_of), in lower
-- case with spaces run together and none around a plus, searched for the
-- phrases of house_condition_phrases (Alembic 056 to 058): text, or with
-- pattern a regular expression, whose match is the phrase reported. A
-- plan of any of its listings whose room graph (FR-7.23, Alembic 061) has
-- a bedroom reached only through another names the layout two_plus_one
-- too, its phrase "plan: Bedroom 3 through Bedroom 2": a 2+1 the text
-- does not mention. A row for each aspect found: of the conditions the
-- highest rank (touch_up, modernise, refurbish), the longest phrase
-- first; of the layouts, constructions and uses likewise. A level set by
-- hand on the house (house_condition_set, manage_sold_prices.py
-- condition) overrides what was found for its aspect, its phrase "set by
-- hand" and its note; set with no level, the aspect is none.
DROP FUNCTION IF EXISTS house_condition(text, date);
CREATE FUNCTION house_condition(
    p_listing_id text,
    p_as_of      date DEFAULT NULL   -- the descriptions as at this day; NULL: the latest
) RETURNS TABLE (
    aspect      text,       -- condition, layout, construction or use
    level       text,
    phrase      text,       -- the phrase found
    cost_per_m2 numeric,    -- a condition's works per m², as priced on priced_on
    amount      numeric,    -- a layout's amount off the value
    share       numeric,    -- a construction's or use's share off the value
    priced_on   date
) LANGUAGE sql STABLE AS $$
WITH texts AS (
    SELECT DISTINCT ON (ls.listing_id)
           regexp_replace(regexp_replace(lower(ls.description), '\s+', ' ', 'g'), ' ?\+ ?', '+', 'g') AS d
    FROM listings me
    JOIN listings l ON l.listing_id = me.listing_id OR l.dwelling_id = me.dwelling_id
    JOIN listing_snapshots ls ON ls.listing_id = l.listing_id
    WHERE me.listing_id = p_listing_id
      AND ls.description IS NOT NULL
      AND (p_as_of IS NULL OR ls.created_at < p_as_of + 1)
    ORDER BY ls.listing_id, ls.created_at DESC
), found AS (
    SELECT p.level, CASE WHEN p.pattern THEN substring(t.d FROM p.phrase) ELSE p.phrase END AS found
    FROM texts t
    JOIN house_condition_phrases p
      ON CASE WHEN p.pattern THEN t.d ~ p.phrase ELSE strpos(t.d, p.phrase) > 0 END
    UNION ALL
    SELECT 'two_plus_one', 'plan: ' || (w ->> 'bedroom') || ' through '
                           || (SELECT string_agg(x, ', ') FROM jsonb_array_elements_text(w -> 'through') x)
    FROM listings me
    JOIN listings l ON l.listing_id = me.listing_id OR l.dwelling_id = me.dwelling_id
    JOIN listing_floorplans fp ON fp.listing_id = l.listing_id
    CROSS JOIN LATERAL jsonb_array_elements(CASE WHEN jsonb_typeof(fp.room_graph -> 'walk_through') = 'array'
                                                 THEN fp.room_graph -> 'walk_through' ELSE '[]' END) w
    WHERE me.listing_id = p_listing_id
), by_hand AS (                 -- house_condition_set (Alembic 062): overrides its aspect
    SELECT hs.aspect, hs.level, hs.note
    FROM listings me
    JOIN house_condition_set hs ON hs.dwelling_id = me.dwelling_id
    WHERE me.listing_id = p_listing_id
)
SELECT DISTINCT ON (x.aspect) x.aspect, x.level, x.found, x.cost_per_m2, x.amount, x.share, x.priced_on
FROM (
    SELECT lv.aspect, lv.level, 'set by hand' || coalesce(': ' || h.note, '') AS found, lv.cost_per_m2, lv.amount,
           lv.share, lv.priced_on, 0 AS o, lv.rank
    FROM by_hand h
    JOIN house_condition_levels lv ON lv.level = h.level
    UNION ALL
    SELECT lv.aspect, lv.level, f.found, lv.cost_per_m2, lv.amount, lv.share, lv.priced_on, 1, lv.rank
    FROM found f
    JOIN house_condition_levels lv ON lv.level = f.level
    WHERE lv.aspect NOT IN (SELECT aspect FROM by_hand)
) x
ORDER BY x.aspect, x.o, x.rank DESC, length(x.found) DESC, x.found;
$$;


CREATE FUNCTION estimate_price(
    p_listing_id text,
    p_radius_km  double precision DEFAULT NULL,  -- NULL: 1 km, widened when too few
    p_size_tol   double precision DEFAULT NULL,  -- NULL: 0.15, widened when too few
    p_min_comps  integer          DEFAULT 3,     -- fewer comparables: no estimate
    p_living     boolean          DEFAULT true,
    p_type       text             DEFAULT NULL,  -- D, S, T or F for the sales; NULL: the listing's
    p_as_of      date             DEFAULT NULL,  -- value as at this day, from sales before it; NULL: today
    p_area_factor numeric         DEFAULT 1,     -- the house's area in the certificates' measure (sold basis)
    p_area_m2    numeric          DEFAULT NULL,  -- value at this area instead, in the certificates' measure
    p_typical_area boolean        DEFAULT true,  -- no area listed: value at typical_area's
    p_area_cap   numeric          DEFAULT 1.2,   -- a listed area over this × typical_area's: valued at the cap
    p_trend      boolean          DEFAULT false, -- sold_comps' p_trend
    p_calibration numeric         DEFAULT NULL,  -- × an estimate from sales; NULL: valuation.calibration, else 1
    p_estate     boolean          DEFAULT false, -- toward the level of the sales next to the house
    p_estate_km  double precision DEFAULT 0.3,   -- next to it: within this, or on its street or in its postcode
    p_estate_k   numeric          DEFAULT 3,     -- that many sales next to it move the estimate half way
    p_works      numeric          DEFAULT NULL,  -- the works' whole amount, instead of the dictionary's
    p_works_per_m2 numeric        DEFAULT NULL,  -- or their cost per m² of the area valued
    p_certificate_area boolean    DEFAULT true,  -- typical_area from the postcode's certificates first
    p_street_cap numeric          DEFAULT NULL,  -- an estimate from sales at most this × its street's highest sale
    p_own_certificate boolean     DEFAULT true,  -- value at its own certificate's area, when known (FR-12.17)
    p_certificate_type boolean    DEFAULT false, -- sold_comps' p_certificate_type (FR-12.18)
    p_typical_garage boolean      DEFAULT true,  -- a garage counted with no size: a typical one off (FR-12.19)
    p_age_scale  numeric          DEFAULT NULL,  -- sold_comps' p_age_scale: weigh the sales by age (FR-12.20)
    p_built_year integer          DEFAULT NULL   -- when the house was built; NULL: house_built's
) RETURNS TABLE (
    listing_id          text,
    asking_price        bigint,
    basis               text,      -- sold: from sold_comps; asking: from neighbour_comps' asking prices
    estimate            numeric,   -- median £/m² × the listing's area (× calibration on basis sold)
    estimate_low        numeric,   -- 25th percentile £/m² × area
    estimate_high       numeric,   -- 75th percentile £/m² × area
    asking_vs_estimate  numeric,   -- % the asking price is above (+) or below (-) the estimate
    comps               integer,   -- the comparables of the basis
    sold_comps          integer,   -- the sales found, at the search that found them
    asking_comps        integer,   -- the listings for sale found, likewise; NULL: not searched, sales sufficed
    median_price_per_m2 numeric,   -- weighted by sold_comps' weight on basis sold
    area_m2             numeric,   -- the area valued (× p_area_factor on basis sold, but a given one)
    area_from           text,      -- own certificate; plan; plan less garage: less a typical garage, the plan
                                   -- giving its own no size; plan less outbuilding: less a garden office or
                                   -- the like (outbuilding_m2); agent: the agent's size, the plans settling none;
                                   -- given; capped; certificates or typical: typical_area's, from certificates
                                   -- or listings
    total_m2            numeric,   -- the size its plans give it, or NULL
    living_m2           numeric,   -- the living area its plans give it, or NULL
    sale_type           text,      -- the Land Registry type of the sales searched; NULL: none searched
    sale_type_from      text,      -- given, house (set by hand), described as a flat, listing, another listing or description
    radius_km           double precision,  -- the search that gave the basis's comparables
    size_tol            double precision,
    typical_m2          numeric,   -- typical_area's; NULL: p_typical_area false, or too few houses like it
    typical_from        text,      -- typical_area's source: certificate_area's scope, or listings
    calibration         numeric,   -- the factor the estimate and its range were multiplied by; 1 on basis asking
    local_comps         integer,   -- with p_estate: the comparables next to the house
    estate_factor       numeric,   -- with p_estate: what they moved the estimate by; 1 otherwise
    expected_price      numeric,   -- what it is likely to sell for (FR-12.14); NULL on basis asking
    condition           text,      -- what its descriptions say it needs (FR-12.15): touch_up, modernise, refurbish
    condition_phrase    text,
    works               numeric,   -- the condition's cost per m² × the area valued, as costs are on the day
    works_from          text,      -- dictionary, or passed (p_works, p_works_per_m2); NULL: none
    layout              text,      -- two_plus_one: the third bedroom a box room
    layout_phrase       text,
    layout_discount     numeric,   -- what the layout takes off the value
    construction        text,      -- non_standard: concrete, steel frame
    construction_phrase text,
    construction_discount numeric, -- its share of the estimate, off the value
    house_use           text,      -- converted: let as flats or an HMO
    use_phrase          text,
    use_discount        numeric,   -- its share of the estimate, off the value
    value_as_is         numeric,   -- the estimate less the works and the three discounts
    street_sales        integer,   -- houses sold on its own street in 5 years (FR-12.16), any type and size
    street_median       numeric,   -- their median price, at today's prices
    street_high         numeric,   -- their highest
    street_factor       numeric,   -- with p_street_cap: what the cap multiplied the estimate by; 1 otherwise
    certificate_m2      numeric,   -- its own certificate's floor area, lodged by the day valued (FR-12.17)
    garage_m2           numeric,   -- the typical garage taken off (area_from plan less garage); NULL otherwise
    built_year          integer,   -- when it was built, or the middle of its age band (FR-12.20); NULL: not known
    built_from          text,      -- given, own certificate, description or postcode
    outbuilding_m2      numeric    -- the buildings apart from the house taken off its plan (FR-12.21); NULL: none
) LANGUAGE sql STABLE AS $$
WITH listed AS (
    SELECT s.price,
           ps.size_sqft / 10.764   AS total_m2,
           ps.living_sqft / 10.764 AS living_m2,
           coalesce(CASE WHEN p_living THEN ps.living_sqft ELSE ps.size_sqft END,
                    NULLIF(s.size, 0))::numeric / 10.764 - coalesce(ga.m2, 0) - coalesce(ob.m2, 0) AS m2,
           CASE WHEN ga.m2 IS NOT NULL THEN 'plan less garage'
                WHEN ob.m2 IS NOT NULL THEN 'plan less outbuilding'
                WHEN (CASE WHEN p_living THEN ps.living_sqft ELSE ps.size_sqft END) IS NOT NULL THEN 'plan'
                WHEN s.size > 0 THEN 'agent' END AS area_from,
           t.kind, t.kind_from, ga.m2 AS garage_m2, ob.m2 AS outbuilding_m2
    FROM properties_summary s
    LEFT JOIN LATERAL listing_sale_type(p_listing_id, p_type) t ON true
    LEFT JOIN v_plan_sizes ps ON ps.listing_id = s.listing_id
    LEFT JOIN LATERAL (SELECT garage_to_take_off(p_listing_id) AS m2
                       WHERE p_typical_garage AND p_living AND ps.living_sqft IS NOT NULL) ga ON true
    LEFT JOIN LATERAL (SELECT outbuilding_m2(p_listing_id) AS m2
                       WHERE p_living AND ps.living_sqft IS NOT NULL) ob ON true
    WHERE s.listing_id = p_listing_id
), typical AS (
    SELECT ta.m2 / f.f AS m2, ta.m2_low / f.f AS m2_low, ta.m2_high / f.f AS m2_high, ta.source
    FROM typical_area(p_listing_id, p_living, p_type, p_certificates => p_certificate_area) ta
    CROSS JOIN LATERAL (        -- certificates in plans' measure, as p_area_factor converts back
        SELECT CASE WHEN ta.source = 'listings' THEN 1 ELSE coalesce(NULLIF(p_area_factor, 0), 1) END AS f
    ) f
    WHERE p_typical_area
), capped AS (                  -- a listed area, at most p_area_cap × the usual one
    SELECT l.*, round(ty.m2, 1) AS typical_m2, ty.m2_low AS typical_low, ty.m2_high AS typical_high,
           ty.source AS typical_from,
           CASE WHEN l.m2 > p_area_cap * ty.m2 THEN round(p_area_cap * ty.m2, 1) END AS cap_m2
    FROM listed l
    LEFT JOIN typical ty ON true
), own AS (                     -- its own certificate (FR-12.17), lodged by the day valued
    SELECT ec.floor_m2 AS m2
    FROM listings li
    JOIN dwellings d ON d.id = li.dwelling_id
    JOIN epc_certificates ec ON ec.certificate_id = d.epc_certificate_id
    WHERE li.listing_id = p_listing_id AND ec.floor_m2 > 0
      AND (p_as_of IS NULL OR ec.lodged_on <= p_as_of)
), me AS (                      -- the area valued: in plans' measure, and as the sales are searched
    SELECT c.price, c.total_m2, c.living_m2, c.kind, c.kind_from, c.typical_m2, c.typical_from, o.m2 AS own_m2,
           c.garage_m2, c.outbuilding_m2,
           CASE WHEN p_area_m2 IS NOT NULL THEN 'given'
                WHEN o.m2 IS NOT NULL AND p_own_certificate THEN 'own certificate'
                WHEN c.cap_m2 IS NOT NULL THEN 'capped'
                WHEN c.m2 IS NOT NULL THEN c.area_from
                WHEN c.typical_from = 'listings' THEN 'typical'
                WHEN c.typical_m2 IS NOT NULL THEN 'certificates' END AS area_from,
           coalesce(p_area_m2, CASE WHEN p_own_certificate THEN o.m2 END, c.cap_m2, c.m2, c.typical_m2) AS m2,
           coalesce(p_area_m2, CASE WHEN p_own_certificate THEN o.m2 END, c.cap_m2, c.m2, c.typical_low) AS m2_low,
           coalesce(p_area_m2, CASE WHEN p_own_certificate THEN o.m2 END, c.cap_m2, c.m2, c.typical_high) AS m2_high,
           CASE WHEN p_area_m2 IS NOT NULL OR (o.m2 IS NOT NULL AND p_own_certificate) THEN 1
                ELSE coalesce(p_area_factor, 1) END AS factor
    FROM capped c
    LEFT JOIN own o ON true
), built AS (                   -- when it was built (FR-12.20), once
    SELECT coalesce(p_built_year, hb.built_year) AS year,
           CASE WHEN p_built_year IS NOT NULL THEN 'given' ELSE hb.built_from END AS source
    FROM (SELECT 1) one LEFT JOIN house_built(p_listing_id) hb ON true
), sold_rows AS (               -- each sale's share of the weight, cheapest per m² first
    SELECT sc.*,
           sum(sc.weight) OVER (ORDER BY sc.price_per_m2, sc.transaction_id) AS cum,
           sum(sc.weight) OVER () AS total
    FROM me
    CROSS JOIN LATERAL sold_comps(p_listing_id, p_radius_km, p_size_tol, p_min_comps, p_living, p_type, 24, p_as_of,
                                  1, me.m2 * me.factor, p_trend, p_certificate_type, p_age_scale,
                                  (SELECT b.year FROM built b)) sc
), sold AS (                    -- weighted quartiles (FR-12.7)
    SELECT count(*)::int AS n,
           min(r.price_per_m2) FILTER (WHERE r.cum >= 0.25 * r.total) AS q1,
           min(r.price_per_m2) FILTER (WHERE r.cum >= 0.50 * r.total) AS q2,
           min(r.price_per_m2) FILTER (WHERE r.cum >= 0.75 * r.total) AS q3,
           max(r.radius_km) AS km, max(r.size_tol) AS tol
    FROM sold_rows r
), local_rows AS (              -- the comparables next to the house (FR-12.13)
    SELECT r.price_per_m2,
           sum(r.weight) OVER (ORDER BY r.price_per_m2, r.transaction_id) AS cum,
           sum(r.weight) OVER () AS total
    FROM sold_rows r
    WHERE p_estate AND (r.same_as IS NOT NULL OR r.distance_km <= p_estate_km)
), estate AS (                  -- their weighted median over all the comparables', shrunk by how many show it
    SELECT l.n,
           CASE WHEN l.n > 0 AND s.q2 > 0
                THEN power(l.q2 / s.q2, l.n::numeric / (l.n + coalesce(p_estate_k, 3))) ELSE 1 END AS f
    FROM (SELECT count(*)::int AS n,
                 min(lr.price_per_m2) FILTER (WHERE lr.cum >= 0.5 * lr.total) AS q2
          FROM local_rows lr) l
    CROSS JOIN sold s
), steps (step, km, tol) AS (
    SELECT * FROM (VALUES (1, 1.0::float8, 0.15::float8), (2, 2.0, 0.25), (3, 3.0, 0.25)) v
    WHERE p_radius_km IS NULL AND p_size_tol IS NULL
    UNION ALL
    SELECT 1, coalesce(p_radius_km, 1.0), coalesce(p_size_tol, 0.15)
    WHERE p_radius_km IS NOT NULL OR p_size_tol IS NOT NULL
), tried AS (                    -- asking prices, only when too few sales were found
    SELECT s.step, s.km, s.tol, c.*
    FROM steps s
    CROSS JOIN LATERAL (
        SELECT count(*)::int AS n,
               percentile_cont(0.25) WITHIN GROUP (ORDER BY nc.price_per_m2) AS q1,
               percentile_cont(0.50) WITHIN GROUP (ORDER BY nc.price_per_m2) AS q2,
               percentile_cont(0.75) WITHIN GROUP (ORDER BY nc.price_per_m2) AS q3
        FROM neighbour_comps(p_listing_id, s.km, s.tol, p_living) nc
    ) c
    WHERE (SELECT sold.n FROM sold) < p_min_comps
), asking AS (                  -- the first search with enough, else the widest
    SELECT * FROM tried
    ORDER BY tried.n >= p_min_comps DESC,
             CASE WHEN tried.n >= p_min_comps THEN tried.step ELSE -tried.step END
    LIMIT 1
), calibration AS (             -- p_calibration, else the stored setting within its rule, else none
    SELECT coalesce(p_calibration,
                    (SELECT (s.value #>> '{}')::numeric FROM app_settings s
                     WHERE s.key = 'valuation.calibration' AND jsonb_typeof(s.value) = 'number'
                       AND (s.value #>> '{}')::numeric > 0.5 AND (s.value #>> '{}')::numeric <= 1.5),
                    1) AS f
), hc AS (                      -- what the descriptions name, one row (FR-12.15)
    SELECT max(c.level) FILTER (WHERE c.aspect = 'condition') AS level,
           max(c.phrase) FILTER (WHERE c.aspect = 'condition') AS phrase,
           max(c.cost_per_m2 * power(1 + coalesce(
                   (SELECT (s.value #>> '{}')::numeric FROM app_settings s
                    WHERE s.key = 'valuation.works_inflation' AND jsonb_typeof(s.value) = 'number'
                      AND (s.value #>> '{}')::numeric BETWEEN 0 AND 0.3), 0.05),
                   (coalesce(p_as_of, current_date) - c.priced_on) / 365.25))
               FILTER (WHERE c.aspect = 'condition') AS cost_per_m2,
           max(c.level) FILTER (WHERE c.aspect = 'layout') AS layout,
           max(c.phrase) FILTER (WHERE c.aspect = 'layout') AS layout_phrase,
           max(c.amount) FILTER (WHERE c.aspect = 'layout') AS amount,
           max(c.level) FILTER (WHERE c.aspect = 'construction') AS construction,
           max(c.phrase) FILTER (WHERE c.aspect = 'construction') AS construction_phrase,
           max(c.share) FILTER (WHERE c.aspect = 'construction') AS share,
           max(c.level) FILTER (WHERE c.aspect = 'use') AS house_use,
           max(c.phrase) FILTER (WHERE c.aspect = 'use') AS use_phrase,
           max(c.share) FILTER (WHERE c.aspect = 'use') AS use_share
    FROM house_condition(p_listing_id, p_as_of) c
), street AS (                  -- what houses on its own street sold for (FR-12.16): any house, not
                                -- a flat, of any size, in 5 years, within 1 km, at today's prices
    SELECT count(*)::int AS n,
           percentile_cont(0.5) WITHIN GROUP (ORDER BY ss.today) AS median,
           max(ss.today) AS high
    FROM (
        SELECT sp.price * coalesce(idx.now_hpi / idx.then_hpi, 1) AS today
        FROM properties_summary s
        JOIN dwellings d ON d.id = s.dwelling_id
        JOIN sold_prices sp
          ON sp.property_type IN ('D', 'S', 'T') AND sp.category = 'A'
         AND sp.sold_on >= coalesce(p_as_of, current_date) - interval '5 years'
         AND (p_as_of IS NULL OR sp.sold_on < p_as_of)
         AND abs(sp.latitude - s.latitude) < 1 / 111.0
         AND abs(sp.longitude - s.longitude) < 1 / (111.0 * cos(radians(s.latitude)))
         AND street_key(sp.street) = street_key(d.street)
        LEFT JOIN LATERAL (     -- the index of its type, else of all properties, as published by then
            SELECT (SELECT h.hpi FROM house_price_index h
                    WHERE h.area_code = sp.area_code AND h.property_type = k.t AND h.month <= sp.sold_on
                    ORDER BY h.month DESC LIMIT 1) AS then_hpi,
                   latest.hpi AS now_hpi
            FROM (VALUES (sp.property_type::text, 1), ('A', 2)) k (t, o)
            CROSS JOIN LATERAL (
                SELECT h.hpi FROM house_price_index h
                WHERE h.area_code = sp.area_code AND h.property_type = k.t
                  AND (p_as_of IS NULL OR h.month <= p_as_of - interval '2 months')
                ORDER BY h.month DESC LIMIT 1
            ) latest
            ORDER BY k.o
            LIMIT 1
        ) idx ON true
        WHERE s.listing_id = p_listing_id AND d.street IS NOT NULL AND s.latitude IS NOT NULL
    ) ss
), sale_fit AS (                -- the stored weight and shift, each within its rule (db/app_settings.py)
    SELECT coalesce((SELECT (s.value #>> '{}')::numeric FROM app_settings s
                     WHERE s.key = 'valuation.sale_weight' AND jsonb_typeof(s.value) = 'number'
                       AND (s.value #>> '{}')::numeric BETWEEN 0 AND 1), 0) AS weight,
           coalesce((SELECT (s.value #>> '{}')::numeric FROM app_settings s
                     WHERE s.key = 'valuation.sale_shift' AND jsonb_typeof(s.value) = 'number'
                       AND (s.value #>> '{}')::numeric > 0.8 AND (s.value #>> '{}')::numeric <= 1.2), 1) AS shift
), ok AS (
    SELECT me.price, me.total_m2, me.living_m2, me.area_from, me.kind, me.kind_from, me.typical_m2,
           me.typical_from, me.own_m2, me.garage_m2, me.outbuilding_m2,
           me.m2 * CASE WHEN b.basis = 'sold' THEN me.factor ELSE 1 END AS m2,
           me.m2_low * CASE WHEN b.basis = 'sold' THEN me.factor ELSE 1 END AS m2_low,
           me.m2_high * CASE WHEN b.basis = 'sold' THEN me.factor ELSE 1 END AS m2_high,
           CASE WHEN b.basis = 'sold' THEN cal.f * est.f ELSE 1 END AS cal,
           CASE WHEN b.basis = 'sold' THEN cal.f ELSE 1 END AS calibrated,
           CASE WHEN b.basis = 'sold' AND p_estate THEN est.n END AS local_n,
           CASE WHEN b.basis = 'sold' THEN est.f ELSE 1 END AS estate_f,
           sold.n AS sold_n, asking.n AS asking_n,
           st.n AS street_n, st.median AS street_median, st.high AS street_high,
           b.*
    FROM me CROSS JOIN sold LEFT JOIN asking ON true CROSS JOIN calibration cal CROSS JOIN estate est
    CROSS JOIN street st
    CROSS JOIN LATERAL (
        SELECT 'sold' AS basis, sold.n AS n, sold.km, sold.tol, sold.q1, sold.q2, sold.q3
        WHERE sold.n >= p_min_comps
        UNION ALL
        SELECT 'asking', asking.n, asking.km, asking.tol,
               CASE WHEN asking.n >= p_min_comps THEN asking.q1 END,
               CASE WHEN asking.n >= p_min_comps THEN asking.q2 END,
               CASE WHEN asking.n >= p_min_comps THEN asking.q3 END
        WHERE sold.n < p_min_comps
    ) b
), fitted AS (                  -- p_street_cap: an estimate from sales at most that × its street's highest
                                -- sale, with at least 3 sold there; the range, shares and expected price with it
    SELECT ok.*,
           CASE WHEN ok.basis = 'sold' AND p_street_cap IS NOT NULL AND ok.street_n >= 3 AND ok.q2 > 0
                     AND ok.q2 * ok.m2 * ok.cal > p_street_cap * ok.street_high
                THEN p_street_cap * ok.street_high / (ok.q2 * ok.m2 * ok.cal) ELSE 1 END AS street_f
    FROM ok
)
SELECT p_listing_id,
       ok.price,
       ok.basis,
       round((ok.q2 * ok.m2 * ok.cal * ok.street_f)::numeric, -3),
       round((ok.q1 * ok.m2_low * ok.cal * ok.street_f)::numeric, -3),
       round((ok.q3 * ok.m2_high * ok.cal * ok.street_f)::numeric, -3),
       round((100 * (ok.price / (ok.q2 * ok.m2 * ok.cal * ok.street_f) - 1))::numeric, 1),
       ok.n,
       ok.sold_n,
       ok.asking_n,
       round(ok.q2::numeric),
       round(ok.m2, 1),
       ok.area_from,
       round(ok.total_m2, 1),
       round(ok.living_m2, 1),
       ok.kind,
       ok.kind_from,
       ok.km,
       ok.tol,
       ok.typical_m2,
       ok.typical_from,
       ok.calibrated,
       ok.local_n,
       round(ok.estate_f, 3),
       CASE WHEN ok.basis = 'sold' AND ok.price > 0 AND ok.q2 > 0
            THEN round((ok.price * sf.shift * power(ok.q2 * ok.m2 * ok.estate_f * ok.street_f / ok.price, sf.weight))::numeric, -3)
       END,
       hc.level,
       hc.phrase,
       w.works,
       CASE WHEN p_works IS NOT NULL OR p_works_per_m2 IS NOT NULL THEN 'passed'
            WHEN w.works IS NOT NULL THEN 'dictionary' END,
       hc.layout,
       hc.layout_phrase,
       hc.amount,
       hc.construction,
       hc.construction_phrase,
       round(hc.share * round((ok.q2 * ok.m2 * ok.cal * ok.street_f)::numeric, -3), -3),
       hc.house_use,
       hc.use_phrase,
       round(hc.use_share * round((ok.q2 * ok.m2 * ok.cal * ok.street_f)::numeric, -3), -3),
       round((ok.q2 * ok.m2 * ok.cal * ok.street_f)::numeric, -3) - coalesce(w.works, 0) - coalesce(hc.amount, 0)
           - coalesce(round(hc.share * round((ok.q2 * ok.m2 * ok.cal * ok.street_f)::numeric, -3), -3), 0)
           - coalesce(round(hc.use_share * round((ok.q2 * ok.m2 * ok.cal * ok.street_f)::numeric, -3), -3), 0),
       ok.street_n,
       round(ok.street_median::numeric, -3),
       round(ok.street_high::numeric, -3),
       round(ok.street_f::numeric, 3),
       round(ok.own_m2::numeric, 1),
       CASE WHEN ok.area_from = 'plan less garage' THEN ok.garage_m2 END,
       bu.year,
       bu.source,
       CASE WHEN ok.area_from IN ('plan less garage', 'plan less outbuilding') THEN ok.outbuilding_m2 END
FROM fitted ok
CROSS JOIN built bu
CROSS JOIN sale_fit sf
CROSS JOIN hc
CROSS JOIN LATERAL (SELECT round(coalesce(p_works, p_works_per_m2 * ok.m2, hc.cost_per_m2 * ok.m2), -3) AS works) w;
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
-- value is the estimate (estimate_price): as it stands when made from sold
-- prices (basis sold), less p_sold_discount, the gap between asking and
-- sold prices, when made from asking prices; or your own figure (p_value),
-- e.g. what the street's done-up houses sold for. Stamp duty is worked out at the offer itself unless
-- p_stamp_duty fixes it. Offers go in steps of £500; the opening offer is
-- p_opening_gap below the most, rounded down to £1,000. No max_offer when
-- the costs and the margin leave nothing.
--
-- The works are p_refurb_cost when it is passed; else the house's estimate
-- (refurb_estimate, FR-11.7): the middle of its range, or its high end with
-- p_refurb_high; else p_refurb_per_m2 × the area valued when passed; else,
-- with no viewing findings, the works its descriptions name
-- (estimate_price's works, FR-12.15, as costs are today); none without
-- p_needs_refurb. refurb_from says which, and refurb_provisional whether
-- the estimate used is provisional. A layout its descriptions name (a
-- "2+1"), a non-standard construction and a house converted to flats or
-- an HMO take their amounts off the value made from the estimate
-- (layout_discount, construction_discount, use_discount).
--
--   SELECT * FROM offer_price('93547062');                          -- the works its viewings found
--   SELECT * FROM offer_price('93547062', p_refurb_high => true);   -- their high end
--   SELECT * FROM offer_price('93547062', p_refurb_cost => 27000);
--   SELECT * FROM offer_price('93547062', p_refurb_cost => 52000, p_higher_rates => true);
--   SELECT * FROM offer_price('96271953', p_needs_refurb => false, p_value => 360000);
--   SELECT * FROM offer_price('93547062', p_refurb_per_m2 => 400);   -- the works at £400 a m²
--   SELECT * FROM offer_price('93547062', p_area_m2 => 90);          -- valued at 90 m²
-- ---------------------------------------------------------------------------

DROP FUNCTION IF EXISTS offer_price(text, boolean, numeric, numeric, numeric, numeric, boolean, boolean, numeric,
                                    numeric, numeric, numeric, double precision, double precision, integer, boolean);
DROP FUNCTION IF EXISTS offer_price(text, boolean, numeric, boolean, numeric, numeric, numeric, boolean, boolean,
                                    numeric, numeric, numeric, numeric, double precision, double precision, integer,
                                    boolean);
DROP FUNCTION IF EXISTS offer_price(text, boolean, numeric, boolean, numeric, numeric, numeric, boolean, boolean,
                                    numeric, numeric, numeric, numeric, double precision, double precision, integer,
                                    boolean, text);
DROP FUNCTION IF EXISTS offer_price(text, boolean, numeric, boolean, numeric, numeric, numeric, boolean, boolean,
                                    numeric, numeric, numeric, numeric, double precision, double precision, integer,
                                    boolean, text, numeric);
DROP FUNCTION IF EXISTS offer_price(text, boolean, numeric, boolean, numeric, numeric, numeric, boolean, boolean,
                                    numeric, numeric, numeric, numeric, double precision, double precision, integer,
                                    boolean, text, numeric, numeric);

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
    p_sold_discount    numeric          DEFAULT 0.04,    -- asking prices over sold prices; basis asking only
    p_value            numeric          DEFAULT NULL,    -- your own value; NULL: from the estimate
    p_opening_gap      numeric          DEFAULT 0.03,    -- the opening offer, below the most
    p_radius_km        double precision DEFAULT NULL,    -- NULL: widened when too few (estimate_price)
    p_size_tol         double precision DEFAULT NULL,
    p_min_comps        integer          DEFAULT 3,
    p_living           boolean          DEFAULT true,
    p_type             text             DEFAULT NULL,    -- D, S, T or F for the sales (estimate_price)
    p_refurb_per_m2    numeric          DEFAULT NULL,    -- the works per m² of the area valued, e.g. 400
    p_area_m2          numeric          DEFAULT NULL     -- value at this area (estimate_price's p_area_m2)
) RETURNS TABLE (
    listing_id      text,
    asking_price    bigint,
    estimate        numeric,    -- estimate_price
    basis           text,       -- sold or asking: what the estimate was made from
    value           numeric,    -- what it will be worth: p_value, the estimate, or less p_sold_discount (asking)
    refurb_cost     numeric,
    refurb_from     text,       -- passed, per_m2, estimate (the house's findings), description (FR-12.15) or none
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
    area_from       text,       -- as estimate_price's: plan, agent, certificates, typical or capped
    layout_discount numeric,    -- off the value, for a layout its descriptions name (FR-12.15)
    construction_discount numeric,  -- off the value, for a non-standard construction they name
    use_discount    numeric,    -- off the value, for a house converted to flats or an HMO
    sale_type       text        -- as estimate_price's: F for a flat, also one listed as a house (FR-12.22)
) LANGUAGE sql STABLE AS $$
WITH e AS (
    SELECT * FROM estimate_price(p_listing_id, p_radius_km, p_size_tol, p_min_comps, p_living, p_type,
                                 p_area_m2 => p_area_m2, p_works_per_m2 => p_refurb_per_m2)
), r AS (
    SELECT * FROM refurb_estimate(p_listing_id)
), v AS (
    SELECT e.asking_price,
           e.estimate,
           e.basis,
           e.comps, e.radius_km, e.size_tol, e.area_from, e.sale_type,
           CASE WHEN p_value IS NULL THEN e.layout_discount END AS layout_discount,
           CASE WHEN p_value IS NULL THEN e.construction_discount END AS construction_discount,
           CASE WHEN p_value IS NULL THEN e.use_discount END AS use_discount,
           round(coalesce(p_value, CASE WHEN e.basis = 'sold' THEN e.estimate
                                        ELSE e.estimate * (1 - p_sold_discount) END
                                   - coalesce(e.layout_discount, 0) - coalesce(e.construction_discount, 0)
                                   - coalesce(e.use_discount, 0))) AS value,
           CASE WHEN NOT p_needs_refurb THEN 0
                WHEN p_refurb_cost IS NOT NULL THEN p_refurb_cost
                WHEN p_refurb_per_m2 IS NOT NULL THEN coalesce(e.works, 0)
                WHEN coalesce(r.findings, 0) > 0 AND p_refurb_high THEN coalesce(r.high, 0)
                WHEN coalesce(r.findings, 0) > 0 THEN coalesce((r.low + r.high) / 2.0, 0)
                ELSE coalesce(e.works, 0) END AS refurb,
           CASE WHEN NOT p_needs_refurb THEN 'none'
                WHEN p_refurb_cost IS NOT NULL THEN 'passed'
                WHEN p_refurb_per_m2 IS NOT NULL THEN 'per_m2'
                WHEN coalesce(r.findings, 0) > 0 THEN 'estimate'
                WHEN e.works IS NOT NULL THEN 'description'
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
       best.basis,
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
       best.area_from,
       best.layout_discount,
       best.construction_discount,
       best.use_discount,
       best.sale_type
FROM best;
$$;
