"""
Sold prices against the test database (FR-12.1, FR-12.3, AC-55): a load
keeps the sales of its postcode districts by transaction ID, a month's
file adds, changes and deletes them, the same file twice changes nothing,
and each sale takes its postcode's coordinates.

The sales are in ZZ9 and ZY8, districts no real postcode has.
"""
import asyncpg
import pytest

import manage_sold_prices as cli
from db.config import DB_CONFIG
from db.repositories.sold_prices import SoldPriceRepository

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.asyncio]

IDS = [f"0d1c2b3a-4e5f-4a6b-8c7d-0000000000{n:02d}" for n in range(1, 8)]


@pytest.fixture
async def pool():
    pool = await asyncpg.create_pool(**DB_CONFIG, min_size=1, max_size=2)
    try:
        yield pool
    finally:
        await pool.execute("DELETE FROM sold_prices WHERE transaction_id = ANY($1::uuid[])", IDS)
        await pool.execute("DELETE FROM places WHERE place_type = 'postcode' AND name LIKE 'ZZ9 %'")
        await pool.execute("DELETE FROM places WHERE place_type = 'county' AND name = 'Itest County'")
        await pool.close()


@pytest.fixture
def located(monkeypatch):
    """postcodes.io, answering for ZZ9 postcodes, knowing ZY8 1AA only as a
    retired postcode, and not knowing the rest."""
    asked = []

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def lookup_postcodes(self, postcodes):
            asked.extend(postcodes)
            return {p: ((51.45, -1.02) if p.startswith("ZZ9") else None) for p in postcodes}

        async def lookup_retired_postcode(self, postcode):
            return (51.46, -1.03) if postcode == "ZY8 1AA" else None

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
