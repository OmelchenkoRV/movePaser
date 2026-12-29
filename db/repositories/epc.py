"""
Energy Performance Certificates for sold prices (FR-12.2, Alembic 050).

Only the sales that value a house are given an area: category A sales of
a detached, semi-detached or terraced house (VALUED_TYPES) since a date.

- postcodes_to_fetch: the postcodes of such sales without a floor area
  that have not been looked up yet, in the districts asked for.
- store: a postcode's certificates as a search gives them (no floor area),
  and that the postcode was looked up, with how many it had; a bulk file
  stores each of its postcodes so, with their areas.
- match: give each such sale without a floor area its certificate's. Its
  postcode's certificates of its address are taken best first
  (utils/epc.py: in_preference); one whose area is not known yet is read
  in full through fetch_area, once, and the first with an area wins; one
  fetch_area cannot read now (NotNow) is skipped and read on another run.
  A sale no certificate names keeps none.
- listing_postcodes: the full postcodes of houses whose listings give no
  floor area, the live first, and where too few certificates there are
  like the house, the other postcodes its street's sales are in
  (FR-12.10); to_read_for_form: the latest certificate of each house (no
  flat) in a postcode not read for its form yet;
  store_details: what such a read found (Alembic 059). typical_area in
  db/estimate_price.sql sizes such a house from them.
- houses_to_match and match_houses: give each house of a listing with a
  house number or a UPRN and a full postcode its own certificate
  (FR-12.17, Alembic 064): of its postcode's, those of its UPRN, else of
  its address, the latest lodged with a floor area, read in full once.
  set_house_certificate sets one by hand, which a match leaves alone;
  house_certificate gives a listing's house's. estimate_price values the
  house at its area.
- link_sales, forms_to_read and type_conflicts: a sale's type against its
  certificate's form (FR-12.18, Alembic 065). match keeps which
  certificate sized a sale; link_sales finds it for those sized before,
  forms_to_read gives the certificates of the sales that value a house not
  read for their form yet, and type_conflicts the sales whose type is not
  their certificate's (certificate_form in db/estimate_price.sql).
- ages_to_read, postcodes_without_age and to_read_for_age: when houses
  were built (FR-12.20, Alembic 066). A certificate read in full since
  keeps it (store_details), as one from a bulk file does (store); these
  give the certificates of the sales that value a house, and of houses
  themselves, read before then, and the postcodes to tell the age of the
  houses for sale that nothing else tells.
"""
from collections import defaultdict
from datetime import date
from typing import Awaitable, Callable, Dict, Iterable, List, Optional, Sequence, Tuple, Union

import asyncpg

from utils.address_parts import normalise_street
from utils.epc import Certificate, Details, in_preference, is_certificate_of

VALUED_TYPES = ("D", "S", "T")

_CERT_COLUMNS = ("certificate_id", "postcode", "address1", "address2", "address3", "address4", "uprn", "floor_m2",
                 "lodged_on")
_CERT_TYPES = ("text", "text", "text", "text", "text", "text", "text", "numeric", "date", "smallint")
_STORE_COLUMNS = (*_CERT_COLUMNS, "built_year")
_STORE_SQL = f"""
    INSERT INTO epc_certificates ({", ".join(_STORE_COLUMNS)})
    SELECT * FROM unnest({", ".join(f"${i}::{t}[]" for i, t in enumerate(_CERT_TYPES, start=1))})
    ON CONFLICT (certificate_id) DO UPDATE SET
        {", ".join(f"{c} = EXCLUDED.{c}" for c in _CERT_COLUMNS[1:-2])},
        floor_m2 = coalesce(EXCLUDED.floor_m2, epc_certificates.floor_m2),
        lodged_on = EXCLUDED.lodged_on,
        built_year = coalesce(EXCLUDED.built_year, epc_certificates.built_year),
        details_at = CASE WHEN EXCLUDED.floor_m2 IS NOT NULL THEN now() ELSE epc_certificates.details_at END,
        fetched_at = now()
"""


def _to_value(types: int, since: int) -> str:
    """The sales to value without a floor area, with the query's parameters
    for the types and the date."""
    return (f"floor_m2 IS NULL AND category = 'A' AND property_type = ANY(${types}::text[]) "
            f"AND sold_on >= ${since}")


