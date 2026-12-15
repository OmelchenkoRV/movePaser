"""
Sold prices CLI (FR-12.1, FR-12.3): HM Land Registry's Price Paid Data for
the postcode districts the house search covers, in sold_prices.

Usage:
    python manage_sold_prices.py load [YEAR ...] [--district RG30 ...] [--file FILE]
    python manage_sold_prices.py update [--district RG30 ...] [--file FILE]
    python manage_sold_prices.py coordinates
    python manage_sold_prices.py summary

load         the yearly files, 2022 to this year unless years are named,
             keeping the sales in the districts: those of the postcodes
             the listings were placed in, or those named. A sale is stored
             by its transaction ID, so loading a year again changes
             nothing. A file is about 100 to 200 MB, read as it downloads.
update       the current month's file: the sales lodged in the month, and
             changes to and deletions of earlier ones. Run it monthly.
coordinates  give the sales without coordinates those of their postcode
             (postcodes.io), or a retired postcode's last ones, marking
             the sale postcode_retired; load and update end with it.
summary      the sales stored, by postcode district.

--file reads a file downloaded already instead, such as one put in
/opt/movepaser/viewings_inbox on the server (/app/viewings_inbox in the
worker). Only category A sales, ordinary sales at full market value, are
used to value a house; category B sales are stored too, marked.

Contains HM Land Registry data (c) Crown copyright and database right
2021, licensed under the Open Government Licence v3.0.
"""
import argparse
import asyncio
import os
import sys
from datetime import date
from typing import AsyncIterator, List, Optional, Sequence

import asyncpg

from db.config import DB_CONFIG
from db.repositories.sold_prices import Applied, SoldPriceRepository
from manage_watchlist import UsageError
from utils.price_paid import ATTRIBUTION, FIRST_YEAR, MONTHLY_URL, Reading, district, download_lines, kept, yearly_url

BATCH = 5000            # sales stored in one transaction


async def _lines(source: str) -> AsyncIterator[str]:
    """The lines of a URL, as it downloads, or of a local file."""
    if source.startswith(("https://", "http://")):
        async for line in download_lines(source):
            yield line
    else:
        with open(source, encoding="utf-8", errors="replace", newline="") as f:
            for line in f:
                yield line


async def read_into(repo: SoldPriceRepository, source: str, districts: Sequence[str]):
    """Store the sales of a file in these districts, BATCH at a time.
    Returns (Reading, Applied)."""
    wanted = {d.upper() for d in districts}
    reading, applied, batch = Reading(), Applied(), []
    number = 0
    async for line in _lines(source):
        number += 1
        sale = kept(line, number, wanted, reading)
        if sale is not None:
            batch.append(sale)
        if len(batch) >= BATCH:
            applied += await repo.apply(batch)
            batch = []
    if batch:
        applied += await repo.apply(batch)
    return reading, applied


def _report(name: str, districts: Sequence[str], reading: Reading, applied: Applied) -> None:
    print(f"{name}: {reading.read:,} rows read, {reading.kept:,} kept in {', '.join(districts)}: "
          f"{applied.added:,} added, {applied.changed:,} changed, {applied.unchanged:,} unchanged, "
          f"{applied.deleted:,} deleted")
    if reading.no_postcode:
        print(f"  {reading.no_postcode:,} without a postcode (land and new plots), skipped")
    if reading.unreadable:
        print(f"  {reading.unreadable:,} rows not read: {'; '.join(reading.problems)}")


async def _districts(repo: SoldPriceRepository, named: Optional[List[str]]) -> List[str]:
    if named:
        districts = sorted({district(d) or "" for d in named})
        if "" in districts:
            raise UsageError(f"Not a postcode district: {', '.join(d for d in named if not district(d))}")
        return districts
    districts = await repo.districts()
    if not districts:
        raise UsageError("No postcode districts known from the listings: name them, e.g. --district RG30")
    return districts


async def _files(repo: SoldPriceRepository, sources: List[str], named: Optional[List[str]]) -> int:
    districts = await _districts(repo, named)
    failed = 0
    for source in sources:
        try:
            reading, applied = await read_into(repo, source, districts)
        except Exception as e:      # a download refused or cut off: report it and go on
            print(f"{source.rsplit('/', 1)[-1]}: not read: {e}")
            failed += 1
            continue
        _report(source.rsplit("/", 1)[-1], districts, reading, applied)
    await coordinates(repo)
    print(ATTRIBUTION)
    return 1 if failed else 0


