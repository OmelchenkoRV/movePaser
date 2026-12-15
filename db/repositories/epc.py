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
"""
from collections import defaultdict
from datetime import date
from typing import Awaitable, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

import asyncpg

from utils.epc import Certificate, in_preference, is_certificate_of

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

FetchArea = Callable[[str], Awaitable[Optional[float]]]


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
                                area = await fetch_area(c.certificate_id)
                            except NotNow:
                                continue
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