class NotNow(Exception):
    """fetch_area could not read a certificate this time: try the next, and
    this one again on another run."""
MATCH_CHUNK = 2000      # postcodes matched at a time
FULL_POSTCODE = r"^[A-Z]{1,2}[0-9][A-Z0-9]? [0-9][A-Z]{2}$"

FetchArea = Callable[[str], Awaitable[Union[None, float, Details]]]

# The latest certificate of each house of a postcode (u.postcode): one per
# UPRN, or per address where the register has none. A flat's address is
# left out (FLAT_SQL): only houses are sized from certificates, and a
# block's flats would spend a postcode's reads.
FLAT_SQL = (r"concat_ws(' ', address1, address2, address3, address4) "
            r"~* '\m(flats?|apartment|apt|unit|maisonette|studio|room)\M'")
_LATEST = f"""SELECT DISTINCT ON (coalesce(uprn, lower(concat_ws(',', address1, address2, address3, address4))))
                     certificate_id, form_read_at, lodged_on, kind, habitable_rooms, floor_m2
              FROM epc_certificates WHERE postcode = u.postcode AND NOT {FLAT_SQL}
              ORDER BY coalesce(uprn, lower(concat_ws(',', address1, address2, address3, address4))),
                       lodged_on DESC NULLS LAST"""

# The houses for sale whose listings give no floor area (no plan, no
# agent's size), each with its full postcode, street, whether on the
# market, its type and bedrooms, and whether its postcode's certificates
# read so far size it (enough): at least CERTIFICATES_NEEDED of its type,
# a semi-detached or terraced house taking either, and of its bedrooms and
# one or two more habitable rooms, as certificate_area in
# db/estimate_price.sql counts them. Its type is the one set on the house,
# else its listing's by land_registry_type's words.
_UNSIZED_SQL = f"""
WITH unsized AS (
    SELECT d.id, upper(trim(d.postcode)) AS postcode, d.street,
           bool_or(coalesce(upper(st.name) <> 'OFF THE MARKET', true)) AS live,
           max(coalesce(d.sale_type, CASE WHEN lower(pt.name) ~ 'semi' THEN 'S'
                                          WHEN lower(pt.name) ~ '(terrace|mews|town ?house)' THEN 'T'
                                          WHEN lower(pt.name) ~ 'detached' THEN 'D' END)) AS kind,
           max(NULLIF(regexp_replace(v.bedrooms::text, '[^0-9]', '', 'g'), '')::int) AS beds
    FROM listings l
    JOIN dwellings d              ON d.id = l.dwelling_id
    JOIN v_listing_latest v       ON v.listing_id = l.listing_id
    LEFT JOIN offer_types ot      ON ot.id = v.offer_type_id
    LEFT JOIN property_types pt   ON pt.id = v.property_type_id
    LEFT JOIN statuses st         ON st.id = v.status_id
    LEFT JOIN v_plan_sizes ps     ON ps.listing_id = l.listing_id
    WHERE coalesce(ot.name, '') <> 'For rent'
      AND coalesce(d.sale_type, '') NOT IN ('F', 'O')    -- houses, as land_registry_type
      AND lower(coalesce(pt.name, '')) !~ '(flat|apartment|maisonette|studio|penthouse|land|plot)'
      AND coalesce(ps.living_sqft, ps.size_sqft, NULLIF(v.size, 0)) IS NULL
      AND upper(trim(d.postcode)) ~ '^[A-Z]{{1,2}}[0-9][A-Z0-9]? [0-9][A-Z]{{2}}$'
    GROUP BY d.id, d.postcode, d.street
)
SELECT u.postcode, u.street, u.live,
       (SELECT count(*) FROM ({_LATEST}) c
        WHERE c.floor_m2 > 0 AND c.kind IN ('D', 'S', 'T')
          AND (u.kind IS NULL OR c.kind = u.kind OR (u.kind IN ('S', 'T') AND c.kind IN ('S', 'T')))
          AND (c.habitable_rooms IS NULL OR u.beds IS NULL
               OR c.habitable_rooms BETWEEN u.beds + 1 AND u.beds + 2)) >= $1 AS enough
FROM unsized u
"""
AGES_PER_POSTCODE = 5       # FR-12.20: certificates of a postcode asked when it was built
CERTIFICATES_NEEDED = 3     # certificate_area's p_min

