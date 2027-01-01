"""
Sold prices CLI (FR-12): HM Land Registry's Price Paid Data for the
postcode districts the house search covers, in sold_prices, and the UK
House Price Index that brings their prices to today.

Usage:
    python manage_sold_prices.py load [YEAR ...] [--district RG30 ...] [--file FILE]
    python manage_sold_prices.py update [--district RG30 ...] [--file FILE]
    python manage_sold_prices.py coordinates
    python manage_sold_prices.py areas [--district RG30 ...] [--limit N] [--since YYYY-MM-DD] [--file FILE ...] [--no-listings]
    python manage_sold_prices.py hpi [--month YYYY-MM] [--file FILE]
    python manage_sold_prices.py show LISTING_ID [--radius KM] [--tolerance 0.25] [--type D|S|T|F] [--area M2]
                                          [--age [YEARS]] [--built YEAR]
    python manage_sold_prices.py type LISTING_ID D|S|T|F|O|none
    python manage_sold_prices.py type --file FILE
    python manage_sold_prices.py condition LISTING_ID [LEVEL|none|auto] [--aspect ASPECT] [--note TEXT]
    python manage_sold_prices.py certificate LISTING_ID [NUMBER|none|auto]
    python manage_sold_prices.py check-types [LISTING_ID] [--limit N]
    python manage_sold_prices.py ages [LISTING_ID] [--limit N]
    python manage_sold_prices.py backtest [--area-factor 0.95] [--own-epc] [--no-own-certificate] [--no-typical-area]
                                          [--no-certificate-area]
                                          [--area-cap 1.3 | --no-area-cap] [--trend]
                                          [--estate [--estate-km 0.3] [--estate-k 3]] [--street-cap 1.1]
                                          [--age [YEARS] [--own-age]]
                                          [--worst 10] [--calibrate]
    python manage_sold_prices.py summary

load         the yearly files, 2022 to this year unless years are named,
             keeping the sales in the districts: those of the postcodes
             the listings were placed in, or those named. A sale is stored
             by its transaction ID, so loading a year again changes
             nothing. A file is about 100 to 200 MB, read as it downloads.
update       the current month's file: the sales lodged in the month, and
             changes to and deletions of earlier ones. Run it monthly.
coordinates  give the sales without coordinates or a local authority those
             of their postcode (postcodes.io), or a retired postcode's
             last coordinates, marking the sale postcode_retired, and the
             local authority most of its postcode sector lies in; load
             and update end with it.
areas        give the sales that value a house (category A sales of a
             detached, semi-detached or terraced house in the last 24
             months, or since --since) the total floor area of their
             address's Energy Performance Certificate (FR-12.2): each
             postcode not searched yet is searched in the register's API
             (EPC_API_TOKEN) and its certificates kept; each sale is matched
             to one by house number or name, flat and street, and that
             certificate read in full for its floor area. --file reads a
             bulk download (a zip or CSV of a local authority's domestic
             certificates) instead. Then the postcodes of houses for sale
             whose listings give no floor area, those on the market first
             (FR-12.10): each searched when not searched in the last 90
             days, and the latest certificate of each house in it (no
             flat) read for its floor area, built form and habitable
             rooms, which size such a house (typical_area); where its own
             postcode holds fewer than three like it, the other postcodes
             of its sector its street's sales are in too. Then each house
             of a listing with a house number or a UPRN and a full
             postcode is matched to its own certificate (FR-12.17): of its
             postcode's (searched when not in the last 90 days), the
             latest of its address with a floor area, which estimate_price
             values it at. --no-listings skips both.
             Stopped, it goes on where it stopped.
hpi          the UK House Price Index for the sales' local authorities,
             from the latest monthly full file (about 35 MB, read as it
             downloads), or --month's, or --file: by month and property
             type, from 2020 (FR-12.6). A revised figure replaces the one
             stored. Run it monthly, after the file comes out mid-month.
show         a house's estimate from its sold comparables and the sales
             themselves, as db/estimate_price.sql's estimate_price and
             sold_comps give them (load that file first): its own street
             and postcode first, then the rest nearest first, each sold
             price and today's, its area, price per m2, when its house was
             built and weight. --age weighs the sales by how near their
             houses are to it in age (FR-12.20), one YEARS older or newer
             (25) counting for a third; --built gives the house's own year
             when nothing stored does.
type         set the Land Registry type of a listing's house by hand, for
             a house whose listings and descriptions do not say it
             (dwellings.sale_type, Alembic 053): D detached, S semi-
             detached, T terraced (an end of terrace too), F a flat, O
             other, a house not to value from house sales; none clears
             it. --file reads lines of a listing ID or its Rightmove URL,
             a comma and the type, a letter or words ("T (End of
             Terrace)", "Link Detached"); a type that is none of these
             ("removed by agent", "Bungalow", "Park Home") is other.
certificate  a house's own Energy Performance Certificate (FR-12.17), which
             estimate_price values it at: with a certificate number, set
             by hand (its postcode searched in the register when the
             certificate is not stored, and read in full for its floor
             area); none, it has none; auto, matched by its address at
             the next areas run.
check-types  the sales whose Land Registry type is not their certificate's
             form (FR-12.18): of the sales that value a house (24 months),
             or of a listing's own comparables. Reads the certificates not
             read for their form yet, detached and semi-detached sales
             first, at most --limit a run (300); run again for the rest.
             A sale its certificate calls mid-terrace is listed; show
             marks it, and show and backtest --certificate-type count it
             as terraced.
ages         when houses were built (FR-12.20), from their certificates: a
             year or an age band. A certificate read since Alembic 066
             keeps it; this asks those read before: the houses' own, then
             those of the sales that value a house (24 months), the latest
             first, then a few in the postcode of each house for sale whose
             age nothing else tells. At most --limit a run (2,000); run
             again for the rest. With a listing, only its house's and the
             sales' it is valued from. areas --file, with a bulk download,
             gives them all at once.
condition    a house's condition, layout, construction and use: what its
             descriptions and plans say (house_condition) and what was set
             by hand. With a level (touch_up, modernise, refurbish,
             two_plus_one, non_standard, converted: house_condition_levels)
             it sets that level by hand on the listing's house, overriding
             what its descriptions and plans say for the level's aspect
             (house_condition_set, Alembic 062); none --aspect says the
             house has none of that aspect (a 2+1 read wrong), and auto
             --aspect leaves it to the descriptions and plans again.
             --note says why ("seen on the viewing"). Set on the house, a
             relisting keeps it.
backtest     how far the valuation is from what houses really sold for
             (Alembic 054): each house whose listing went sale agreed is
             linked to its own Land Registry sale (same street and type,
             near its pin, completed 2 weeks to 9 months later at 85% to
             105% of its asking price, the only sale that fits), valued as
             at the day its sale was agreed from earlier sales only, and
             stored beside its price. Prints the median error, the bias,
             the share within 10% and 20%, the asking prices' own error,
             and the sold houses' certificate area over the floorplan
             area valued; --area-factor values with the area converted,
             --own-epc at the certificate area of the sale it is linked to
             (what a true area is worth), --no-own-certificate at its
             plan's or agent's area though its own certificate is known
             (FR-12.17), --certificate-type counting a sale its
             certificate calls mid-terrace as terraced (FR-12.18),
             --no-typical-garage leaving in a garage the plan gives no
             size for (FR-12.19), --no-typical-area leaving a house with no
             area unvalued, as before the usual area of houses like it
             near it valued it, --no-certificate-area taking that usual
             area from listings near it only, not from its postcode's
             certificates first (FR-12.10), --no-area-cap valuing a listed area over
             1.2 times the usual one as listed (--area-cap another
             multiple), --trend carrying the House Price Index on to the
             day at its last 6 months' pace, --estate moving each estimate
             toward the sales next to the house (on its street or in its
             postcode, or within --estate-km; --estate-k of them move it
             half way, FR-12.13), --street-cap valuing a house at most that
             multiple of the highest sale on its street (FR-12.16), --age
             weighing the sales by age as show does, with --own-age from
             the year its own sale's certificate gives (what a known age is
             worth), each a variant of its own,
             reported by where its areas came from, by the quarter the
             sales were agreed, against the model as it is on the houses
             both valued, and for listed areas over 1.2 times the usual
             one (Alembic 055); --worst lists the furthest out. The index
             is read as published on the day valued. Estimates are made
             uncalibrated, and the report gives the calibration (FR-12.12):
             the median of what the houses sold for over their estimates,
             the error with it, and the factor fitted on the earlier half
             of the houses applied to the later half; --calibrate stores
             it as the setting valuation.calibration, which estimate_price
             multiplies every estimate from sales by from then on, when at
             least 30 houses were valued from sales and the factor fitted
             on the earlier half did not make the later half's error
             worse; else the stored one stays. It also gives the houses by
             how far the model was above their asking price, with how they
             sold against it, and the expected sale price (FR-12.14): the
             asking price moved toward the estimate by a weight fitted on
             what they sold for, beside the asking price alone, and fitted
             on the earlier half applied to the later half; --calibrate
             stores it as valuation.sale_weight and valuation.sale_shift
             when that beat the asking price alone, and estimate_price
             gives expected_price from it. And it gives the houses by the
             condition and layout their descriptions named (FR-12.15, the
             dictionary in house_condition_levels and _phrases): how much
             below the estimate they sold against the rest, per m² for a
             condition and in pounds for a layout, beside the dictionary's
             figures, and the bias with those taken off. The weekly
             sold_prices_update runs it after loading the new sales. Load
             db/estimate_price.sql first.
summary      the sales stored, by postcode district.

The weekly scheduled task sold_prices_update (workers/sold_prices_update.py)
runs update, areas and hpi in turn, so each month's files are applied
within a week of coming out; applying one again changes nothing.

--file reads a file downloaded already instead, such as one put in
/opt/movepaser/viewings_inbox on the server (/app/viewings_inbox in the
worker). Only category A sales, ordinary sales at full market value, are
used to value a house; category B sales are stored too, marked.

Contains HM Land Registry data (c) Crown copyright and database right
2021, licensed under the Open Government Licence v3.0.
"""
import argparse
import asyncio
import csv
import os
import re
import sys
from collections import Counter
from datetime import date
from typing import AsyncIterator, Dict, Iterable, List, Optional, Sequence, Tuple

