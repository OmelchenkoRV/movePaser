"""
Sold prices against the test database (FR-12.1, FR-12.3, AC-55): a load
keeps the sales of its postcode districts by transaction ID, a month's
file adds, changes and deletes them, the same file twice changes nothing,
and each sale takes its postcode's coordinates and local authority; the
House Price Index is loaded for those (FR-12.6).

The sales are in ZZ9 and ZY8, districts no real postcode has, and the
local authority E99999999, which no real one has.
"""
from datetime import date

import asyncpg
import httpx
import pytest

import manage_sold_prices as cli
from db.config import DB_CONFIG
from db.repositories.sold_prices import SoldPriceRepository
from utils.hpi import months_to_try
from workers.geocoding.api_client import PostcodePlace

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.asyncio]

IDS = [f"0d1c2b3a-4e5f-4a6b-8c7d-0000000000{n:02d}" for n in range(1, 8)]
AREA = "E99999999"


@pytest.fixture
async def pool():
    pool = await asyncpg.create_pool(**DB_CONFIG, min_size=1, max_size=2)
    try:
        yield pool
    finally:
        await pool.execute("DELETE FROM sold_prices WHERE transaction_id = ANY($1::uuid[])", IDS)
        await pool.execute("DELETE FROM house_price_index WHERE area_code IN ($1, 'E99999998')", AREA)
        await pool.execute("DELETE FROM places WHERE place_type = 'postcode' AND name LIKE 'ZZ9 %'")
        await pool.execute("DELETE FROM places WHERE place_type = 'county' AND name = 'Itest County'")
        await pool.close()


@pytest.fixture
def located(monkeypatch):
    """postcodes.io, answering for ZZ9 postcodes, knowing ZY8 1AA and those
    ending ZR only as retired postcodes, and not knowing the rest."""
    asked = []

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def lookup_postcodes(self, postcodes):
            asked.extend(postcodes)
            return {p: (PostcodePlace(51.45, -1.02, AREA) if p.startswith("ZZ9") and not p.endswith("ZR") else None)
                    for p in postcodes}

        async def lookup_retired_postcode(self, postcode):
            return (51.46, -1.03) if postcode == "ZY8 1AA" or postcode.endswith("ZR") else None

    monkeypatch.setattr(cli, "postcodes_client", Client)
    return asked


def _line(n, price, postcode="ZZ9 9AA", status=None, sold_on="2025-06-30", kind="S", category="A"):
    fields = [f"{{{IDS[n].upper()}}}", str(price), f"{sold_on} 00:00", postcode, kind, "N", "F", str(n + 1), "",
              "ITEST ROAD", "", "READING", "READING", "READING", category] + ([status] if status else [])
    return ",".join(f'"{f}"' for f in fields) + "\n"


async def _stored(pool):
    rows = await pool.fetch("""SELECT transaction_id::text AS id, price, postcode, latitude
                               FROM sold_prices WHERE transaction_id = ANY($1::uuid[]) ORDER BY 1""", IDS)
    return {r["id"]: (r["price"], r["postcode"], r["latitude"]) for r in rows}