async def load(repo: SoldPriceRepository, years: List[int], file: Optional[str], named: Optional[List[str]]) -> int:
    if file:
        return await _files(repo, [file], named)
    this_year = date.today().year
    for year in years:
        if not 1995 <= year <= this_year:
            raise UsageError(f"No yearly file for {year}")
    years = years or list(range(FIRST_YEAR, this_year + 1))
    return await _files(repo, [yearly_url(y) for y in years], named)


async def update(repo: SoldPriceRepository, file: Optional[str], named: Optional[List[str]]) -> int:
    return await _files(repo, [file or MONTHLY_URL], named)


def postcodes_client():
    """The postcodes.io client; tests replace it."""
    from workers.geocoding.api_client import PostcodesIOClient
    return PostcodesIOClient()


async def coordinates(repo: SoldPriceRepository) -> int:
    """Give the sales without coordinates those of their postcode, or the
    last ones of a postcode since retired, marked so."""
    postcodes = await repo.without_coordinates()
    if not postcodes:
        print("Coordinates: every sale has them")
        return 0
    try:
        async with postcodes_client() as client:
            found = await client.lookup_postcodes(postcodes)
            missing = [p for p in postcodes if not found.get(p)]
            retired = {}
            for postcode in missing:
                where = await client.lookup_retired_postcode(postcode)
                if where:
                    retired[postcode] = where
    except Exception as e:          # postcodes.io down: the next run tries again
        print(f"Coordinates: {len(postcodes):,} postcodes not looked up: {e}")
        return 1
    located = {p: c for p, c in found.items() if c}
    placed = await repo.set_coordinates(located) + await repo.set_coordinates(retired, retired=True)
    unknown = sorted(set(missing) - set(retired))
    print(f"Coordinates: {len(located):,} of {len(postcodes):,} postcodes found"
          + (f", {len(retired):,} more as retired postcodes" if retired else "")
          + f", {placed:,} sales placed"
          + (f"; not known: {', '.join(unknown[:10])}{' ...' if len(unknown) > 10 else ''}" if unknown else ""))
    return 0


async def summary(repo: SoldPriceRepository) -> int:
    rows = await repo.summary()
    if not rows:
        print("No sales stored: run load")
        return 0
    print(f"{'District':<9} {'Sales':>7} {'Cat. A':>7} {'From':<10} {'To':<10} {'Located':>7} {'Retired':>7}")
    for r in rows:
        print(f"{r['district']:<9} {r['sales']:>7,} {r['category_a']:>7,} {r['first']:%Y-%m-%d} "
              f"{r['last']:%Y-%m-%d} {r['located']:>7,} {r['retired']:>7,}")
    print(ATTRIBUTION)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="HM Land Registry sold prices (FR-12)",
                                     formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    lo = sub.add_parser("load", help="load the yearly files")
    lo.add_argument("years", nargs="*", type=int, metavar="YEAR")
    up = sub.add_parser("update", help="apply the current month's file")
    for p in (lo, up):
        p.add_argument("--district", action="append", metavar="RG30", help="a postcode district to keep; repeat")
        p.add_argument("--file", help="a file downloaded already, read instead")
    sub.add_parser("coordinates", help="look up the coordinates of sales without them")
    sub.add_parser("summary", help="the sales stored, by postcode district")
    return parser


async def run(args) -> int:
    pool = await asyncpg.create_pool(**DB_CONFIG, min_size=1, max_size=2)
    try:
        repo = SoldPriceRepository(pool)
        if args.command == "load":
            return await load(repo, args.years, args.file, args.district)
        if args.command == "update":
            return await update(repo, args.file, args.district)
        if args.command == "coordinates":
            return await coordinates(repo)
        return await summary(repo)
    finally:
        await pool.close()


def main(argv: Optional[List[str]] = None) -> int:
    from utils.logging_config import setup_logging
    os.environ["LOG_LEVEL"] = "WARNING"
    setup_logging()

    args = build_parser().parse_args(argv)
    try:
        return asyncio.run(run(args))
    except UsageError as e:
        print(f"Error: {e}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