import asyncpg

from db.config import DB_CONFIG
from db.app_settings import SALE_SHIFT_RANGE, SALE_WEIGHT_RANGE
from db.repositories.app_settings import AppSettingsRepository, load_app_settings
from db.repositories.backtest import (
    AGE_SCALE, AREA_CAP, CALIBRATION_MIN_HOUSES, ESTATE_K, ESTATE_KM, LARGE, STREET_MIN, BacktestRepository,
)
from db.repositories.epc import FULL_POSTCODE, EpcRepository, NotNow
from db.repositories.sold_prices import Applied, SoldPriceRepository
from manage_watchlist import UsageError
from utils.epc import Details, certificates_from_file
from utils.hpi import IndexReader, full_file_url, months_to_try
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
    by_sector = await repo.areas_by_sector()
    unknown = sorted(set(missing) - set(retired))
    print(f"Coordinates: {len(located):,} of {len(postcodes):,} postcodes found"
          + (f", {len(retired):,} more as retired postcodes" if retired else "")
          + f", {placed:,} sales placed"
          + (f", {by_sector:,} given their postcode sector's local authority" if by_sector else "")
          + (f"; not known: {', '.join(unknown[:10])}{' ...' if len(unknown) > 10 else ''}" if unknown else ""))
    return 0


def epc_client():
    """The register's API client (utils/epc_api.py); tests replace it."""
    from utils.epc_api import EpcApiClient
    return EpcApiClient.from_env()


PROGRESS = 250          # postcodes or certificates between progress lines
SEARCH_DAYS = 90        # FR-12.10: a listing's postcode searched again after
READ_PER_POSTCODE = 40  # FR-12.10: houses' certificates read at most in one postcode
LISTING_PASSES = 2      # FR-12.10: a house's own postcode, then its street's others
BACKTEST_PROGRESS = 50  # houses valued between progress lines
GIVE_UP = 20            # requests failing in a row before stopping
VALUE_MONTHS = 24       # FR-12.4: the sales that value a house
FORMS_LIMIT = 300       # FR-12.18: certificates check-types reads in a run
AGES_LIMIT = 2000       # FR-12.20: certificates ages reads in a run
NEAR_AGE = 20           # FR-12.20: years apart show calls near in age
CONFLICTS_LISTED = 40   # FR-12.18: mid-terraces check-types lists


class _Failures:
    """Requests failing in a row: a few are skipped, too many stop the run."""

    def __init__(self):
        self.in_a_row = self.total = 0

    def failed(self, e: Exception) -> None:
        self.in_a_row += 1
        self.total += 1
        if self.in_a_row >= GIVE_UP:
            raise UsageError(f"The EPC register failed {self.in_a_row} requests in a row: {e}")

    def ok(self) -> None:
        self.in_a_row = 0


async def _fetch(epc: EpcRepository, client, postcodes: List[str], failures: _Failures) -> Tuple[int, int]:
    """Search and keep the certificates of postcodes. Returns (postcodes
    looked up, certificates kept)."""
    looked = stored = 0
    for postcode in postcodes:
        try:
            certificates = await client.certificates(postcode)
        except PermissionError as e:            # the token refused: nothing else will work
            raise UsageError(f"The EPC register refused the token: {e}")
        except Exception as e:                  # one postcode failed: the next run tries it again
            failures.failed(e)
            continue
        failures.ok()
        stored += await epc.store(certificates, [postcode])
        looked += 1
        if looked % PROGRESS == 0:
            print(f"  {looked:,} of {len(postcodes):,} postcodes searched, {stored:,} certificates")
    return looked, stored


def _area_reader(client, failures: _Failures, what: str = "their floor area"):
    """fetch_area for EpcRepository.match: a certificate's floor area and
    form (Details, with a client that reads them), a failure skipped for
    another run."""
    counter = {"read": 0}
    details = getattr(client, "details", None)

    async def fetch_area(certificate_id: str):
        try:
            if details:
                area = await details(certificate_id) or Details(None, None, None, None)
            else:
                area = await client.floor_area(certificate_id)
        except PermissionError as e:
            raise UsageError(f"The EPC register refused the token: {e}")
        except Exception as e:
            failures.failed(e)
            raise NotNow() from e
        failures.ok()
        counter["read"] += 1
        if counter["read"] % PROGRESS == 0:
            print(f"  {counter['read']:,} certificates read for {what}")
        return area
    return fetch_area


async def _listing_forms(epc: EpcRepository, client, limit: Optional[int], failures: _Failures) -> Tuple[int, int]:
    """Search the postcodes of houses for sale with no floor area and read
    the latest certificate of each house in them for its form (FR-12.10):
    twice, as a house its own postcode does not size, once read, takes the
    other postcodes of its street. Returns (postcodes, certificates read)."""
    fetch = _area_reader(client, failures, "their form")
    looked = read = 0
    for _ in range(LISTING_PASSES):
        postcodes = await epc.listing_postcodes(limit, SEARCH_DAYS)
        if not postcodes:
            break
        for postcode in postcodes:
            if not await epc.searched_within(postcode, SEARCH_DAYS):
                searched, _ = await _fetch(epc, client, [postcode], failures)
                if not searched:
                    continue
            for certificate_id in await epc.to_read_for_form(postcode, READ_PER_POSTCODE):
                try:
                    found = await fetch(certificate_id)
                except NotNow:
                    continue
                await epc.store_details(certificate_id, found if isinstance(found, Details)
                                        else Details(found, None, None, None))
                read += 1
        looked += len(postcodes)
    return looked, read


async def _house_certificates(epc: EpcRepository, client, limit: Optional[int],
                              failures: _Failures) -> Tuple[int, int, int]:
    """Give each house of a listing with a house number or a UPRN and a full
    postcode its own certificate (FR-12.17), its postcode searched when not
    in the last SEARCH_DAYS. Returns (houses, houses with one, certificates
    read)."""
    houses = await epc.houses_to_match(limit)
    for postcode in sorted({h["postcode"] for h in houses}):
        if not await epc.searched_within(postcode, SEARCH_DAYS):
            await _fetch(epc, client, [postcode], failures)
    own, read = await epc.match_houses(houses, _area_reader(client, failures, "the houses' own area"))
    return len(houses), own, read