async def test_ac55_a_month_s_file_adds_changes_and_deletes_and_twice_changes_nothing(pool, located, tmp_path, capsys):
    repo = SoldPriceRepository(pool)
    yearly = tmp_path / "pp-2025.csv"
    yearly.write_text(_line(0, 340000) + _line(1, 355000) + _line(2, 362500, category="B")
                      + _line(3, 410000, postcode="ZY8 1AA"))
    assert await cli.load(repo, [], str(yearly), ["zz9"]) == 0
    out = capsys.readouterr().out
    assert "pp-2025.csv: 4 rows read, 3 kept in ZZ9: 3 added, 0 changed, 0 unchanged, 0 deleted" in out
    assert "Coordinates: 1 of 1 postcodes found, 3 sales placed" in out
    assert "Contains HM Land Registry data" in out
    assert await _stored(pool) == {IDS[0]: (340000, "ZZ9 9AA", 51.45), IDS[1]: (355000, "ZZ9 9AA", 51.45),
                                   IDS[2]: (362500, "ZZ9 9AA", 51.45)}

    monthly = tmp_path / "pp-monthly-update-new-version.csv"
    monthly.write_text(_line(4, 330000, postcode="ZZ9 9AB", status="A")      # added
                       + _line(0, 345000, status="C")                         # its price corrected
                       + _line(1, 355000, postcode="", status="D")            # deleted
                       + _line(5, 299000, postcode="ZY8 1AA", status="A"))    # elsewhere
    await cli.update(repo, str(monthly), ["ZZ9"])
    out = capsys.readouterr().out
    assert "4 rows read, 3 kept in ZZ9: 1 added, 1 changed, 0 unchanged, 1 deleted" in out
    assert await _stored(pool) == {IDS[0]: (345000, "ZZ9 9AA", 51.45), IDS[2]: (362500, "ZZ9 9AA", 51.45),
                                   IDS[4]: (330000, "ZZ9 9AB", 51.45)}

    await cli.update(repo, str(monthly), ["ZZ9"])
    assert "0 added, 0 changed, 2 unchanged, 0 deleted" in capsys.readouterr().out
    assert located == ["ZZ9 9AA", "ZZ9 9AB"]        # each postcode looked up once


async def test_a_sale_whose_postcode_changes_is_placed_again(pool, located, tmp_path, capsys):
    repo = SoldPriceRepository(pool)
    first = tmp_path / "a.csv"
    first.write_text(_line(0, 340000, postcode="ZY8 1AA") + _line(1, 300000, postcode="ZY8 2BB")
                     + _line(2, 280000, postcode=""))
    await cli.load(repo, [], str(first), ["ZY8"])
    out = capsys.readouterr().out
    assert "1 without a postcode (land and new plots), skipped" in out and "not read" not in out
    assert "Coordinates: 0 of 2 postcodes found, 1 more as retired postcodes, 1 sales placed; not known: ZY8 2BB" \
        in out
    assert await pool.fetchval("SELECT postcode_retired FROM sold_prices WHERE transaction_id = $1::uuid", IDS[0])

    again = tmp_path / "b.csv"
    again.write_text(_line(0, 340000, postcode="ZZ9 9AC", status="C"))
    await cli.update(repo, str(again), ["ZY8", "ZZ9"])
    assert (await _stored(pool))[IDS[0]] == (340000, "ZZ9 9AC", 51.45)
    assert not await pool.fetchval("SELECT postcode_retired FROM sold_prices WHERE transaction_id = $1::uuid", IDS[0])

    await cli.summary(repo)
    assert "Retired" in capsys.readouterr().out


async def test_the_districts_are_those_the_listings_were_placed_in(pool, capsys):
    county = await pool.fetchval("INSERT INTO places (name, place_type) VALUES ('Itest County', 'county') RETURNING id")
    await pool.execute("INSERT INTO places (name, place_type, parent_id) VALUES ('ZZ9 9ZZ', 'postcode', $1)", county)
    assert "ZZ9" in await SoldPriceRepository(pool).districts()
    with pytest.raises(cli.UsageError, match="Not a postcode district: nowhere"):
        await cli.load(SoldPriceRepository(pool), [], "unused.csv", ["nowhere"])
    with pytest.raises(cli.UsageError, match="No yearly file for 1990"):
        await cli.load(SoldPriceRepository(pool), [1990], None, ["ZZ9"])


async def test_a_file_that_cannot_be_read_is_reported_and_the_load_goes_on(pool, located, tmp_path, capsys):
    good = tmp_path / "good.csv"
    good.write_text(_line(6, 400000))
    result = await cli._files(SoldPriceRepository(pool), [str(tmp_path / "missing.csv"), str(good)], ["ZZ9"])
    out = capsys.readouterr().out
    assert result == 1 and "missing.csv: not read:" in out and "good.csv: 1 rows read, 1 kept" in out


async def _areas(pool):
    rows = await pool.fetch("""SELECT transaction_id::text AS id, area_code FROM sold_prices
                               WHERE transaction_id = ANY($1::uuid[]) ORDER BY 1""", IDS)
    return {r["id"]: r["area_code"] for r in rows}


