"""
Floor areas from Energy Performance Certificates against the test
database (FR-12.2, AC-56): each postcode is searched once and its
certificates kept; each sale to value takes the area of the certificate
of its address lodged last before it sold, read in full once; a sale no
certificate names keeps none, and sales not used to value a house are
not looked up. A postcode is searched again for a sale loaded since it
was searched (FR-12.8).
"""
from datetime import date

import pytest

import manage_sold_prices as cli
from db.repositories.epc import EpcRepository
from db.repositories.sold_prices import SoldPriceRepository
from tests.integration.test_sold_prices import IDS, _line, located, pool  # noqa: F401  (fixtures)
from utils.epc import Certificate

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.asyncio]

CERTIFICATES = {      # as a search gives them: no floor area
    "ZZ9 9AA": [Certificate("itest-old", "ZZ9 9AA", "1 Itest Road", None, None, None, None, date(2015, 3, 1)),
                Certificate("itest-new", "ZZ9 9AA", "1 Itest Road", None, None, None, None, date(2024, 2, 1)),
                Certificate("itest-other", "ZZ9 9AA", "7 Itest Road", None, None, None, None, date(2020, 1, 1))],
    "ZZ9 9AB": [],
}
AREAS = {"itest-old": 85.0, "itest-new": 97.1, "itest-other": 70.0}


@pytest.fixture
async def epc(pool, monkeypatch):  # noqa: F811
    asked = []

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def certificates(self, postcode):
            asked.append(postcode)
            return CERTIFICATES.get(postcode, [])

        async def floor_area(self, certificate_id):
            asked.append(certificate_id)
            return AREAS.get(certificate_id)

    monkeypatch.setattr(cli, "epc_client", Client)
    yield asked
    await pool.execute("DELETE FROM epc_certificates WHERE certificate_id LIKE 'itest-%'")
    await pool.execute("DELETE FROM epc_postcodes WHERE postcode LIKE 'ZZ9 %'")


async def _sales(pool, tmp_path, located):  # noqa: F811
    path = tmp_path / "pp.csv"
    path.write_text(_line(0, 340000) + _line(1, 300000, postcode="ZZ9 9AB")    # 1 and 2 Itest Road
                    + _line(2, 250000, postcode="ZZ9 9AC", kind="F")            # a flat
                    + _line(3, 200000, postcode="ZZ9 9AD", category="B")        # a repossession
                    + _line(4, 280000, postcode="ZZ9 9AE", sold_on="2020-05-01"))   # long ago
    await cli.load(SoldPriceRepository(pool), [], str(path), ["ZZ9"])


async def _areas(pool):  # noqa: F811
    rows = await pool.fetch("""SELECT transaction_id::text AS id, floor_m2, epc_lodged_on FROM sold_prices
                               WHERE transaction_id = ANY($1::uuid[]) ORDER BY 1""", IDS)
    return {r["id"]: (r["floor_m2"] and float(r["floor_m2"]), r["epc_lodged_on"]) for r in rows}


async def test_ac56_a_sale_takes_its_latest_certificate_s_area_and_one_without_keeps_none(pool, epc, located, tmp_path,
                                                                                           capsys):
    await _sales(pool, tmp_path, located)
    capsys.readouterr()
    repo = SoldPriceRepository(pool)
    assert await cli.areas(repo, EpcRepository(pool), ["ZZ9"], None, None) == 0
    out = capsys.readouterr().out
    assert "Certificates: 2 postcodes searched, 3 certificates kept" in out
    assert "1 certificates read for their floor area" in out
    assert "Floor areas: 1 of 2 house sales since" in out and "given their certificate's (50%)" in out
    assert await _areas(pool) == {IDS[0]: (97.1, date(2024, 2, 1)), IDS[1]: (None, None), IDS[2]: (None, None),
                                  IDS[3]: (None, None), IDS[4]: (None, None)}

    # The sale keeps which certificate that was (FR-12.18).
    assert await pool.fetchval("SELECT epc_certificate_id FROM sold_prices WHERE transaction_id = $1::uuid",
                               IDS[0]) == "itest-new"

    # Only the certificate chosen is read in full, and nothing is asked twice: a second run asks for nothing.
    await cli.areas(repo, EpcRepository(pool), ["ZZ9"], None, None)
    assert epc == ["ZZ9 9AA", "ZZ9 9AB", "itest-new"]
    assert "Certificates: 0 postcodes searched" in capsys.readouterr().out

    # An earlier date takes in the older sale's postcode too.
    await cli.areas(repo, EpcRepository(pool), ["ZZ9"], None, None, date(2020, 1, 1))
    assert epc[-1] == "ZZ9 9AE"

    await cli.summary(repo)
    assert "Sized" in capsys.readouterr().out


async def test_a_bulk_download_gives_the_areas_without_the_api(pool, epc, located, tmp_path, capsys):
    await _sales(pool, tmp_path, located)
    bulk = tmp_path / "certificates.csv"
    bulk.write_text("LMK_KEY,ADDRESS1,ADDRESS2,ADDRESS3,POSTCODE,TOTAL_FLOOR_AREA,LODGEMENT_DATE,UPRN\n"
                    "itest-bulk,2 Itest Road,,,ZZ9 9AB,88.4,2021-09-09,\n")
    await cli.areas(SoldPriceRepository(pool), EpcRepository(pool), None, None, [str(bulk)])
    assert "certificates.csv: 1 certificates kept" in capsys.readouterr().out
    assert (await _areas(pool))[IDS[1]] == (88.4, date(2021, 9, 9))
    assert epc == []          # a bulk file needs no API


async def test_a_refused_token_stops_the_run(pool, located, tmp_path, monkeypatch):  # noqa: F811
    await _sales(pool, tmp_path, located)

    class Refused:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def certificates(self, postcode):
            raise PermissionError("401 Unauthorized")

        async def floor_area(self, certificate_id):
            raise PermissionError("401 Unauthorized")

    monkeypatch.setattr(cli, "epc_client", Refused)
    with pytest.raises(cli.UsageError, match="refused the token: 401"):
        await cli.areas(SoldPriceRepository(pool), EpcRepository(pool), ["ZZ9"], None, None)


async def test_fr128_a_postcode_is_searched_again_for_a_sale_loaded_since(pool, epc, located, tmp_path, capsys,
                                                                          monkeypatch):
    await _sales(pool, tmp_path, located)
    repo, certificates = SoldPriceRepository(pool), EpcRepository(pool)
    await cli.areas(repo, certificates, ["ZZ9"], None, None)
    monkeypatch.setitem(CERTIFICATES, "ZZ9 9AB", [
        Certificate("itest-late", "ZZ9 9AB", "6 Itest Road", None, None, None, None, date(2025, 6, 1))])
    monkeypatch.setitem(AREAS, "itest-late", 120.0)

    monthly = tmp_path / "pp-monthly-update-new-version.csv"
    monthly.write_text(_line(5, 450000, postcode="ZZ9 9AB", status="A"))         # 6 Itest Road, sold since
    await cli.update(repo, str(monthly), ["ZZ9"])
    capsys.readouterr()
    await cli.areas(repo, certificates, ["ZZ9"], None, None)
    assert "Certificates: 1 postcodes searched" in capsys.readouterr().out
    assert epc[3:] == ["ZZ9 9AB", "itest-late"]       # ZZ9 9AA, its sale sized, is not searched again
    assert float(await pool.fetchval("SELECT floor_m2 FROM sold_prices WHERE transaction_id = $1::uuid",
                                     IDS[5])) == 120.0