# FR-12.17: the houses of listings but rentals with a house number or a
# UPRN and a full postcode, whose certificate was not set by hand, the
# live first.
_HOUSES_SQL = f"""
SELECT d.id, d.paon, d.saon, d.street, upper(trim(d.postcode)) AS postcode, nullif(trim(d.uprn), '') AS uprn,
       d.epc_certificate_id, bool_or(coalesce(upper(st.name) <> 'OFF THE MARKET', true)) AS live
FROM listings l
JOIN dwellings d            ON d.id = l.dwelling_id
JOIN v_listing_latest v     ON v.listing_id = l.listing_id
LEFT JOIN offer_types ot    ON ot.id = v.offer_type_id
LEFT JOIN statuses st       ON st.id = v.status_id
WHERE coalesce(ot.name, '') <> 'For rent' AND NOT d.epc_by_hand
  AND (nullif(trim(d.paon), '') IS NOT NULL OR nullif(trim(d.uprn), '') IS NOT NULL)
  AND upper(trim(d.postcode)) ~ '{FULL_POSTCODE}'
GROUP BY d.id
ORDER BY 8 DESC, d.id
LIMIT $1
"""

_HOUSE_CERTIFICATE_SQL = """
SELECT d.id AS dwelling_id, upper(trim(d.postcode)) AS postcode, d.epc_by_hand, c.certificate_id, c.floor_m2,
       c.lodged_on, concat_ws(', ', c.address1, c.address2, c.address3, c.address4) AS address
FROM listings l
JOIN dwellings d ON d.id = l.dwelling_id
LEFT JOIN epc_certificates c ON c.certificate_id = d.epc_certificate_id
WHERE l.listing_id = $1
"""