async def areas(repo: SoldPriceRepository, epc: EpcRepository, named: Optional[List[str]],
                limit: Optional[int], files: Optional[List[str]], since: Optional[date] = None,
                listings: bool = True) -> int:
    """Give the sales that value a house their certificates' floor areas
    (FR-12.2)."""
    since = since or _months_ago(VALUE_MONTHS)
    if files:
        for path in files:
            batch, stored = [], 0
            for certificate in certificates_from_file(path):
                batch.append(certificate)
                if len(batch) >= BATCH:
                    stored += await epc.store(batch)
                    batch = []
            stored += await epc.store(batch)
            print(f"{path.rsplit('/', 1)[-1]}: {stored:,} certificates kept")
        looked_at, matched, _ = await epc.match(since)
        if listings:
            houses = await epc.houses_to_match(limit)
            own, _ = await epc.match_houses(houses)
            print(f"Houses with a house number and a full postcode: {len(houses):,}, {own:,} with their own "
                  f"certificate")
    else:
        districts = await _districts(repo, named)
        postcodes = await epc.postcodes_to_fetch(districts, since, limit)
        failures = _Failures()
        async with epc_client() as client:
            looked, stored = await _fetch(epc, client, postcodes, failures)
            print(f"Certificates: {looked:,} postcodes searched, {stored:,} certificates kept")
            looked_at, matched, read = await epc.match(since, _area_reader(client, failures))
            print(f"  {read:,} certificates read for their floor area")
            if listings:
                postcodes, forms = await _listing_forms(epc, client, limit, failures)
                print(f"Listings without an area: {postcodes:,} postcodes, {forms:,} certificates read for "
                      f"their form")
                houses, own, read = await _house_certificates(epc, client, limit, failures)
                print(f"Houses with a house number and a full postcode: {houses:,}, {own:,} with their own "
                      f"certificate ({read:,} read for it)")
        if failures.total:
            print(f"  {failures.total:,} requests failed (the next run tries them again)")
    share = f" ({100 * matched / looked_at:.0f}%)" if looked_at else ""
    print(f"Floor areas: {matched:,} of {looked_at:,} house sales since {since:%d %b %Y} without one "
          f"given their certificate's{share}")
    return 0


def _months_ago(months: int) -> date:
    today = date.today()
    year, month = divmod(today.year * 12 + today.month - 1 - months, 12)
    return date(year, month + 1, min(today.day, 28))


async def _index_from_url(url: str, reader: IndexReader) -> list:
    points = []
    async for line in download_lines(url):
        for row in csv.reader([line]):
            points.extend(reader.points(row))
    return points


async def hpi(repo: SoldPriceRepository, file: Optional[str] = None, month: Optional[date] = None) -> int:
    """Load the UK House Price Index for the sales' local authorities
    (FR-12.6): the latest full file, a month's, or a file read already."""
    areas = await repo.area_codes()
    if not areas:
        raise UsageError("No sale has a local authority yet: run coordinates first")
    if file:
        reader = IndexReader(areas)
        try:
            with open(file, newline="", encoding="utf-8-sig") as f:
                points = [p for row in csv.reader(f) for p in reader.points(row)]
        except (OSError, ValueError) as e:
            raise UsageError(f"{file}: not read: {e}")
        name = os.path.basename(file)
    else:
        import httpx
        months = [month] if month else months_to_try(date.today())
        for tried in months:
            url, reader = full_file_url(tried), IndexReader(areas)
            try:
                points = await _index_from_url(url, reader)
            except httpx.HTTPStatusError as e:
                if e.response.status_code in (403, 404) and not month:
                    continue                    # not out yet: the month before
                raise UsageError(f"{url}: {e.response.status_code}")
            except ValueError as e:
                raise UsageError(f"{url}: {e}")
            name = url.rsplit("/", 1)[-1]
            break
        else:
            raise UsageError("No House Price Index file found for "
                             + ", ".join(f"{m:%Y-%m}" for m in months))
    stored = await repo.store_index(points)
    found = {p.area_code for p in points}
    print(f"{name}: {reader.rows:,} rows read, {stored:,} figures kept for {len(found)} of {len(areas)} "
          f"local authorities")
    stats = await repo.index_summary()
    if stats["areas"]:
        print(f"House Price Index: {stats['areas']} local authorities, {stats['first']:%b %Y} to "
              f"{stats['last']:%b %Y}")
    missing = sorted(areas - found)
    if missing:
        print(f"  No index for {', '.join(missing)}: "
              f"{stats['unindexed']:,} sales there keep the price they sold for")
    print(ATTRIBUTION)
    return 0


_TYPES = {"D": "detached", "S": "semi-detached", "T": "terraced", "F": "flat", "O": "other"}
_FORM_TYPES = {"detached": "D", "semi-detached": "S", "mid-terrace": "T", "end-terrace": "T", "terraced": "T",
               "flat": "F"}
_LISTING_ID = re.compile(r"(?:properties/)?(\d{6,})")


def house_type_of(text: str) -> Optional[str]:
    """A type as someone writes it: a letter first ("T", "T (End of
    Terrace)") or words, read as land_registry_type reads a listing's type
    ("Link Detached" is D). None for one that names none ("Bungalow",
    "removed by agent")."""
    words = (text or "").strip()
    first = words.split()[0].upper() if words else ""
    if first in _TYPES:
        return first
    low = words.lower()
    if re.match(r"other\b", low):
        return "O"
    if re.search(r"flat|apartment|maisonette|studio|penthouse", low):
        return "F"
    if "semi" in low:
        return "S"
    if re.search(r"terrace|mews|town ?house", low):
        return "T"
    if "detached" in low:
        return "D"
    return None


def house_types_in(lines: Iterable[str]) -> Tuple[List[Tuple[str, str]], List[str]]:
    """The (listing ID, type) pairs a list gives, and the lines without a
    listing or a type. A type that is none of D, S, T and F ("removed by
    agent", "Bungalow", "Park Home") is O, other. A listing named twice
    takes its last type."""
    found: Dict[str, str] = {}
    skipped = []
    for line in lines:
        if not line.strip():
            continue
        listing = _LISTING_ID.search(line)
        written = line.rsplit(",", 1)[-1].strip() if "," in line else ""
        if listing and written:
            found[listing.group(1)] = house_type_of(written) or "O"
        else:
            skipped.append(line.strip())
    return list(found.items()), skipped


def _pounds(value) -> str:
    return "-" if value is None else f"£{value:,.0f}"


# show: where the area valued came from, where the word alone is unclear.
_AREA_FROM = {"own certificate": "its own certificate",
              "plan less garage": "its plan less a typical garage, as the plan gives its garage no size: approximate",
              "plan less outbuilding": "its plan less the building apart from the house",
              "typical": "the usual area of houses like it, none listed",
              "certificates": "the usual area of houses like it by its postcode's certificates, none listed",
              "capped": "capped: the listed area is far above the usual one"}


def form_disagrees(kind: str, form: Optional[str]) -> bool:
    """Whether a sale's Land Registry type is not its certificate's form
    (certificate_form's words)."""
    return bool(form) and _FORM_TYPES.get(form) != kind


def built_text(year: Optional[int]) -> str:
    """A built year as show prints it: 1890 is the certificates' "before
    1900"."""
    return "-" if year is None else "<1900" if year < 1900 else str(year)