async def test_fr126_a_sale_takes_its_local_authority_or_its_postcode_sector_s(pool, located, tmp_path, capsys):
    repo = SoldPriceRepository(pool)
    path = tmp_path / "pp.csv"
    path.write_text(_line(0, 340000) + _line(1, 300000, postcode="ZZ9 9ZR")      # retired, in the sector ZZ9 9
                    + _line(2, 280000, postcode="ZY8 1AA"))                         # retired, its sector unknown
    await cli.load(repo, [], str(path), ["ZZ9", "ZY8"])
    assert "1 given their postcode sector's local authority" in capsys.readouterr().out
    assert await _areas(pool) == {IDS[0]: AREA, IDS[1]: AREA, IDS[2]: None}

    # A sale located before its local authority was looked up is looked up again.
    await pool.execute("UPDATE sold_prices SET area_code = NULL WHERE transaction_id = $1::uuid", IDS[0])
    located.clear()
    await cli.coordinates(repo)
    assert "ZZ9 9AA" in located and (await _areas(pool))[IDS[0]] == AREA

    await cli.summary(repo)
    assert "Area" in capsys.readouterr().out


HPI = """Date,RegionName,AreaCode,AveragePrice,Index,DetachedIndex,SemiDetachedIndex,TerracedIndex,FlatIndex
01/06/2025,Itestshire,E99999999,340000,150.0,151.0,149.0,148.0,130.0
01/09/2026,Itestshire,E99999999,345000,147.0,148.0,146.0,145.0,
01/09/2026,Elsewhere,E99999998,250000,120.0,,,,
"""


async def test_fr126_the_index_is_loaded_for_the_sales_areas(pool, located, tmp_path, capsys, monkeypatch):
    repo = SoldPriceRepository(pool)

    class Unplaced(SoldPriceRepository):
        async def area_codes(self):
            return set()

    with pytest.raises(cli.UsageError, match="run coordinates first"):
        await cli.hpi(Unplaced(pool), "unused.csv")
    path = tmp_path / "pp.csv"
    path.write_text(_line(0, 340000))
    await cli.load(repo, [], str(path), ["ZZ9"])

    hpi = tmp_path / "UK-HPI-full-file-2026-09.csv"
    hpi.write_text(HPI)
    await cli.hpi(repo, str(hpi))
    out = capsys.readouterr().out
    assert "UK-HPI-full-file-2026-09.csv: 3 rows read, 9 figures kept for 1 of" in out
    rows = await pool.fetch("SELECT month, property_type, hpi FROM house_price_index WHERE area_code = $1 "
                            "ORDER BY 1, 2", AREA)
    assert [(r["month"], r["property_type"], float(r["hpi"])) for r in rows][:5] == [
        (date(2025, 6, 1), "A", 150.0), (date(2025, 6, 1), "D", 151.0), (date(2025, 6, 1), "F", 130.0),
        (date(2025, 6, 1), "S", 149.0), (date(2025, 6, 1), "T", 148.0)]
    assert await pool.fetchval("SELECT count(*) FROM house_price_index WHERE area_code = 'E99999998'") == 0

    # Downloaded, the latest month's file not out yet: the month before. A revision replaces a figure.
    latest, before = months_to_try(date.today())[:2]
    asked = []

    async def download(url):
        asked.append(url)
        if f"{latest:%Y-%m}" in url:
            raise httpx.HTTPStatusError("404", request=httpx.Request("GET", url), response=httpx.Response(404))
        for line in HPI.replace("147.0", "146.5").splitlines():
            yield line

    monkeypatch.setattr(cli, "download_lines", download)
    await cli.hpi(repo)
    assert [u.rsplit("-", 2)[-2:] for u in asked] == [[f"{latest:%Y}", f"{latest:%m}.csv"],
                                                       [f"{before:%Y}", f"{before:%m}.csv"]]
    assert float(await pool.fetchval("SELECT hpi FROM house_price_index WHERE area_code = $1 AND property_type = 'A' "
                                     "AND month = '2026-09-01'", AREA)) == 146.5