class EpcRepository:
    """epc_certificates and epc_postcodes, and the floor areas they give sales."""

    def __init__(self, pool: asyncpg.Pool):
        self.pool = pool

    async def postcodes_to_fetch(self, districts: Sequence[str], since: date, limit: Optional[int] = None) -> List[str]:
        """The postcodes of the sales to value without a floor area that
        were never searched, or were searched before the sale was loaded or
        changed: a certificate lodged for a sale since is found then."""
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                f"""SELECT DISTINCT s.postcode FROM sold_prices s
                    WHERE {_to_value(2, 3)} AND s.postcode <> ''
                      AND split_part(s.postcode, ' ', 1) = ANY($1::text[])
                      -- not searched yet, or searched before this sale came or changed (FR-12.8)
                      AND NOT EXISTS (SELECT 1 FROM epc_postcodes p
                                      WHERE p.postcode = s.postcode AND p.fetched_at >= s.updated_at)
                    ORDER BY 1 LIMIT $4""", list(districts), list(VALUED_TYPES), since, limit)
        return [r["postcode"] for r in rows]

    async def store(self, certificates: Sequence[Certificate], postcodes: Iterable[str] = ()) -> int:
        """Store certificates (a known floor area marks it read in full), and
        record postcodes, with those of the certificates, as looked up, with
        how many each had. Returns the certificates stored."""
        counts: Dict[str, int] = {p: 0 for p in postcodes}
        for c in certificates:
            counts[c.postcode] = counts.get(c.postcode, 0) + 1
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                if certificates:
                    await conn.execute(_STORE_SQL, *[[getattr(c, col) for c in certificates] for col in _STORE_COLUMNS])
                if counts:
                    await conn.execute(
                        """INSERT INTO epc_postcodes (postcode, certificates)
                           SELECT * FROM unnest($1::text[], $2::int[])
                           ON CONFLICT (postcode) DO UPDATE SET certificates = EXCLUDED.certificates,
                                                                fetched_at = now()""",
                        list(counts), list(counts.values()))
        return len(certificates)

    async def listing_postcodes(self, limit: Optional[int] = None, searched_within_days: int = 90) -> List[str]:
        """The full postcodes to read for houses for sale whose listings give
        no floor area, those still on the market first: each house's own,
        and, where its own does not size it yet (fewer than three
        certificates like it), the others of its postcode sector that its
        street's sales are in (FR-12.10). Of those, the ones not searched
        within searched_within_days, or holding a house's latest
        certificate not read for its form."""
        async with self.pool.acquire() as conn:
            houses = await conn.fetch(_UNSIZED_SQL, CERTIFICATES_NEEDED)
            sectors = sorted({h["postcode"][:-2] for h in houses if not h["enough"]})
            on_street: Dict[Tuple[str, str], set] = defaultdict(set)
            if sectors:
                for r in await conn.fetch(
                        """SELECT DISTINCT postcode, street FROM sold_prices
                           WHERE left(postcode, -2) = ANY($1::text[]) AND street IS NOT NULL""", sectors):
                    key = normalise_street(r["street"])
                    if key:
                        on_street[(r["postcode"][:-2], key)].add(r["postcode"])
            live: Dict[str, bool] = {}
            for h in houses:
                postcodes = {h["postcode"]}
                if not h["enough"]:
                    postcodes |= on_street.get((h["postcode"][:-2], normalise_street(h["street"]) or ""), set())
                for postcode in postcodes:
                    live[postcode] = live.get(postcode, False) or h["live"]
            rows = await conn.fetch(
                f"""SELECT u.postcode FROM unnest($1::text[]) u (postcode)
                    LEFT JOIN epc_postcodes p ON p.postcode = u.postcode
                    WHERE p.fetched_at IS NULL OR p.fetched_at < now() - make_interval(days => $2)
                       OR EXISTS (SELECT 1 FROM ({_LATEST}) c WHERE c.form_read_at IS NULL)""",
                list(live), searched_within_days)
        found = sorted((r["postcode"] for r in rows), key=lambda p: (not live[p], p))
        return found[:limit] if limit else found

    async def searched_within(self, postcode: str, days: int) -> bool:
        return bool(await self.pool.fetchval(
            "SELECT 1 FROM epc_postcodes WHERE postcode = $1 AND fetched_at >= now() - make_interval(days => $2)",
            postcode, days))

    async def to_read_for_form(self, postcode: str, limit: int) -> List[str]:
        """The latest certificate of each house of a postcode (no flat), of
        those not read for their form yet, the latest lodged first."""
        rows = await self.pool.fetch(
            f"""SELECT certificate_id FROM ({_LATEST.replace("u.postcode", "$1")}) latest
               WHERE form_read_at IS NULL
               ORDER BY lodged_on DESC NULLS LAST
               LIMIT $2""", postcode, limit)
        return [r["certificate_id"] for r in rows]

    async def store_details(self, certificate_id: str, details: Optional[Details], conn=None) -> None:
        """What reading a certificate found; read even when it found
        nothing, so it is not read again."""
        d = details or Details(None, None, None, None)
        await (conn or self.pool).execute(
            """UPDATE epc_certificates
               SET floor_m2 = coalesce($2, floor_m2), built_form = $3, property_type = $4, kind = $5,
                   habitable_rooms = $6, built_year = coalesce($7, built_year), form_read_at = now(),
                   age_read_at = now(),
                   details_at = CASE WHEN $2::numeric IS NOT NULL THEN now() ELSE details_at END
               WHERE certificate_id = $1""",
            certificate_id, d.floor_m2, d.built_form, d.property_type, d.kind, d.habitable_rooms,
            d.built_year)

    async def _store_area(self, conn, certificate_id: str, area: Optional[float]) -> None:
        await conn.execute("UPDATE epc_certificates SET floor_m2 = $2, details_at = now() WHERE certificate_id = $1",
                           certificate_id, area)

    async def match(self, since: date, fetch_area: Optional[FetchArea] = None) -> Tuple[int, int, int]:
        """Give the sales to value that have no floor area, in postcodes looked
        up, their certificate's. Returns (sales looked at, sales given one,
        certificates read in full)."""
        async with self.pool.acquire() as conn:
            postcodes = [r["postcode"] for r in await conn.fetch(
                f"""SELECT DISTINCT postcode FROM sold_prices
                    WHERE {_to_value(1, 2)} AND postcode IN (SELECT postcode FROM epc_postcodes)
                    ORDER BY 1""", list(VALUED_TYPES), since)]
        looked = matched = read = 0
        for start in range(0, len(postcodes), MATCH_CHUNK):
            chunk = postcodes[start:start + MATCH_CHUNK]
            async with self.pool.acquire() as conn:
                sales = await conn.fetch(
                    f"""SELECT transaction_id, postcode, paon, saon, street, sold_on FROM sold_prices
                        WHERE {_to_value(2, 3)} AND postcode = ANY($1::text[])""", chunk, list(VALUED_TYPES), since)
                certificates: Dict[str, List[Certificate]] = defaultdict(list)
                known: Dict[str, Tuple[Optional[float], bool]] = {}
                for r in await conn.fetch(
                        f"""SELECT {', '.join(_CERT_COLUMNS)}, details_at IS NOT NULL AS read
                            FROM epc_certificates WHERE postcode = ANY($1::text[])""", chunk):
                    row = dict(r)
                    was_read = row.pop("read")
                    area = float(row["floor_m2"]) if row["floor_m2"] is not None else None
                    certificates[r["postcode"]].append(Certificate(**{**row, "floor_m2": area}))
                    known[r["certificate_id"]] = (area, was_read or area is not None)
                found = []
                for sale in sales:
                    mine = [c for c in certificates.get(sale["postcode"], ())
                            if is_certificate_of(c, sale["paon"], sale["saon"], sale["street"])]
                    for c in in_preference(sale["sold_on"], mine):
                        area, was_read = known[c.certificate_id]
                        if area is None and not was_read and fetch_area is not None:
                            try:
                                got = await fetch_area(c.certificate_id)
                            except NotNow:
                                continue
                            if isinstance(got, Details):     # the form too (Alembic 059)
                                await self.store_details(c.certificate_id, got, conn)
                                area = got.floor_m2 if got else None
                            else:
                                area = got
                                await self._store_area(conn, c.certificate_id, area)
                            known[c.certificate_id] = (area, True)
                            read += 1
                        if area:
                            found.append((sale["transaction_id"], area, c.lodged_on, c.certificate_id))
                            break
                if found:
                    await conn.execute(
                        """UPDATE sold_prices s SET floor_m2 = f.area, epc_lodged_on = f.lodged,
                                                    epc_certificate_id = f.certificate, updated_at = now()
                           FROM unnest($1::uuid[], $2::numeric[], $3::date[], $4::text[])
                                AS f(id, area, lodged, certificate)
                           WHERE s.transaction_id = f.id""", *[list(column) for column in zip(*found)])
            looked += len(sales)
            matched += len(found)
        return looked, matched, read

    async def link_sales(self) -> int:
        """Give each sale sized before Alembic 065 the certificate its floor
        area came from: of its address, lodged on the day and of the area
        stored with it. Returns the sales given one."""
        unlinked = "floor_m2 IS NOT NULL AND epc_lodged_on IS NOT NULL AND epc_certificate_id IS NULL"
        postcodes = [r["postcode"] for r in await self.pool.fetch(
            f"SELECT DISTINCT postcode FROM sold_prices WHERE {unlinked} ORDER BY 1")]
        linked = 0
        for start in range(0, len(postcodes), MATCH_CHUNK):
            chunk = postcodes[start:start + MATCH_CHUNK]
            certificates: Dict[Tuple, List[Certificate]] = defaultdict(list)
            for r in await self.pool.fetch(
                    f"""SELECT {', '.join(_CERT_COLUMNS)} FROM epc_certificates
                        WHERE postcode = ANY($1::text[]) AND floor_m2 IS NOT NULL""", chunk):
                certificates[(r["postcode"], r["lodged_on"], r["floor_m2"])].append(Certificate(**dict(r)))
            found = []
            for s in await self.pool.fetch(
                    f"""SELECT transaction_id, postcode, paon, saon, street, floor_m2, epc_lodged_on
                        FROM sold_prices WHERE {unlinked} AND postcode = ANY($1::text[])""", chunk):
                mine = next((c for c in certificates.get((s["postcode"], s["epc_lodged_on"], s["floor_m2"]), ())
                             if is_certificate_of(c, s["paon"], s["saon"], s["street"])), None)
                if mine:
                    found.append((s["transaction_id"], mine.certificate_id))
            if found:       # updated_at stays: the sale itself did not change (postcodes_to_fetch)
                await self.pool.execute(
                    """UPDATE sold_prices s SET epc_certificate_id = f.certificate
                       FROM unnest($1::uuid[], $2::text[]) AS f(id, certificate)
                       WHERE s.transaction_id = f.id""", *[list(column) for column in zip(*found)])
            linked += len(found)
        return linked

    async def forms_to_read(self, since: date, sales: Optional[Sequence] = None) -> List[str]:
        """The certificates not read for their form yet of the sales that
        value a house since a date, or of these sales only (transaction
        IDs): those registered detached or semi-detached first, as only
        theirs can change what a house is valued from, the latest first."""
        rows = await self.pool.fetch(
            """SELECT c.certificate_id
               FROM sold_prices s
               JOIN epc_certificates c ON c.certificate_id = s.epc_certificate_id
               WHERE c.form_read_at IS NULL AND s.category = 'A' AND s.property_type = ANY($1::text[])
                 AND s.sold_on >= $2 AND ($3::uuid[] IS NULL OR s.transaction_id = ANY($3::uuid[]))
               GROUP BY c.certificate_id
               ORDER BY bool_or(s.property_type IN ('D', 'S')) DESC, max(s.sold_on) DESC, c.certificate_id""",
            list(VALUED_TYPES), since, None if sales is None else list(sales))
        return [r["certificate_id"] for r in rows]

    async def ages_to_read(self, since: date, sales: Optional[Sequence] = None,
                           listing_id: Optional[str] = None) -> List[str]:
        """The certificates not asked yet when their house was built, and
        not saying: the houses' own first, then those of the sales that
        value a house since a date, the latest first; or, of a listing,
        its house's own and these sales' (transaction IDs) only."""
        rows = await self.pool.fetch(
            """SELECT x.certificate_id FROM (
                   SELECT d.epc_certificate_id AS certificate_id, 0 AS o, NULL::date AS sold_on
                   FROM dwellings d
                   WHERE d.epc_certificate_id IS NOT NULL
                     AND ($4::text IS NULL OR d.id = (SELECT l.dwelling_id FROM listings l WHERE l.listing_id = $4))
                   UNION ALL
                   SELECT s.epc_certificate_id, 1, s.sold_on FROM sold_prices s
                   WHERE s.epc_certificate_id IS NOT NULL AND s.category = 'A'
                     AND s.property_type = ANY($1::text[]) AND s.sold_on >= $2
                     AND ($3::uuid[] IS NULL OR s.transaction_id = ANY($3::uuid[]))
               ) x
               JOIN epc_certificates c ON c.certificate_id = x.certificate_id
               WHERE c.built_year IS NULL AND c.age_read_at IS NULL
               GROUP BY x.certificate_id
               ORDER BY min(x.o), max(x.sold_on) DESC NULLS LAST, x.certificate_id""",
            list(VALUED_TYPES), since, None if sales is None else list(sales), listing_id)
        return [r["certificate_id"] for r in rows]

    async def postcodes_without_age(self, listing_id: Optional[str] = None) -> List[str]:
        """The full postcodes of houses for sale and on the market whose age
        nothing tells (house_built), or of a listing's house, that still
        have too few certificates asked for it, the most such houses
        first."""
        rows = await self.pool.fetch(
            f"""SELECT h.postcode FROM (
                    SELECT DISTINCT ON (d.id) d.id, upper(trim(d.postcode)) AS postcode, l.listing_id
                    FROM listings l
                    JOIN dwellings d          ON d.id = l.dwelling_id
                    JOIN v_listing_latest v   ON v.listing_id = l.listing_id
                    LEFT JOIN offer_types ot  ON ot.id = v.offer_type_id
                    LEFT JOIN statuses st     ON st.id = v.status_id
                    WHERE coalesce(ot.name, '') <> 'For rent' AND upper(trim(d.postcode)) ~ '{FULL_POSTCODE}'
                      AND CASE WHEN $1::text IS NULL THEN coalesce(upper(st.name) <> 'OFF THE MARKET', true)
                               ELSE l.listing_id = $1 END
                    ORDER BY d.id, l.listing_id
                ) h
                WHERE NOT EXISTS (SELECT 1 FROM house_built(h.listing_id))
                  AND (SELECT count(*) FROM epc_certificates c
                       WHERE c.postcode = h.postcode AND c.age_read_at IS NOT NULL) < {AGES_PER_POSTCODE}
                GROUP BY h.postcode
                ORDER BY count(*) DESC, h.postcode""", listing_id)
        return [r["postcode"] for r in rows]

    async def to_read_for_age(self, postcode: str) -> List[str]:
        """The latest certificates of a postcode's houses (no flat) to ask
        when they were built, enough with those asked already."""
        rows = await self.pool.fetch(
            f"""SELECT c.certificate_id FROM ({_LATEST.replace("u.postcode", "$1")}) latest
                JOIN epc_certificates c USING (certificate_id)
                WHERE c.built_year IS NULL AND c.age_read_at IS NULL
                ORDER BY c.lodged_on DESC NULLS LAST
                LIMIT greatest($2 - (SELECT count(*) FROM epc_certificates a
                                     WHERE a.postcode = $1 AND a.age_read_at IS NOT NULL), 0)""",
            postcode, AGES_PER_POSTCODE)
        return [r["certificate_id"] for r in rows]

    async def ages_known(self, since: date) -> Tuple[int, int]:
        """How many sales value a house since a date, and of how many the
        built year is known."""
        row = await self.pool.fetchrow(
            """SELECT count(*) AS sales, count(*) FILTER (WHERE c.built_year IS NOT NULL OR s.new_build) AS known
               FROM sold_prices s LEFT JOIN epc_certificates c ON c.certificate_id = s.epc_certificate_id
               WHERE s.category = 'A' AND s.property_type = ANY($1::text[]) AND s.floor_m2 IS NOT NULL
                 AND s.sold_on >= $2""", list(VALUED_TYPES), since)
        return row["sales"], row["known"]

    async def type_conflicts(self, since: date, sales: Optional[Sequence] = None) -> Tuple[int, List[Dict]]:
        """The sales that value a house since a date (or these only) whose
        certificate's form was read: how many, and those whose type is not
        their certificate's, the latest first."""
        rows = await self.pool.fetch(
            """SELECT s.transaction_id, s.sold_on, s.price, s.paon, s.saon, s.street, s.postcode,
                      s.property_type::text AS property_type, c.kind,
                      certificate_form(c.built_form, c.kind) AS form
               FROM sold_prices s
               JOIN epc_certificates c ON c.certificate_id = s.epc_certificate_id
               WHERE c.kind IS NOT NULL AND s.category = 'A' AND s.property_type = ANY($1::text[])
                 AND s.sold_on >= $2 AND ($3::uuid[] IS NULL OR s.transaction_id = ANY($3::uuid[]))
               ORDER BY s.sold_on DESC, s.transaction_id""",
            list(VALUED_TYPES), since, None if sales is None else list(sales))
        return len(rows), [dict(r) for r in rows if r["kind"] != r["property_type"]]

    async def read_area(self, conn, certificate_id: str, fetch_area: FetchArea) -> Optional[float]:
        """Read a certificate in full through fetch_area and store what it
        found (its form too, from a client that reads it); NotNow when it
        cannot be read this time."""
        got = await fetch_area(certificate_id)
        if isinstance(got, Details):
            await self.store_details(certificate_id, got, conn)
            return got.floor_m2
        await self._store_area(conn, certificate_id, got)
        return got

    async def houses_to_match(self, limit: Optional[int] = None) -> List[Dict]:
        """The houses to give their own certificate (_HOUSES_SQL)."""
        return [dict(r) for r in await self.pool.fetch(_HOUSES_SQL, limit)]

    async def match_houses(self, houses: Sequence[Dict], fetch_area: Optional[FetchArea] = None) -> Tuple[int, int]:
        """Give each house its own certificate: of its postcode's, those of
        its UPRN, else those of its address (is_certificate_of), the latest
        lodged with a floor area, one not known yet read in full once. A
        house none names has none. Returns (houses with one, certificates
        read)."""
        matched = read = 0
        by_postcode: Dict[str, List[Dict]] = defaultdict(list)
        for h in houses:
            by_postcode[h["postcode"]].append(h)
        postcodes = sorted(by_postcode)
        for start in range(0, len(postcodes), MATCH_CHUNK):
            chunk = postcodes[start:start + MATCH_CHUNK]
            async with self.pool.acquire() as conn:
                certificates: Dict[str, List[Certificate]] = defaultdict(list)
                known: Dict[str, Tuple[Optional[float], bool]] = {}
                for r in await conn.fetch(
                        f"""SELECT {', '.join(_CERT_COLUMNS)}, details_at IS NOT NULL OR form_read_at IS NOT NULL
                                   AS read
                            FROM epc_certificates WHERE postcode = ANY($1::text[])""", chunk):
                    row = dict(r)
                    was_read = row.pop("read")
                    area = float(row["floor_m2"]) if row["floor_m2"] is not None else None
                    certificates[r["postcode"]].append(Certificate(**{**row, "floor_m2": area}))
                    known[r["certificate_id"]] = (area, was_read or area is not None)
                changed: List[Tuple[int, Optional[str]]] = []
                for postcode in chunk:
                    for house in by_postcode[postcode]:
                        found = await self._own(conn, house, certificates.get(postcode, []), known, fetch_area)
                        read += found[1]
                        matched += found[0] is not None
                        if found[0] != house["epc_certificate_id"]:
                            changed.append((house["id"], found[0]))
                if changed:
                    await conn.execute(
                        """UPDATE dwellings d SET epc_certificate_id = c.certificate_id, updated_at = now()
                           FROM unnest($1::bigint[], $2::text[]) AS c (id, certificate_id)
                           WHERE d.id = c.id AND NOT d.epc_by_hand""",
                        [c[0] for c in changed], [c[1] for c in changed])
        return matched, read

    async def _own(self, conn, house: Dict, certificates: Sequence[Certificate],
                   known: Dict[str, Tuple[Optional[float], bool]],
                   fetch_area: Optional[FetchArea]) -> Tuple[Optional[str], int]:
        """A house's own certificate among its postcode's, and how many
        certificates were read in full to find it."""
        mine = [c for c in certificates if house["uprn"] and c.uprn == house["uprn"]] or \
            [c for c in certificates if house["paon"] and is_certificate_of(c, house["paon"], house["saon"],
                                                                             house["street"])]
        read = 0
        for c in sorted((c for c in mine if c.lodged_on), key=lambda c: (c.lodged_on, c.certificate_id),
                        reverse=True):
            area, was_read = known[c.certificate_id]
            if area is None and not was_read and fetch_area is not None:
                try:
                    area = await self.read_area(conn, c.certificate_id, fetch_area)
                except NotNow:
                    continue
                known[c.certificate_id] = (area, True)
                read += 1
            if area:
                return c.certificate_id, read
        return None, read

    async def house_certificate(self, listing_id: str) -> Optional[Dict]:
        """A listing's house, its postcode, and its own certificate if it has
        one; None for a listing not stored."""
        row = await self.pool.fetchrow(_HOUSE_CERTIFICATE_SQL, listing_id)
        return dict(row) if row else None

    async def certificate(self, certificate_id: str) -> Optional[Dict]:
        row = await self.pool.fetchrow(
            """SELECT certificate_id, postcode, floor_m2, lodged_on,
                      details_at IS NOT NULL OR form_read_at IS NOT NULL AS read,
                      concat_ws(', ', address1, address2, address3, address4) AS address
               FROM epc_certificates WHERE certificate_id = $1""", certificate_id)
        return dict(row) if row else None

    async def set_house_certificate(self, dwelling_id: int, certificate_id: Optional[str], by_hand: bool) -> None:
        """Set a house's certificate by hand (None: it has none), or with
        by_hand false leave it to the next match."""
        await self.pool.execute(
            """UPDATE dwellings SET epc_certificate_id = $2, epc_by_hand = $3, updated_at = now()
               WHERE id = $1""", dwelling_id, certificate_id, by_hand)