def _age_line(estimate: dict, comps: Sequence[dict]) -> str:
    """When the house was built, and how many of its comparables were built
    near then: with few, the estimate is other houses' price."""
    year = max(estimate["built_year"], 1890)
    source = {"own certificate": "its own certificate", "description": "its description",
              "postcode": "its postcode's certificates", "given": "--built"}[estimate["built_from"]]
    when = "before 1900" if year < 1900 else f"about {year}"
    dated = [c for c in comps if c.get("built_year")]
    if not dated:
        return f"Built {when} ({source}); no sale's age is known yet: run ages {estimate['listing_id']}"
    near = [c for c in dated if abs(max(c["built_year"], 1890) - year) <= NEAR_AGE]
    line = (f"Built {when} ({source}): {len(near)} of the {len(dated)} sales whose age is known are of houses "
            f"built within {NEAR_AGE} years of it")
    if near:
        prices = sorted(c["price_per_m2"] for c in near)
        middle = (prices[(len(prices) - 1) // 2] + prices[len(prices) // 2]) / 2
        line += f", at a median £{middle:,.0f}/m²"
    return line


def comparables_lines(listing_id: str, estimate: Optional[dict], comps: Sequence[dict]) -> List[str]:
    """A house's estimate and its sold comparables, as show prints them."""
    if not estimate:
        return [f"{listing_id}: no such listing, or it has no area to value"]
    kind = _TYPES.get(estimate["sale_type"] or "")
    source = {"another listing": "its other listing", "description": "its description",
              "described as a flat": "its description"}.get(estimate.get("sale_type_from"))
    if estimate["basis"] == "sold":
        head = (f"{listing_id}: {_pounds(estimate['estimate'])} ({_pounds(estimate['estimate_low'])} to "
                f"{_pounds(estimate['estimate_high'])}) from {estimate['sold_comps']} {kind} sales within "
                f"{estimate['radius_km']:g} km and {estimate['size_tol']:.0%} of {estimate['area_m2']} m² "
                f"({_AREA_FROM.get(estimate['area_from'], estimate['area_from'])}), "
                f"at £{estimate['median_price_per_m2']:,.0f}/m²"
                + (f", × {estimate['calibration']:g} calibrated" if estimate.get("calibration") not in (None, 1) else "")
                + (f", × {estimate['estate_factor']:g} for the {estimate['local_comps']} sales next to it"
                   if estimate.get("local_comps") else "")
                + (f"; likely to sell for {_pounds(estimate['expected_price'])}, its asking price "
                   f"{_pounds(estimate['asking_price'])}" if estimate.get("expected_price") else "")
                + (f"; {kind} as {source} says" if source else ""))
    else:
        why = ("neither its listings nor its description say whether it is detached, semi-detached or "
               "terraced: pass --type" if estimate["sale_type"] is None
               else "marked other, so not valued from house sales" if estimate["sale_type"] == "O"
               else f"{estimate['sold_comps']} {kind} sales, too few")
        head = (f"{listing_id}: {why}; valued from {estimate['asking_comps']} asking prices at "
                f"{_pounds(estimate['estimate'])}"
                + (f" ({_pounds(estimate['estimate_low'])} to {_pounds(estimate['estimate_high'])})"
                   if estimate["estimate"] is not None else ""))
    if any(estimate.get(k) for k in ("condition", "layout", "construction", "house_use")):
        named = [f"{estimate['condition']} (\"{estimate['condition_phrase']}\"): works about "
                 f"{_pounds(estimate['works'])}"] if estimate.get("condition") else []
        named += [f"{estimate['layout']} (\"{estimate['layout_phrase']}\"): "
                  f"{_pounds(estimate['layout_discount'])} off"] if estimate.get("layout") else []
        named += [f"{estimate['construction']} (\"{estimate['construction_phrase']}\"): "
                  f"{_pounds(estimate['construction_discount'])} off"] if estimate.get("construction") else []
        named += [f"{estimate['house_use']} (\"{estimate['use_phrase']}\"): "
                  f"{_pounds(estimate['use_discount'])} off"] if estimate.get("house_use") else []
        head += f"\n  Its descriptions say {'; '.join(named)}; as it is {_pounds(estimate['value_as_is'])}"
    if estimate.get("outbuilding_m2") is not None:
        head += (f"\n  Left out of its area: {float(estimate['outbuilding_m2']):.1f} m² in a building apart from the "
                 "house, such as a garden office")
    if estimate.get("sale_type_from") == "described as a flat":
        head += "\n  Listed as a house, and its description is a flat's"
    if estimate.get("certificate_m2") is not None and estimate.get("area_from") != "own certificate":
        head += f"\n  Its own certificate gives {float(estimate['certificate_m2']):.1f} m²"
    if estimate.get("street_sales"):
        high, est = estimate["street_high"], estimate["estimate"]
        head += (f"\n  On its street: {estimate['street_sales']} sold in 5 years, median "
                 f"{_pounds(estimate['street_median'])}, highest {_pounds(high)} at today's prices"
                 + (f"; the estimate is {100 * (est / high - 1):.0f}% above the highest"
                    if est is not None and high and est > high else ""))
    if estimate["basis"] == "sold" and estimate.get("built_year"):
        head += "\n  " + _age_line(estimate, comps)
    lines = [head]
    if comps:
        lines.append(f"{'Sold':<10} {'Price':>9} {'Today':>9} {'Index':>6} {'m²':>6} {'£/m²':>6} {'Built':>5} "
                     f"{'km':>5} {'Weight':>6}  Address")
        for c in comps:
            index = "-" if c["hpi_change"] is None else f"{c['hpi_change']:+.1f}%"
            lines.append(f"{c['sold_on']:%Y-%m-%d} {_pounds(c['price']):>9} {_pounds(c['price_today']):>9} "
                         f"{index:>6} {c['m2']:>6} {c['price_per_m2']:>6,.0f} "
                         f"{built_text(c.get('built_year')):>5} {c['distance_km']:>5} "
                         f"{c['weight']:>6.3f}  {c['address']}, {c['postcode']}"
                         + (f" (its {c['same_as']})" if c["same_as"] else "")
                         + (f" ({c['certificate_form']} by its certificate)" if form_disagrees(
                             c["property_type"], c.get("certificate_form")) else ""))
    return lines


async def _valued(db, listing_id: str, radius: Optional[float] = None, tolerance: Optional[float] = None,
                  kind: Optional[str] = None, area_m2: Optional[float] = None, certificate_type: bool = False,
                  age_scale: Optional[float] = None, built: Optional[int] = None):
    """A house's estimate and the sales it is valued from."""
    args = (listing_id, radius, tolerance, 3, True, kind)
    try:
        estimate = await db.fetchrow(
            """SELECT * FROM estimate_price($1, $2, $3, $4, $5, $6, p_area_m2 => $7::numeric,
                                            p_certificate_type => $8::boolean, p_age_scale => $9::numeric,
                                            p_built_year => $10::integer)""",
            *args, area_m2, certificate_type, age_scale, built)
        # An area given, or one the listing does not give (the usual one) or caps, is the one searched by.
        area = estimate["area_m2"] if estimate and estimate["area_from"] in (
            "given", "own certificate", "plan less garage", "plan less outbuilding", "typical", "certificates", "capped") else None
        comps = await db.fetch(
            """SELECT * FROM sold_comps($1, $2, $3, $4, $5, $6, p_area_m2 => $7::numeric,
                                        p_certificate_type => $8::boolean, p_age_scale => $9::numeric,
                                        p_built_year => $10::integer)""",
            *args, area, certificate_type, age_scale, built)
    except asyncpg.UndefinedFunctionError:
        raise UsageError("The valuation functions are not loaded: "
                         "sudo -u postgres psql -d \"$DB\" -f db/estimate_price.sql")
    return estimate, comps


async def show(db, listing_id: str, radius: Optional[float] = None, tolerance: Optional[float] = None,
               kind: Optional[str] = None, area_m2: Optional[float] = None, certificate_type: bool = False,
               age_scale: Optional[float] = None, built: Optional[int] = None) -> int:
    """Print a house's estimate and its sold comparables (FR-12.8), at
    area_m2 if given (its own certificate's, say). db is a pool or a
    connection holding db/estimate_price.sql's functions."""
    estimate, comps = await _valued(db, listing_id, radius, tolerance, kind, area_m2, certificate_type, age_scale,
                                    built)
    for line in comparables_lines(listing_id, dict(estimate) if estimate else None, [dict(c) for c in comps]):
        print(line)
    if await db.fetchval("SELECT is_auction FROM v_listing_latest WHERE listing_id = $1", listing_id):
        print("  For sale by auction: its asking price is a guide, often well under what it sells for")
    print(ATTRIBUTION)
    return 0


async def house_condition_cmd(db, listing_id: str, level: Optional[str], aspect: Optional[str],
                              note: Optional[str] = None) -> int:
    """FR-12.15: show a house's condition, layout, construction and use, or
    set one by hand. db is a pool or a connection holding
    db/estimate_price.sql's functions."""
    from db.repositories.house_condition import (
        ASPECTS, dwelling_of, forget_condition, levels, set_by_hand, set_condition,
    )
    conn = db                   # a pool or a connection: each call on its own
    dwelling = await dwelling_of(conn, listing_id)
    if dwelling is None:
        raise UsageError(f"{listing_id}: no such listing")
    known = await levels(conn)
    if level is not None:
        word = level.strip().lower()
        if word in ("none", "auto"):
            if aspect not in ASPECTS:
                raise UsageError(f"Name the aspect for {word}: --aspect {'|'.join(ASPECTS)}")
            if word == "auto":
                forgot = await forget_condition(conn, dwelling, aspect)
                print(f"{listing_id}: house {dwelling}'s {aspect} is left to its descriptions and plans"
                      + ("" if forgot else " (it was not set by hand)"))
            else:
                await set_condition(conn, dwelling, aspect, None, note)
                print(f"{listing_id}: house {dwelling} has no {aspect} to take off, set by hand")
        else:
            if word not in known:
                raise UsageError(f"Not a level: {level}. One of {', '.join(sorted(known))}, none or auto")
            if aspect and aspect != known[word]:
                raise UsageError(f"{word} is a {known[word]}, not a {aspect}")
            await set_condition(conn, dwelling, known[word], word, note)
            print(f"{listing_id}: house {dwelling}'s {known[word]} set by hand to {word}")
    rows = await conn.fetch("SELECT * FROM house_condition($1)", listing_id)
    hand = {r["aspect"]: r for r in await set_by_hand(conn, dwelling)}
    for aspect_name in ASPECTS:
        row = next((r for r in rows if r["aspect"] == aspect_name), None)
        if row is not None:
            print(f"  {aspect_name}: {row['level']} ({row['phrase']})")
        elif aspect_name in hand:
            print(f"  {aspect_name}: none, set by hand" + (f" ({hand[aspect_name]['note']})"
                                                           if hand[aspect_name]["note"] else ""))
        else:
            print(f"  {aspect_name}: none found")
    return 0


async def house_type(repo: SoldPriceRepository, listing_id: Optional[str], kind: Optional[str],
                     file: Optional[str] = None) -> int:
    """Set the type of a listing's house by hand, or of each in a list."""
    if file:
        try:
            with open(file, encoding="utf-8-sig") as f:
                pairs, skipped = house_types_in(f)
        except OSError as e:
            raise UsageError(f"{file}: not read: {e}")
    else:
        if kind is None:
            raise UsageError("Name the type: D, S, T, F, O (other), or none to clear it")
        cleared = kind.strip().lower() == "none"
        found = None if cleared else house_type_of(kind)
        if not cleared and found is None:
            raise UsageError(f"Not a type: {kind}. Use D, S, T, F or O (other), or none")
        pairs, skipped = [(listing_id, found)], []
    houses, missing = set(), []
    for listing, found in pairs:
        result = await repo.set_house_type(listing, found)
        if result is None:
            missing.append(listing)
            continue
        houses.add(result["dwelling_id"])
        if not file:
            print(f"{listing}: house {result['dwelling_id']} is now "
                  f"{_TYPES.get(found, 'without a type set')}"
                  + (f" (was {_TYPES[result['was']]})" if result["was"] else ""))
    if file:
        others = sum(1 for listing, found in pairs if found == "O" and listing not in missing)
        print(f"{file}: {len(pairs) - len(missing)} listings typed, {len(houses)} houses"
              + (f", {others} of them other" if others else "")
              + (f"; not stored: {', '.join(missing)}" if missing else ""))
        for line in skipped:
            print(f"  skipped, no listing or no type: {line}")
    elif missing:
        raise UsageError(f"No listing {listing_id} is stored")
    return 0


def _certificate_line(found: Dict) -> str:
    return (f"certificate {found['certificate_id']}, {float(found['floor_m2']):.1f} m², lodged "
            f"{found['lodged_on']:%d %b %Y}" if found.get("floor_m2") is not None and found.get("lodged_on")
            else f"certificate {found['certificate_id']}")


async def house_certificate_cmd(epc: EpcRepository, listing_id: str, value: Optional[str]) -> int:
    """A listing's house's own certificate (FR-12.17); set by hand with a
    number, none, or auto to leave it to the next areas run."""
    house = await epc.house_certificate(listing_id)
    if house is None:
        raise UsageError(f"No listing {listing_id} is stored")
    if value is None:
        how = "set by hand" if house["epc_by_hand"] else "matched by its address"
        print(f"{listing_id}: house {house['dwelling_id']}: "
              + (f"{_certificate_line(house)} ({how}), {house['address']}" if house["certificate_id"]
                 else "no certificate of its own, set by hand" if house["epc_by_hand"]
                 else "no certificate of its own found; areas matches one by its house number and postcode"))
        return 0
    word = value.strip().lower()
    if word in ("none", "auto"):
        await epc.set_house_certificate(house["dwelling_id"], None, word == "none")
        print(f"{listing_id}: house {house['dwelling_id']} "
              + ("has no certificate of its own" if word == "none"
                 else "is matched to its certificate by its address at the next areas run"))
        return 0
    number = value.strip()
    found = await epc.certificate(number)
    if found is None or (found["floor_m2"] is None and not found["read"]):
        postcode = house["postcode"] if found is None else found["postcode"]
        if not postcode or not re.match(FULL_POSTCODE, postcode):
            raise UsageError(f"Certificate {number} is not stored, and house {house['dwelling_id']} has no full "
                             f"postcode to search the register by")
        failures = _Failures()
        async with epc_client() as client:
            if found is None:
                await _fetch(epc, client, [postcode], failures)
                found = await epc.certificate(number)
                if found is None:
                    raise UsageError(f"Certificate {number} is not among the certificates of {postcode}")
            if found["floor_m2"] is None and not found["read"]:
                try:
                    async with epc.pool.acquire() as conn:
                        await epc.read_area(conn, number, _area_reader(client, failures))
                except NotNow:
                    raise UsageError(f"Certificate {number} could not be read: try again")
                found = await epc.certificate(number)
    if found["floor_m2"] is None:
        raise UsageError(f"Certificate {number} gives no floor area")
    await epc.set_house_certificate(house["dwelling_id"], number, True)
    print(f"{listing_id}: house {house['dwelling_id']} is valued at its {_certificate_line(found)}, "
          f"{found['address']}"
          + (f" (was {house['certificate_id']})" if house["certificate_id"] not in (None, number) else ""))
    return 0


async def check_types(epc: EpcRepository, listing_id: Optional[str] = None, limit: int = FORMS_LIMIT) -> int:
    """FR-12.18: list the sales whose Land Registry type is not their
    certificate's form, of those that value a house, or a listing's
    comparables; the forms not known yet are read first."""
    linked = await epc.link_sales()
    if linked:
        print(f"{linked:,} sales linked to the certificate their floor area came from")
    since, sales, what = _months_ago(VALUE_MONTHS), None, "house sales"
    if listing_id:
        estimate, comps = await _valued(epc.pool, listing_id)
        if not estimate:
            raise UsageError(f"{listing_id}: no such listing, or it has no area to value")
        sales, what = [c["transaction_id"] for c in comps], f"sales {listing_id} is valued from"
        since = min([since, *(c["sold_on"] for c in comps)])
    waiting = await epc.forms_to_read(since, sales)
    if waiting:
        failures, read = _Failures(), 0
        async with epc_client() as client:
            fetch = _area_reader(client, failures, "their form")
            for certificate_id in waiting[:limit]:
                try:
                    found = await fetch(certificate_id)
                except NotNow:
                    continue
                await epc.store_details(certificate_id, found if isinstance(found, Details)
                                        else Details(found, None, None, None))
                read += 1
        left = len(waiting) - read
        print(f"{read:,} certificates read for their form" + (f", {left:,} still to read: run again" if left else "")
              + (f" ({failures.total:,} requests failed)" if failures.total else ""))
    checked, conflicts = await epc.type_conflicts(since, sales)
    share = f" ({100 * len(conflicts) / checked:.0f}%)" if checked else ""
    print(f"{checked:,} {what} checked against their certificates: {len(conflicts):,} disagree{share}")
    for (kind, form), n in Counter((c["property_type"], c["form"]) for c in conflicts).most_common():
        print(f"  {n:>5,} registered {_TYPES[kind]}, {form} by the certificate")
    mid = [c for c in conflicts if c["form"] == "mid-terrace"]
    if mid:
        print("Mid-terraces registered detached or semi-detached, which --certificate-type counts as terraced:")
    for c in mid[:CONFLICTS_LISTED]:
        address = " ".join(p for p in (c["saon"], c["paon"], c["street"]) if p)
        print(f"  {c['sold_on']:%Y-%m-%d} {_pounds(c['price']):>9}  {address}, {c['postcode']}")
    if len(mid) > CONFLICTS_LISTED:
        print(f"  and {len(mid) - CONFLICTS_LISTED:,} more")
    print(ATTRIBUTION)
    return 0


async def ages(epc: EpcRepository, listing_id: Optional[str] = None, limit: int = AGES_LIMIT) -> int:
    """FR-12.20: ask the certificates read before Alembic 066 when their
    houses were built: the houses' own, the sales' that value a house, and
    a few in the postcode of each house for sale nothing else tells of; or
    only a listing's house's and its comparables'."""
    linked = await epc.link_sales()
    if linked:
        print(f"{linked:,} sales linked to the certificate their floor area came from")
    since, sales = _months_ago(VALUE_MONTHS), None
    if listing_id:
        estimate, comps = await _valued(epc.pool, listing_id)
        if not estimate:
            raise UsageError(f"{listing_id}: no such listing, or it has no area to value")
        sales = [c["transaction_id"] for c in comps]
        since = min([since, *(c["sold_on"] for c in comps)])
    failures, read, told = _Failures(), 0, 0

    async def ask(client, certificates: Sequence[str]) -> None:
        nonlocal read, told
        fetch = _area_reader(client, failures, "when their house was built")
        for certificate_id in certificates[:max(limit - read, 0)]:
            try:
                found = await fetch(certificate_id)
            except NotNow:
                continue
            found = found if isinstance(found, Details) else Details(found, None, None, None)
            await epc.store_details(certificate_id, found)
            read += 1
            told += found.built_year is not None

    waiting = await epc.ages_to_read(since, sales, listing_id)
    postcodes: List[str] = []
    try:
        if waiting or limit:
            async with epc_client() as client:
                await ask(client, waiting)
                if read < limit:            # the sales done: the houses whose age nothing tells
                    postcodes = await epc.postcodes_without_age(listing_id)
                    for n, postcode in enumerate(postcodes):
                        if read >= limit:
                            postcodes = postcodes[n:]
                            break
                        if not await epc.searched_within(postcode, SEARCH_DAYS):
                            await _fetch(epc, client, [postcode], failures)
                        await ask(client, await epc.to_read_for_age(postcode))
                    else:
                        postcodes = []
    except asyncpg.UndefinedFunctionError:
        raise UsageError("The valuation functions are not loaded: "
                         "sudo -u postgres psql -d \"$DB\" -f db/estimate_price.sql")
    left = len(await epc.ages_to_read(since, sales, listing_id))
    print(f"{read:,} certificates asked when their house was built, {told:,} say"
          + (f" ({failures.total:,} requests failed)" if failures.total else ""))
    if left:
        print(f"  {left:,} of sales and houses still to ask: run again")
    elif postcodes:
        print(f"  {len(postcodes):,} postcodes of houses for sale still to ask: run again")
    if not listing_id:
        count, known = await epc.ages_known(since)
        print(f"{known:,} of the {count:,} sales that value a house have a known age"
              + (f" ({100 * known / count:.0f}%)" if count else ""))
    return 0


def _pct(value) -> str:
    return "-" if value is None else f"{100 * float(value):+.1f}%"


def _variant(area_factor: float, own_epc: bool, typical_area: bool, area_cap: Optional[float],
             trend: bool = False, estate: bool = False, estate_km: float = ESTATE_KM,
             estate_k: float = ESTATE_K, certificate_area: bool = True,
             street_cap: Optional[float] = None, own_certificate: bool = True,
             certificate_type: bool = False, typical_garage: bool = True,
             age_scale: Optional[float] = None, own_age: bool = False) -> str:
    cap = [] if area_cap == AREA_CAP else ["no cap"] if not area_cap else [f"cap {area_cap:g}"]
    near = (["estate" + (f" {estate_km:g} km" if estate_km != ESTATE_KM else "")
             + (f" k {estate_k:g}" if estate_k != ESTATE_K else "")] if estate else [])
    parts = ([f"area {area_factor:g}"] if area_factor != 1 else []) + (["own epc"] if own_epc else []) \
        + ([] if own_certificate else ["no own certificate"]) + (["certificate type"] if certificate_type else []) \
        + ([] if typical_garage else ["no typical garage"]) \
        + ([] if typical_area else ["no typical area"]) + ([] if certificate_area else ["no certificate area"]) \
        + cap + (["trend"] if trend else []) + near + ([f"street cap {street_cap:g}"] if street_cap else []) \
        + ([f"age {age_scale:g}" + (" own" if own_age else "")] if age_scale else [])
    return ", ".join(parts) or "current"


def sale_fit_holds(fit: Dict) -> Optional[str]:
    """Why the expected sale price's fit must not be stored, or None: too
    few houses, a weight or shift outside its rule, or, fitted on the
    earlier half, it was no closer to the later half's prices than their
    asking prices alone."""
    if fit["houses"] < CALIBRATION_MIN_HOUSES:
        return f"{fit['houses']} houses valued from sales, under {CALIBRATION_MIN_HOUSES}"
    if not (SALE_WEIGHT_RANGE[0] <= fit["weight"] <= SALE_WEIGHT_RANGE[1]
            and SALE_SHIFT_RANGE[0] < fit["shift"] <= SALE_SHIFT_RANGE[1]):
        return f"weight {fit['weight']:.3f} or shift {fit['shift']:.3f} outside the setting's rule"
    if fit["later_error"] is not None and fit["later_error"] > fit["later_asking_error"]:
        return "fitted on the houses agreed first, it was no closer to the later ones' prices than their asking prices"
    return None


def calibration_holds(cal: Dict) -> Optional[str]:
    """Why a calibration must not be stored, or None: too few houses, or
    the factor fitted on the earlier half made the later half's error
    worse."""
    if cal["houses"] < CALIBRATION_MIN_HOUSES:
        return f"{cal['houses']} houses valued from sales, under {CALIBRATION_MIN_HOUSES}"
    if cal["later_error_calibrated"] is not None and cal["later_error_calibrated"] > cal["later_error"]:
        return "fitted on the houses agreed first, it made the later ones' error worse"
    return None


async def backtest(db, area_factor: float = 1.0, worst: int = 5, limit: Optional[int] = None,
                   own_epc: bool = False, typical_area: bool = True, area_cap: Optional[float] = AREA_CAP,
                   trend: bool = False, calibrate: bool = False, estate: bool = False,
                   estate_km: float = ESTATE_KM, estate_k: float = ESTATE_K,
                   certificate_area: bool = True, street_cap: Optional[float] = None,
                   own_certificate: bool = True, certificate_type: bool = False,
                   typical_garage: bool = True, age_scale: Optional[float] = None, own_age: bool = False) -> int:
    """Value each sold house as at the day its sale was agreed and compare
    the estimate with the price it sold for."""
    repo = BacktestRepository(db)
    variant = _variant(area_factor, own_epc, typical_area, area_cap, trend, estate, estate_km, estate_k,
                       certificate_area, street_cap, own_certificate, certificate_type, typical_garage,
                       age_scale, own_age)
    if own_age and not age_scale:
        raise UsageError("--own-age is for --age")
    if calibrate and variant != "current":
        raise UsageError("--calibrate stores the model as it is: run it without the variant's options")
    try:
        pairs = await repo.pairs()
    except asyncpg.UndefinedFunctionError:
        raise UsageError("The valuation functions are not loaded: "
                         "sudo -u postgres psql -d \"$DB\" -f db/estimate_price.sql")
    if limit:
        pairs = pairs[:limit]
    # The backtest stores estimates uncalibrated: the cap is put on the
    # estimate the stored calibration would give, as estimate_price puts it.
    cap = street_cap / (await load_app_settings(db)).valuation_calibration if street_cap else None
    rows = []
    for n, pair in enumerate(pairs, start=1):
        value = await repo.value(pair["listing_id"], pair["agreed_on"], area_factor,
                                 pair["epc_m2"] if own_epc else None, typical_area, area_cap, trend,
                                 estate, estate_km, estate_k, certificate_area, cap, own_certificate,
                                 certificate_type, typical_garage, age_scale,
                                 pair["epc_built_year"] if own_age else None)
        rows.append({**pair, **(value or {})})
        if n % BACKTEST_PROGRESS == 0:
            print(f"  {n:,} of {len(pairs):,} valued")
    await repo.store(variant, area_factor, rows)
    r = await repo.report(variant)
    print(f"Backtest {variant}: {r['houses']:,} houses linked to their own sale, {r['valued']:,} valued from "
          f"sold prices (the rest from asking prices or not at all, not counted)")
    if r["valued"]:
        print(f"  Estimate against the price it sold for: median error {100 * r['error']:.1f}%, "
              f"bias {_pct(r['bias'])}, {100 * r['within_10']:.0f}% within 10%, "
              f"{100 * r['within_20']:.0f}% within 20%")
        print(f"  Asking price against the price it sold for: median error {100 * r['asking_error']:.1f}%, "
              f"bias {_pct(r['asking_bias'])}")
    if r["area_pairs"]:
        print(f"  Certificate area over floorplan area: median {r['area_ratio']:.3f} of {r['area_pairs']:,} houses"
              + (f"; try --area-factor {r['area_ratio']:.2f}" if variant == "current" else ""))
    by_area = await repo.by_area(variant)
    if by_area:
        print("  By where the area came from: " + ", ".join(
            f"{a['area_from']} {a['houses']:,} (error {100 * a['error']:.1f}%, bias {_pct(a['bias'])}"
            + (f"; area off its certificate's by {100 * a['size_error']:.1f}% of {a['sized']:,}"
               if a["size_error"] is not None else "") + ")"
            for a in by_area))
    quarters = await repo.by_quarter(variant)
    if len(quarters) > 1:
        print("  By the quarter its sale was agreed: " + ", ".join(
            f"{q['quarter']} {q['houses']:,} (error {100 * q['error']:.1f}%, bias {_pct(q['bias'])})"
            for q in quarters))
    both = await repo.compare(variant) if variant != "current" else None
    if both:
        print(f"  On the {both['houses']:,} houses the model as it is valued too: median error "
              f"{100 * both['error']:.1f}% (as it is {100 * both['base_error']:.1f}%), bias {_pct(both['bias'])} "
              f"(as it is {_pct(both['base_bias'])})")
    cal = await repo.calibration(variant) if r["valued"] else None
    if cal:
        print(f"  Calibration: × {cal['factor']:.3f}, the median of what they sold for over their estimates: "
              f"median error {100 * cal['error']:.1f}%, {100 * cal['within_10']:.0f}% within 10%, "
              f"{100 * cal['within_20']:.0f}% within 20%")
        if cal["early_factor"] is not None and cal["later"]:
            print(f"    Fitted on the {cal['houses'] - cal['later']:,} agreed first (× {cal['early_factor']:.3f}), "
                  f"on the {cal['later']:,} agreed later: bias {_pct(cal['later_bias'])} → "
                  f"{_pct(cal['later_bias_calibrated'])}, median error {100 * cal['later_error']:.1f}% → "
                  f"{100 * cal['later_error_calibrated']:.1f}%")
        if calibrate:
            refused = calibration_holds(cal)
            if refused:
                print(f"  Not stored: {refused}; the stored calibration stays")
            else:
                stored = await AppSettingsRepository(db).set("valuation.calibration",
                                                              round(float(cal["factor"]), 3))
                print(f"  Stored valuation.calibration = {stored['value']}: estimate_price multiplies every "
                      f"estimate from sales by it from now")
    elif calibrate:
        raise UsageError("No house was valued from sales: nothing to calibrate")
    if cal:
        bands = await repo.gap(variant, float(cal["factor"]))
        print(f"  By how far the estimate (× {cal['factor']:.3f}) was above the asking price: " + ", ".join(
            f"{b['label']} {b['houses']:,} (sold {_pct(b['sold_vs_asking'])} on asking, model {_pct(b['bias'])})"
            for b in bands))
    if cal:
        for c in await repo.conditions(variant, float(cal["factor"])):
            if c["aspect"] == "condition":
                measured = (f"{_pounds(c['cost_per_m2'])}/m² under the rest (the dictionary's "
                            f"{_pounds(c['dictionary_per_m2'])}/m²)")
            elif c["aspect"] in ("construction", "use"):
                measured = (f"{_pct(c['share'] and -c['share'])} on the rest (the dictionary's "
                            f"{_pct(-c['dictionary_share'])})")
            else:
                measured = f"{_pounds(c['cost'])} under the rest (the dictionary's {_pounds(c['dictionary_amount'])})"
            print(f"  {c['aspect'].capitalize()} {c['level']}: {c['houses']:,} houses sold {measured}; "
                  f"bias {_pct(c['bias'])}, with the dictionary's off {_pct(c['bias_after'])}")
    fit = await repo.sale_fit(variant) if r["valued"] else None
    if fit:
        print(f"  Expected sale price, asking × {fit['shift']:.3f} × (estimate / asking)^{fit['weight']:.3f}: "
              f"median error {100 * fit['error']:.1f}% (asking alone {100 * fit['asking_error']:.1f}%), "
              f"{100 * fit['within_5']:.0f}% within 5%")
        if fit["early_weight"] is not None and fit["later"]:
            print(f"    Fitted on the {fit['houses'] - fit['later']:,} agreed first (weight "
                  f"{fit['early_weight']:.3f}), on the {fit['later']:,} agreed later: median error "
                  f"{100 * fit['later_error']:.1f}% (asking alone {100 * fit['later_asking_error']:.1f}%)")
        if calibrate:
            refused = sale_fit_holds(fit)
            if refused:
                print(f"  Sale fit not stored: {refused}; the stored one stays")
            else:
                settings = AppSettingsRepository(db)
                weight = await settings.set("valuation.sale_weight", round(float(fit["weight"]), 3))
                shift = await settings.set("valuation.sale_shift", round(float(fit["shift"]), 3))
                print(f"  Stored valuation.sale_weight = {weight['value']}, valuation.sale_shift = "
                      f"{shift['value']}: estimate_price's expected_price uses them from now")
    if cal:
        labels = {"above": "Valued above the highest sale on its street",
                  "within": "Valued within its street's sales",
                  "few": f"Fewer than {STREET_MIN} sales on its street"}
        for g in await repo.by_street(variant, float(cal["factor"])):
            print(f"  {labels[g['street']]}: {g['houses']:,} houses, error {100 * g['error']:.1f}%, "
                  f"bias {_pct(g['bias'])}"
                  + (f"; the estimate {_pct(g['over_high'])} on the street's highest, sold "
                     f"{_pct(g['sold_over_high'])} on it" if g["street"] == "above" else ""))
    if cal:
        built = await repo.by_age(variant, float(cal["factor"]))
        if built:
            print("  By when it was built: " + ", ".join(
                f"{b['label']} {b['houses']:,} (error {100 * b['error']:.1f}%, bias {_pct(b['bias'])})"
                for b in built))
        known = await repo.age_known(variant)
        if known["known"]:
            print(f"  Age known to the model of {known['known']:,} of {known['houses']:,} houses"
                  + (f", {known['years_off']:.0f} years off their own certificates' in the middle one of "
                     f"{known['checked']:,}" if known["checked"] and not own_age else ""))
    for g in await repo.large(variant):
        print(f"  Listed area {'over' if g['large'] else 'up to'} {LARGE:g}× the usual for houses like it: "
              f"{g['houses']:,} houses, error {100 * g['error']:.1f}%, bias {_pct(g['bias'])}")
    furthest = await repo.worst(variant, worst) if worst else []
    if furthest:
        print("  Furthest out:")
        for w in furthest:
            print(f"    {w['listing_id']}: estimate {_pounds(w['estimate'])}, sold {_pounds(w['sold_price'])} "
                  f"({w['error_pct']:+}%) on {w['sold_on']:%Y-%m-%d}, asking {_pounds(w['asking_price'])}, "
                  f"{w['area_m2']} m² valued ({w['area_from']}), EPC {w['epc_m2'] or '-'} m²"
                  + (f", usual {w['typical_m2']} m²" if w["typical_m2"] else "") + f"; {w['display_address'] or ''}")
    print(ATTRIBUTION)
    return 0


async def summary(repo: SoldPriceRepository) -> int:
    rows = await repo.summary()
    if not rows:
        print("No sales stored: run load")
        return 0
    print(f"{'District':<9} {'Sales':>7} {'Cat. A':>7} {'From':<10} {'To':<10} {'Located':>7} {'Retired':>7} "
          f"{'Area':>7} {'Sized':>7}")
    for r in rows:
        print(f"{r['district']:<9} {r['sales']:>7,} {r['category_a']:>7,} {r['first']:%Y-%m-%d} "
              f"{r['last']:%Y-%m-%d} {r['located']:>7,} {r['retired']:>7,} {r['with_area']:>7,} {r['sized']:>7,}")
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
    ar = sub.add_parser("areas", help="give the sales their certificates' floor areas")
    ar.add_argument("--district", action="append", metavar="RG30", help="a postcode district to look up; repeat")
    ar.add_argument("--limit", type=int, help="look up at most this many postcodes")
    ar.add_argument("--file", action="append", help="a bulk download of certificates (zip or CSV); repeat")
    ar.add_argument("--since", type=date.fromisoformat, metavar="YYYY-MM-DD",
                    help=f"sales from this date; {VALUE_MONTHS} months back by default")
    ar.add_argument("--no-listings", dest="listings", action="store_false",
                    help="leave out the postcodes of listings without a floor area")
    hp = sub.add_parser("hpi", help="load the UK House Price Index for the sales' local authorities")
    hp.add_argument("--month", type=lambda v: date.fromisoformat(f"{v}-01"), metavar="YYYY-MM",
                    help="this month's full file; the latest by default")
    hp.add_argument("--file", help="a full file downloaded already, read instead")
    sh = sub.add_parser("show", help="a house's estimate and its sold comparables")
    sh.add_argument("listing_id")
    sh.add_argument("--radius", type=float, metavar="KM", help="search this radius once; widened by default")
    sh.add_argument("--tolerance", type=float, metavar="0.25", help="the share the area may differ by")
    sh.add_argument("--type", choices=sorted(_TYPES), type=str.upper,
                    help="the sales' type, if the listing names none; O: not from house sales")
    sh.add_argument("--area", type=float, metavar="M2",
                    help="value at this area, as a certificate measures it (its own certificate's, say)")
    ct = sub.add_parser("check-types", help="the sales whose type is not their certificate's form")
    ct.add_argument("listing_id", nargs="?", help="only the sales this listing is valued from")
    ct.add_argument("--limit", type=int, default=FORMS_LIMIT,
                    help=f"read at most this many certificates (default {FORMS_LIMIT})")
    ag = sub.add_parser("ages", help="ask the certificates when their houses were built")
    ag.add_argument("listing_id", nargs="?", help="only this listing's house and the sales it is valued from")
    ag.add_argument("--limit", type=int, default=AGES_LIMIT,
                    help=f"read at most this many certificates (default {AGES_LIMIT:,})")
    ty = sub.add_parser("type", help="set the Land Registry type of a listing's house by hand")
    ty.add_argument("listing_id", nargs="?")
    ty.add_argument("kind", nargs="?", metavar="D|S|T|F|O|none")
    ty.add_argument("--file", help="lines of a listing ID or URL, a comma and the type")
    hc = sub.add_parser("condition", help="a house's condition, layout, construction and use; set one by hand")
    hc.add_argument("listing_id")
    hc.add_argument("level", nargs="?", metavar="LEVEL|none|auto")
    hc.add_argument("--aspect", choices=("condition", "layout", "construction", "use"),
                    help="the aspect none or auto is for")
    hc.add_argument("--note", help="why, kept with what is set")
    ce = sub.add_parser("certificate", help="a house's own certificate, which it is valued at; set it by hand")
    ce.add_argument("listing_id")
    ce.add_argument("value", nargs="?", metavar="NUMBER|none|auto")
    bt = sub.add_parser("backtest", help="the valuation's error against what houses really sold for")
    bt.add_argument("--area-factor", type=float, default=1.0, metavar="0.95",
                    help="value with the house's area × this, as a certificate measures it")
    bt.add_argument("--own-epc", action="store_true",
                    help="value at the house's own certificate's area (what a true area is worth)")
    bt.add_argument("--no-own-certificate", dest="own_certificate", action="store_false",
                    help="value at the plan's or agent's area though the house's own certificate is known")
    bt.add_argument("--no-typical-garage", dest="typical_garage", action="store_false",
                    help="leave a garage the plan gives no size for in the area valued")
    bt.add_argument("--no-typical-area", dest="typical_area", action="store_false",
                    help="leave a house with no area unvalued, not valued at the usual one for houses like it")
    bt.add_argument("--no-certificate-area", dest="certificate_area", action="store_false",
                    help="the usual area from listings near it only, not from its postcode's certificates")
    bt.add_argument("--area-cap", type=float, default=AREA_CAP, metavar="1.3",
                    help=f"value a listed area over this × the usual one for houses like it at the cap "
                         f"(default {AREA_CAP:g})")
    bt.add_argument("--no-area-cap", dest="area_cap", action="store_const", const=None,
                    help="value a listed area far above the usual one as listed")
    bt.add_argument("--trend", action="store_true",
                    help="carry the House Price Index on to the day valued at its last 6 months' pace")
    bt.add_argument("--estate", action="store_true",
                    help="move each estimate toward the sales next to the house")
    bt.add_argument("--estate-km", type=float, default=ESTATE_KM, metavar="0.3",
                    help=f"next to it: within this many km, or on its street or in its postcode "
                         f"(default {ESTATE_KM:g})")
    bt.add_argument("--estate-k", type=float, default=ESTATE_K, metavar="3",
                    help=f"this many sales next to it move the estimate half way (default {ESTATE_K:g})")
    bt.add_argument("--street-cap", type=float, metavar="1.1",
                    help=f"value a house at most this × the highest sale on its street, with at least "
                         f"{STREET_MIN} sold there")
    bt.add_argument("--calibrate", action="store_true",
                    help="store the calibration as valuation.calibration, for estimate_price to apply")
    bt.add_argument("--worst", type=int, default=5, help="list this many furthest out (default 5)")
    bt.add_argument("--limit", type=int, help="value only the first N houses")
    bt.add_argument("--own-age", action="store_true",
                    help="with --age, from the year each house's own sale's certificate says it was built")
    sh.add_argument("--built", type=int, metavar="YEAR", help="when the house was built, if nothing stored says")
    for p in (sh, bt):
        p.add_argument("--age", type=float, nargs="?", const=AGE_SCALE, metavar="YEARS",
                       help=f"weigh the sales by age, one this many years older or newer counting for a third "
                            f"({AGE_SCALE} with no number)")
        p.add_argument("--certificate-type", action="store_true",
                       help="count a sale its certificate calls mid-terrace as terraced")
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
        if args.command == "areas":
            return await areas(repo, EpcRepository(pool), args.district, args.limit, args.file, args.since,
                               args.listings)
        if args.command == "hpi":
            return await hpi(repo, args.file, args.month)
        if args.command == "show":
            return await show(pool, args.listing_id, args.radius, args.tolerance, args.type, args.area,
                              args.certificate_type, args.age, args.built)
        if args.command == "backtest":
            return await backtest(pool, args.area_factor, args.worst, args.limit, args.own_epc, args.typical_area,
                                  args.area_cap, args.trend, args.calibrate, args.estate, args.estate_km,
                                  args.estate_k, args.certificate_area, args.street_cap, args.own_certificate,
                                  args.certificate_type, args.typical_garage, args.age, args.own_age)
        if args.command == "condition":
            return await house_condition_cmd(pool, args.listing_id, args.level, args.aspect, args.note)
        if args.command == "certificate":
            return await house_certificate_cmd(EpcRepository(pool), args.listing_id, args.value)
        if args.command == "check-types":
            return await check_types(EpcRepository(pool), args.listing_id, args.limit)
        if args.command == "ages":
            return await ages(EpcRepository(pool), args.listing_id, args.limit)
        if args.command == "type":
            if not args.file and not args.listing_id:
                raise UsageError("Name a listing and its type, or --file")
            return await house_type(repo, args.listing_id, args.kind, args.file)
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
