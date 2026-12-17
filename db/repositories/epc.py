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
  floor area, the live first (FR-12.10); to_read_for_form: the latest
  certificate of each address in a postcode not read for its form yet;
  store_details: what such a read found (Alembic 059). typical_area in
  db/estimate_price.sql sizes such a house from them.
"""
from collections import defaultdict
from datetime import date
from typing import Awaitable, Callable, Dict, Iterable, List, Optional, Sequence, Tuple, Union

import asyncpg

from utils.epc import Certificate, Details, in_preference, is_certificate_of

VALUED_TYPES = ("D", "S", "T")

_CERT_COLUMNS = ("certificate_id", "postcode", "address1", "address2", "address3", "address4", "uprn", "floor_m2",
                 "lodged_on")
_CERT_TYPES = ("text", "text", "text", "text", "text", "text", "text", "numeric", "date")
_STORE_SQL = f"""
    INSERT INTO epc_certificates ({", ".join(_CERT_COLUMNS)})
    SELECT * FROM unnest({", ".join(f"${i}::{t}[]" for i, t in enumerate(_CERT_TYPES, start=1))})
    ON CONFLICT (certificate_id) DO UPDATE SET
        {", ".join(f"{c} = EXCLUDED.{c}" for c in _CERT_COLUMNS[1:-2])},
        floor_m2 = coalesce(EXCLUDED.floor_m2, epc_certificates.floor_m2),
        lodged_on = EXCLUDED.lodged_on,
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

FetchArea = Callable[[str], Awaitable[Union[None, float, Details]]]

# The latest certificate of each address of a postcode (u.postcode): one
# per UPRN, or per address where the register has none.
_LATEST = """SELECT DISTINCT ON (coalesce(uprn, lower(concat_ws(',', address1, address2, address3, address4))))
                    certificate_id, form_read_at, lodged_on
             FROM epc_certificates WHERE postcode = u.postcode
             ORDER BY coalesce(uprn, lower(concat_ws(',', address1, address2, address3, address4))),
                      lodged_on DESC NULLS LAST"""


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
                    await conn.execute(_STORE_SQL, *[[getattr(c, col) for c in certificates] for col in _CERT_COLUMNS])
                if counts:
                    await conn.execute(
                        """INSERT INTO epc_postcodes (postcode, certificates)
                           SELECT * FROM unnest($1::text[], $2::int[])
                           ON CONFLICT (postcode) DO UPDATE SET certificates = EXCLUDED.certificates,
                                                                fetched_at = now()""",
                        list(counts), list(counts.values()))
        return len(certificates)

    async def listing_postcodes(self, limit: Optional[int] = None, searched_within_days: int = 90) -> List[str]:
        """The full postcodes of houses for sale whose listings give no
        floor area (no plan, no agent's size), those still on the market
        first: the postcodes not searched within searched_within_days, or
        holding a certificate not read for its form."""
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """WITH unsized AS (
                       SELECT upper(trim(d.postcode)) AS postcode,
                              bool_or(coalesce(upper(st.name) <> 'OFF THE MARKET', true)) AS live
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
                         AND upper(trim(d.postcode)) ~ '^[A-Z]{1,2}[0-9][A-Z0-9]? [0-9][A-Z]{2}$'
                       GROUP BY 1
                   )
                   SELECT u.postcode FROM unsized u
                   LEFT JOIN epc_postcodes p ON p.postcode = u.postcode
                   WHERE p.fetched_at IS NULL OR p.fetched_at < now() - make_interval(days => $2)
                      OR EXISTS (SELECT 1 FROM (""" + _LATEST + """) c WHERE c.form_read_at IS NULL)
                   ORDER BY u.live DESC, u.postcode
                   LIMIT $1""", limit, searched_within_days)
        return [r["postcode"] for r in rows]

    async def searched_within(self, postcode: str, days: int) -> bool:
        return bool(await self.pool.fetchval(
            "SELECT 1 FROM epc_postcodes WHERE postcode = $1 AND fetched_at >= now() - make_interval(days => $2)",
            postcode, days))

    async def to_read_for_form(self, postcode: str, limit: int) -> List[str]:
        """The latest certificate of each address of a postcode, of those
        not read for their form yet, the latest lodged first."""
        rows = await self.pool.fetch(
            """SELECT certificate_id FROM (""" + _LATEST.replace("u.postcode", "$1") + """) latest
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
                   habitable_rooms = $6, form_read_at = now(),
                   details_at = CASE WHEN $2::numeric IS NOT NULL THEN now() ELSE details_at END
               WHERE certificate_id = $1""",
            certificate_id, d.floor_m2, d.built_form, d.property_type, d.kind, d.habitable_rooms)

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
                            found.append((sale["transaction_id"], area, c.lodged_on))
                            break
                if found:
                    await conn.execute(
                        """UPDATE sold_prices s SET floor_m2 = f.area, epc_lodged_on = f.lodged, updated_at = now()
                           FROM unnest($1::uuid[], $2::numeric[], $3::date[]) AS f(id, area, lodged)
                           WHERE s.transaction_id = f.id""",
                        [f[0] for f in found], [f[1] for f in found], [f[2] for f in found])
            looked += len(sales)
            matched += len(found)
        return looked, matched, read
