"""
Sold comparables in estimate_price and offer_price (db/estimate_price.sql,
FR-12.4, FR-12.5, FR-12.6, AC-57, AC-58): a house is valued from what
houses of its type and size near it sold for in the last 24 months,
brought to today by the House Price Index, when there are enough of them,
else from asking prices as before, and offer_price takes the
asking-to-sold discount off only an estimate made from asking prices.
"""
from datetime import date
from decimal import Decimal

import json
import asyncpg
import pytest

import manage_sold_prices as cli
from db.repositories.backtest import BacktestRepository
from db.repositories.epc import EpcRepository
from db.repositories.sold_prices import SoldPriceRepository
from tests.integration.test_estimate_price import KM, _plans, _street, fn  # noqa: F401  (fn is a fixture)
from tests.integration.test_matching import IDS, _scraped, pool  # noqa: F401  (pool is a fixture)
from utils.epc import Certificate, details_of

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.asyncio]

LAT, LON = 51.45, -1.02          # where _scraped puts a listing


async def _sale(conn, price, m2, *, kind="S", category="A", months=3, km=0.5, paon="1", street="ITEST ROAD",
                postcode="ZZ9 9AA"):
    """A sale with its certificate's floor area, km north of the house."""
    await conn.execute(
        """INSERT INTO sold_prices (transaction_id, price, sold_on, postcode, paon, street, property_type,
                                    new_build, tenure, category, floor_m2, latitude, longitude)
           VALUES (gen_random_uuid(), $1, current_date - make_interval(months => $2), $10, $3, $4, $5,
                   false, 'F', $6, $7, $8, $9)""",
        price, months, paon, street, kind, category, m2, LAT + km * KM, LON, postcode)


def _weighted(comps, share):
    """The £/m² at which the sales cheaper per m² reach this share of the
    weight, as estimate_price works it out."""
    rows = sorted(comps, key=lambda c: (c["price_per_m2"], str(c["transaction_id"])))
    total, cum = sum(c["weight"] for c in rows), Decimal(0)
    for c in rows:
        cum += c["weight"]
        if cum >= Decimal(share) * total:
            return c["price_per_m2"]


async def _type(conn, listing_id, name):
    """Give the listing this Rightmove property type."""
    type_id = await conn.fetchval(
        """INSERT INTO property_types (name) VALUES ($1)
           ON CONFLICT (name) DO UPDATE SET name = EXCLUDED.name RETURNING id""", name)
    await conn.execute("UPDATE listing_snapshots SET property_type_id = $2 WHERE listing_id = $1", listing_id, type_id)


async def _semi(pool, fn):  # noqa: F811
    """A semi-detached house of 1,000 sq ft by its plan (92.9 m2), four
    similar semi-detached sales within 1 km, and three sales that must not
    count: a terraced one, a repossession and one 30 months old."""
    me = IDS[0]
    await _scraped(pool, me, "ITEST-M-ROMANS", building="Itest Circuit Road", price=420000)
    await _plans(pool, me, 1000)
    await _type(fn, me, "Semi-detached house")
    for n, (price, m2) in enumerate([(380000, 90), (390000, 92), (400000, 95), (410000, 98)], start=1):
        await _sale(fn, price, m2, paon=str(n), km=0.2 * n)
    await _sale(fn, 300000, 93, kind="T", paon="20")
    await _sale(fn, 250000, 93, category="B", paon="21")
    await _sale(fn, 350000, 93, months=30, paon="22")
    return me


@pytest.mark.parametrize("name, kind", [
    ("Semi-detached house", "S"), ("Semi-detached bungalow", "S"), ("Terraced house", "T"),
    ("End of terrace house", "T"), ("Mews", "T"), ("Town house", "T"), ("Detached house", "D"),
    ("Link detached house", "D"), ("Detached bungalow", "D"), ("Flat", "F"), ("Maisonette", "F"),
    ("Bungalow", None), ("Cottage", None), (None, None),
])
async def test_a_listing_s_type_in_the_land_registry_s_terms(fn, name, kind):  # noqa: F811
    assert await fn.fetchval("SELECT land_registry_type($1)", name) == kind


async def test_ac57_a_house_is_valued_from_its_sold_comparables(pool, fn):  # noqa: F811
    me = await _semi(pool, fn)
    comps = await fn.fetch("SELECT * FROM sold_comps($1)", me)
    assert [(c["address"], c["property_type"], float(c["m2"]), float(c["distance_km"])) for c in comps] == [
        ("1 ITEST ROAD", "S", 90.0, 0.2), ("2 ITEST ROAD", "S", 92.0, 0.4),
        ("3 ITEST ROAD", "S", 95.0, 0.6), ("4 ITEST ROAD", "S", 98.0, 0.8)]
    assert {(c["radius_km"], c["size_tol"]) for c in comps} == {(1.0, 0.15)}

    found = await fn.fetchrow("SELECT * FROM estimate_price($1)", me)
    per_m2 = _weighted(comps, "0.5")
    assert (found["basis"], found["comps"], found["sold_comps"], found["sale_type"]) == ("sold", 4, 4, "S")
    assert (found["radius_km"], found["size_tol"], found["median_price_per_m2"]) == (1.0, 0.15, per_m2)
    assert float(found["estimate"]) == round(float(per_m2) * float(found["area_m2"]), -3)

    # Sold prices are what houses sell for: no discount comes off.
    offer = await fn.fetchrow("SELECT basis, estimate, value FROM offer_price($1, p_needs_refurb => false)", me)
    assert (offer["basis"], offer["value"]) == ("sold", offer["estimate"])


async def test_a_type_the_listing_does_not_name_is_passed(pool, fn):  # noqa: F811
    me = await _semi(pool, fn)
    await _type(fn, me, "Cottage")
    found = await fn.fetchrow("SELECT basis, sold_comps, sale_type, sale_type_from FROM estimate_price($1)", me)
    assert (found["basis"], found["sold_comps"], found["sale_type"], found["sale_type_from"]) == ("asking", 0, None, None)
    found = await fn.fetchrow("SELECT basis, sold_comps, sale_type, sale_type_from FROM estimate_price($1, p_type => 's')",
                              me)
    assert (found["basis"], found["sold_comps"], found["sale_type"], found["sale_type_from"]) == ("sold", 4, "S", "given")


@pytest.mark.parametrize("text, kind", [
    ("A well presented three bedroom semi-detached house close to the station", "S"),
    ("This semi detached bungalow offers", "S"),
    ("An extended four bedroom detached family home with a garage", "D"),
    ("A link-detached house on a quiet road", "D"),
    ("Set back from the road, this detached property", "D"),
    ("An end of terrace Victorian cottage", "T"),
    ("a two bedroom mid-terrace home", "T"),
    ("CHAIN FREE TERRACED HOUSE", "T"),
    ("A Victorian terrace house in the town centre", "T"),
    # not the house's own type
    ("A bungalow with a detached garage and the house has a garden", None),
    ("A detached double garage, a detached annexe and a workshop", None),
    ("The bungalow has a roof terrace, the property also has", None),
    ("A bungalow on a corner plot", None),
    (None, None),
    # the first the text says
    ("A semi-detached house, unlike the detached houses opposite", "S"),
])
async def test_a_house_s_type_from_its_description(fn, text, kind):  # noqa: F811
    assert await fn.fetchval("SELECT type_from_description($1)", text) == kind


async def test_a_listing_that_names_no_type_takes_its_description_s(pool, fn):  # noqa: F811
    me = await _semi(pool, fn)
    await _type(fn, me, "House")
    await fn.execute("UPDATE listing_snapshots SET description = $2 WHERE listing_id = $1", me,
                     "A three bedroom semi-detached house with a detached garage.")
    found = await fn.fetchrow("SELECT basis, sold_comps, sale_type, sale_type_from FROM estimate_price($1)", me)
    assert (found["basis"], found["sold_comps"], found["sale_type"], found["sale_type_from"]) == \
        ("sold", 4, "S", "description")
    assert await cli.show(fn, me) == 0


async def test_a_listing_that_names_no_type_takes_another_listing_s(pool, fn):  # noqa: F811
    me = await _semi(pool, fn)
    await _type(fn, me, "House")
    # The same house advertised by a second agent, as a semi.
    other = IDS[1]
    await _scraped(pool, other, "ITEST-M-DAVIS", building="Itest Circuit Road", price=430000)
    await _type(fn, other, "Semi-detached house")
    await fn.execute("""UPDATE listings SET dwelling_id = (SELECT dwelling_id FROM listings WHERE listing_id = $1)
                        WHERE listing_id = $2""", me, other)
    assert tuple(await fn.fetchrow("SELECT kind, kind_from FROM listing_sale_type($1)", me)) == \
        ("S", "another listing")         # the cheaper listing, typed House, stands for the house


async def test_ac58_too_few_sales_value_from_asking_prices_as_before(pool, fn):  # noqa: F811
    me = await _street(pool)                    # terraced, four listings for sale within 2 km
    before = await fn.fetchrow("SELECT estimate, comps, radius_km FROM estimate_price($1)", me)
    await _sale(fn, 330000, 95, kind="T", km=1.5)
    await _sale(fn, 340000, 92, kind="T", km=2.5, paon="2")

    found = await fn.fetchrow("SELECT * FROM estimate_price($1)", me)
    assert (found["basis"], found["sold_comps"], found["asking_comps"], found["sale_type"]) == ("asking", 2, 4, "T")
    assert (found["estimate"], found["comps"], found["radius_km"]) == tuple(before)
    sold = await fn.fetch("SELECT radius_km FROM sold_comps($1)", me)
    assert [s["radius_km"] for s in sold] == [3.0, 3.0]          # the widest search, which found them

    offer = await fn.fetchrow("SELECT basis, estimate, value FROM offer_price($1, p_needs_refurb => false)", me)
    assert (offer["basis"], offer["value"]) == ("asking", round(offer["estimate"] * Decimal("0.96")))


async def _index(conn, months_ago, **types):
    """The House Price Index of the sales' area in a month: S=100, A=90..."""
    for kind, hpi in types.items():
        await conn.execute(
            """INSERT INTO house_price_index (area_code, month, property_type, hpi)
               VALUES ('E99999997', date_trunc('month', current_date - make_interval(months => $1))::date, $2, $3)""",
            months_ago, kind, hpi)


async def test_fr126_sale_prices_are_brought_to_the_latest_month_of_the_index(pool, fn):  # noqa: F811
    me = await _semi(pool, fn)
    comps = await fn.fetch("SELECT price, price_today, hpi_change FROM sold_comps($1)", me)
    assert {(c["price"] == c["price_today"], c["hpi_change"]) for c in comps} == {(True, None)}   # no index

    await fn.execute("UPDATE sold_prices SET area_code = 'E99999997' WHERE postcode = 'ZZ9 9AA'")
    await _index(fn, 3, S=100, A=100)           # the month they sold in
    await _index(fn, 1, S=95, A=90)             # the latest month published
    comps = await fn.fetch("SELECT * FROM sold_comps($1)", me)
    assert [(c["price"], c["price_today"], float(c["hpi_change"])) for c in comps] == [
        (380000, 361000, -5.0), (390000, 370500, -5.0), (400000, 380000, -5.0), (410000, 389500, -5.0)]
    assert [int(c["price_per_m2"]) for c in comps] == [round(c["price_today"] / float(c["m2"])) for c in comps]
    found = await fn.fetchrow("SELECT estimate, area_m2, median_price_per_m2 FROM estimate_price($1)", me)
    assert float(found["estimate"]) == round(float(_weighted(comps, "0.5")) * float(found["area_m2"]), -3)

    # A type without an index of its own takes the area's of all properties.
    await fn.execute("DELETE FROM house_price_index WHERE area_code = 'E99999997' AND property_type = 'S'")
    assert {float(c["hpi_change"]) for c in await fn.fetch("SELECT hpi_change FROM sold_comps($1)", me)} == {-10.0}

    # A sale after the latest month keeps its price.
    await _sale(fn, 395000, 93, months=0, paon="5", km=0.1)
    await fn.execute("UPDATE sold_prices SET area_code = 'E99999997' WHERE postcode = 'ZZ9 9AA'")
    latest = await fn.fetchrow("SELECT price, price_today, hpi_change FROM sold_comps($1) WHERE address = '5 ITEST ROAD'",
                               me)
    assert (latest["price_today"], float(latest["hpi_change"])) == (395000, 0.0)


async def test_the_index_is_carried_on_at_its_recent_pace_when_asked(pool, fn):  # noqa: F811
    me = await _semi(pool, fn)                  # its four semis sold 3 months ago
    await fn.execute("UPDATE sold_prices SET area_code = 'E99999997' WHERE postcode = 'ZZ9 9AA'")
    await _index(fn, 7, S=100)
    await _index(fn, 1, S=95)                   # 5% down in the 6 months to the latest month published
    comps = await fn.fetch("SELECT * FROM sold_comps($1)", me)
    assert {(float(c["hpi_change"]), c["trend_change"]) for c in comps} == {(-5.0, None)}

    # Carried on from the latest month to today at the same pace.
    days = await fn.fetchval("SELECT current_date - date_trunc('month', current_date - interval '1 month')::date")
    trend = 0.95 ** (min(days / 30.44, 6) / 6)
    comps = await fn.fetch("SELECT * FROM sold_comps($1, p_trend => true)", me)
    assert {float(c["trend_change"]) for c in comps} == {round(100 * (trend - 1), 1)}
    assert all(abs(c["price_today"] - c["price"] * 0.95 * trend) <= 0.5 for c in comps)
    found = await fn.fetchrow("SELECT estimate, area_m2 FROM estimate_price($1, p_trend => true)", me)
    assert float(found["estimate"]) == round(float(_weighted(comps, "0.5")) * float(found["area_m2"]), -3)

    # Valued as at a past day, the index is read as published then: not the month just gone.
    lagged = await fn.fetch("SELECT hpi_change FROM sold_comps($1, p_as_of => current_date - 20)", me)
    assert {float(c["hpi_change"]) for c in lagged} == {0.0}


async def test_an_estimate_from_sales_is_calibrated_by_the_stored_factor(pool, fn):  # noqa: F811
    me = await _semi(pool, fn)
    plain = await fn.fetchrow("SELECT * FROM estimate_price($1)", me)
    assert float(plain["calibration"]) == 1                  # none stored
    comps = await fn.fetch("SELECT * FROM sold_comps($1)", me)
    raw = float(_weighted(comps, "0.5")) * float(plain["area_m2"])

    await fn.execute("""INSERT INTO app_settings (key, value, description)
                        VALUES ('valuation.calibration', '0.935', 'test')""")
    found = await fn.fetchrow("SELECT * FROM estimate_price($1)", me)
    assert (float(found["calibration"]), float(found["estimate"])) == (0.935, round(raw * 0.935, -3))
    assert float(found["estimate_low"]) == round(float(_weighted(comps, "0.25")) * float(plain["area_m2"]) * 0.935,
                                                 -3)
    assert found["median_price_per_m2"] == plain["median_price_per_m2"]          # the sales' own
    assert float(found["asking_vs_estimate"]) == round(100 * (found["asking_price"] / (raw * 0.935) - 1), 1)
    found = await fn.fetchrow("SELECT * FROM estimate_price($1, p_calibration => 1)", me)
    assert found["estimate"] == plain["estimate"]

    # A stored value its rule refuses is ignored; an estimate from asking prices is never calibrated.
    await fn.execute("UPDATE app_settings SET value = '3' WHERE key = 'valuation.calibration'")
    assert float((await fn.fetchrow("SELECT * FROM estimate_price($1)", me))["calibration"]) == 1
    await fn.execute("UPDATE app_settings SET value = '0.9' WHERE key = 'valuation.calibration'")
    asking = await fn.fetchrow("SELECT * FROM estimate_price($1, p_type => 'D')", me)
    assert (asking["basis"], float(asking["calibration"])) == ("asking", 1)


async def test_the_backtest_measures_and_stores_the_calibration(pool, fn, capsys, monkeypatch):  # noqa: F811
    me = await _semi(pool, fn)                  # on Itest Circuit Road; four semis on Itest Road sold 3 months ago
    await _agreed(fn, me, 60, 420000)
    await _sale(fn, 410000, 88, street="ITEST CIRCUIT RD", paon="12", km=0.1, months=1)
    with pytest.raises(cli.UsageError, match="without the variant"):
        await cli.backtest(fn, trend=True, calibrate=True)
    assert await cli.backtest(fn, worst=0, calibrate=True) == 0
    out = capsys.readouterr().out
    stored = await fn.fetchrow("SELECT * FROM valuation_backtest WHERE variant = 'current'")
    factor = round(410000 / float(stored["estimate"]), 3)
    assert f"Calibration: × {factor:.3f}, the median of what they sold for over their estimates" in out
    assert "median error 0.0%" in out                       # one house: calibrated to its price
    assert "Not stored: 1 houses valued from sales, under 30; the stored calibration stays" in out
    assert await fn.fetchval("SELECT count(*) FROM app_settings WHERE key = 'valuation.calibration'") == 0

    monkeypatch.setattr(cli, "CALIBRATION_MIN_HOUSES", 1)
    await cli.backtest(fn, worst=0, calibrate=True)
    assert f"Stored valuation.calibration = {factor}" in capsys.readouterr().out
    assert await fn.fetchval("SELECT value::text FROM app_settings WHERE key = 'valuation.calibration'") == str(factor)
    assert float(stored["estimate"]) == float((await fn.fetchrow(  # stored uncalibrated
        "SELECT estimate FROM estimate_price($1, p_as_of => $2, p_calibration => 1)", me, stored["agreed_on"]))[0])


async def test_an_estimate_moves_toward_the_sales_next_to_the_house_when_asked(pool, fn):  # noqa: F811
    me = await _semi(pool, fn)                  # sales 0.2 to 0.8 km off on Itest Road
    await _sale(fn, 330000, 94, street="ITEST CIRCUIT ROAD", paon="30", km=0.9)   # on its own street, cheaper
    comps = await fn.fetch("SELECT * FROM sold_comps($1)", me)
    plain = await fn.fetchrow("SELECT * FROM estimate_price($1)", me)
    assert (plain["local_comps"], float(plain["estate_factor"])) == (None, 1)

    near = [c for c in comps if c["same_as"] or float(c["distance_km"]) <= 0.3]
    assert sorted(c["address"] for c in near) == ["1 ITEST ROAD", "30 ITEST CIRCUIT ROAD"]
    factor = (float(_weighted(near, "0.5")) / float(_weighted(comps, "0.5"))) ** (2 / 5)   # two: 2 / (2 + 3)
    found = await fn.fetchrow("SELECT * FROM estimate_price($1, p_estate => true)", me)
    assert (found["local_comps"], float(found["estate_factor"])) == (2, round(factor, 3))
    assert float(found["estimate"]) == round(float(_weighted(comps, "0.5")) * float(found["area_m2"]) * factor, -3)
    assert factor < 1 and found["estimate"] < plain["estimate"]

    # Only the sales on its street within 0.1 km; and more of them would move it further.
    found = await fn.fetchrow("SELECT * FROM estimate_price($1, p_estate => true, p_estate_km => 0.1)", me)
    assert found["local_comps"] == 1
    found = await fn.fetchrow("SELECT * FROM estimate_price($1, p_estate => true, p_estate_k => 1)", me)
    assert float(found["estate_factor"]) == round(factor ** (5 / 2 * 2 / 3), 3)


async def test_the_expected_sale_price_moves_the_asking_price_toward_the_estimate(pool, fn, capsys):  # noqa: F811
    me = await _semi(pool, fn)                  # asking £420,000
    found = await fn.fetchrow("SELECT * FROM estimate_price($1)", me)
    assert (found["basis"], found["expected_price"]) == ("sold", 420000)        # none stored: the asking price
    raw = float(found["estimate"])              # no calibration stored

    await fn.execute("""INSERT INTO app_settings (key, value, description)
                        VALUES ('valuation.sale_weight', '0.25', 'test'), ('valuation.sale_shift', '0.98', 'test')""")
    found = await fn.fetchrow("SELECT * FROM estimate_price($1)", me)
    comps = await fn.fetch("SELECT * FROM sold_comps($1)", me)
    model = float(_weighted(comps, "0.5")) * float(found["area_m2"])
    assert abs(raw - model) < 500
    assert float(found["expected_price"]) == round(420000 * 0.98 * (model / 420000) ** 0.25, -3)
    asking = await fn.fetchrow("SELECT * FROM estimate_price($1, p_type => 'D')", me)
    assert (asking["basis"], asking["expected_price"]) == ("asking", None)

    assert await cli.show(fn, me) == 0
    assert f"likely to sell for £{found['expected_price']:,.0f}, its asking price £420,000" in capsys.readouterr().out


async def _backtested(fn, rows):
    """valuation_backtest rows of variant 'test', one a house of the test's
    listings: (asking, estimate, sold), agreed a day apart in that order."""
    dwellings = await fn.fetch("SELECT DISTINCT dwelling_id FROM listings WHERE listing_id = ANY($1) ORDER BY 1",
                               IDS)
    for n, ((asking, estimate, sold), d) in enumerate(zip(rows, dwellings)):
        await fn.execute(
            """INSERT INTO valuation_backtest (variant, dwelling_id, listing_id, transaction_id, agreed_on,
                                               asking_price, sold_price, sold_on, basis, estimate)
               VALUES ('test', $1, 'x', gen_random_uuid(), DATE '2026-01-01' + $2::int, $3, $4, DATE '2026-06-01',
                       'sold', $5)""", d["dwelling_id"], n, asking, sold, estimate)


async def test_the_backtest_fits_the_expected_sale_price_and_bands_the_gap(pool, fn):  # noqa: F811
    await _unmeasured(pool, fn)                 # nine houses
    ratios = [0.95, 1.05, 1.15, 1.25, 1.0, 1.1, 1.2, 1.3]
    await _backtested(fn, [(400000, 400000 * r, round(400000 * 0.98 * r ** 0.2)) for r in ratios])
    repo = BacktestRepository(fn)
    fit = await repo.sale_fit("test")
    assert (round(fit["weight"], 3), round(fit["shift"], 3), fit["houses"], fit["later"]) == (0.2, 0.98, 8, 4)
    assert fit["error"] < 0.001 and fit["later_error"] < 0.001 and fit["asking_error"] > 0.01
    assert cli.sale_fit_holds({**fit, "houses": 30}) is None
    assert "under 30" in cli.sale_fit_holds(fit)
    assert "asking prices" in cli.sale_fit_holds({**fit, "houses": 30, "later_error": 0.5})
    assert "outside" in cli.sale_fit_holds({**fit, "houses": 30, "weight": 1.5})

    bands = await repo.gap("test", 1.0)
    assert [(b["label"], b["houses"]) for b in bands] == [
        ("below its asking price", 1), ("0-10% above", 2), ("10-20% above", 2), ("over 20% above", 3)]
    assert [b["label"] for b in await repo.gap("test", 0.8)][0] == "below its asking price"


async def test_the_backtest_stores_the_sale_fit_when_it_holds(pool, fn, capsys, monkeypatch):  # noqa: F811
    me = await _semi(pool, fn)
    await _agreed(fn, me, 60, 420000)
    await _sale(fn, 410000, 88, street="ITEST CIRCUIT RD", paon="12", km=0.1, months=1)
    fit = {"weight": 0.21, "shift": 0.985, "early_weight": 0.2, "early_shift": 0.98, "houses": 216, "error": 0.03,
           "asking_error": 0.025, "within_5": 0.7, "later": 108, "later_error": 0.024, "later_asking_error": 0.026}

    async def sale_fit(self, variant):
        return fit
    monkeypatch.setattr(BacktestRepository, "sale_fit", sale_fit)
    await cli.backtest(fn, worst=0, calibrate=True)
    out = capsys.readouterr().out
    assert "Expected sale price, asking × 0.985 × (estimate / asking)^0.210: median error 3.0% (asking alone 2.5%)" \
        in out
    assert "on the 108 agreed later: median error 2.4% (asking alone 2.6%)" in out
    assert "Stored valuation.sale_weight = 0.21, valuation.sale_shift = 0.985" in out
    assert "By how far the estimate (×" in out and "sold " in out
    stored = {r["key"]: float(r["value"]) for r in await fn.fetch(
        "SELECT key, value::text AS value FROM app_settings WHERE key LIKE 'valuation.sale_%'")}
    assert stored == {"valuation.sale_weight": 0.21, "valuation.sale_shift": 0.985}

    fit["later_error"] = 0.03                   # no closer than the asking prices: kept as it was
    await cli.backtest(fn, worst=0, calibrate=True)
    assert "Sale fit not stored: fitted on the houses agreed first" in capsys.readouterr().out


async def test_the_condition_and_layout_a_house_s_descriptions_name(pool, fn, capsys):  # noqa: F811
    me = await _semi(pool, fn)                  # 92.9 m² by its plan
    await fn.execute("UPDATE listing_snapshots SET description = $2 WHERE listing_id = $1", me,
                     "A 2 + 1 bedroom semi in need of   Modernisation: it requires refurbishment, with a box room.")
    found = {r["aspect"]: dict(r) for r in await fn.fetch("SELECT * FROM house_condition($1)", me)}
    assert (found["condition"]["level"], found["condition"]["phrase"], float(found["condition"]["cost_per_m2"])) \
        == ("refurbish", "requires refurbishment", 400)          # the highest rank of the three found
    assert (found["layout"]["level"], found["layout"]["phrase"], float(found["layout"]["amount"])) \
        == ("two_plus_one", "box room", 25000)                     # the longer of "2+1" and "box room"

    # As at a past day, the description then.
    await fn.execute("""INSERT INTO listing_snapshots (listing_id, description, created_at)
                        VALUES ($1, 'Ready for a lick of paint.', now() - interval '30 days')""", me)
    then = await fn.fetch("SELECT aspect, level FROM house_condition($1, current_date - 10)", me)
    assert [tuple(r) for r in then] == [("condition", "touch_up")]

    await fn.execute("UPDATE house_condition_levels SET priced_on = current_date")      # no inflation yet
    value = await fn.fetchrow("SELECT * FROM estimate_price($1)", me)
    assert (value["condition"], float(value["works"]), value["works_from"], value["layout"],
            float(value["layout_discount"]), value["construction"]) == \
        ("refurbish", 37000.0, "dictionary", "two_plus_one", 25000.0, None)          # £400 × 92.9 m²
    assert value["value_as_is"] == value["estimate"] - 37000 - 25000
    offer = await fn.fetchrow("SELECT * FROM offer_price($1)", me)
    assert (offer["refurb_from"], float(offer["refurb_cost"]), float(offer["layout_discount"])) == \
        ("description", 37000.0, 25000.0)
    assert offer["value"] == value["estimate"] - 25000
    passed = await fn.fetchrow("SELECT * FROM offer_price($1, p_value => 400000)", me)
    assert (passed["value"], passed["layout_discount"]) == (400000, None)        # your own value: as it is

    assert await cli.show(fn, me) == 0
    out = capsys.readouterr().out
    assert 'Its descriptions say refurbish ("requires refurbishment"): works about £37,000; ' \
           'two_plus_one ("box room"): £25,000 off; as it is' in out

    # Priced a year ago, the works are 5% dearer today (valuation.works_inflation), or as the setting says.
    await fn.execute("UPDATE house_condition_levels SET priced_on = current_date - 365")
    dearer = await fn.fetchval("SELECT works FROM estimate_price($1)", me)
    assert float(dearer) == round(400 * 92.903 * 1.05 ** (365 / 365.25), -3)
    await fn.execute("INSERT INTO app_settings (key, value, description) VALUES ('valuation.works_inflation', '0', 't')")
    assert float(await fn.fetchval("SELECT works FROM estimate_price($1)", me)) == 37000

    # Passed: the whole amount, or a rate per m², for any house.
    passed = await fn.fetchrow("SELECT * FROM estimate_price($1, p_works => 52000)", me)
    assert (float(passed["works"]), passed["works_from"]) == (52000, "passed")
    passed = await fn.fetchrow("SELECT * FROM estimate_price($1, p_works_per_m2 => 300)", me)
    assert (float(passed["works"]), passed["works_from"]) == (28000, "passed")            # £300 × 92.9 m²
    offer = await fn.fetchrow("SELECT * FROM offer_price($1, p_refurb_per_m2 => 300)", me)
    assert (offer["refurb_from"], float(offer["refurb_cost"])) == ("per_m2", 28000)

    # A non-standard construction takes its share of the estimate off.
    await fn.execute("UPDATE listing_snapshots SET description = 'NB - Concrete Construction.' WHERE listing_id = $1",
                     me)
    concrete = await fn.fetchrow("SELECT * FROM estimate_price($1)", me)
    assert (concrete["construction"], concrete["construction_phrase"], concrete["condition"]) == \
        ("non_standard", "concrete construction", None)
    assert float(concrete["construction_discount"]) == round(0.15 * float(concrete["estimate"]), -3)
    assert concrete["value_as_is"] == concrete["estimate"] - concrete["construction_discount"]
    offer = await fn.fetchrow("SELECT * FROM offer_price($1)", me)
    assert (offer["value"], offer["construction_discount"]) == \
        (concrete["estimate"] - concrete["construction_discount"], concrete["construction_discount"])

    # Patterns find words between, and the text they matched is reported; a house let as flats loses a share.
    await fn.execute("UPDATE listing_snapshots SET description = $2 WHERE listing_id = $1", me,
                     "Converted into two self-contained apartments, in need of general modernisation; "
                     "the 3rd bedroom being off Bedroom 2.")
    found = {r["aspect"]: (r["level"], r["phrase"]) for r in await fn.fetch("SELECT * FROM house_condition($1)", me)}
    assert found == {"condition": ("modernise", "in need of general modernisation"),
                     "layout": ("two_plus_one", "3rd bedroom being off bedroom"),
                     "use": ("converted", "self-contained apartments")}
    flats = await fn.fetchrow("SELECT * FROM estimate_price($1)", me)
    assert (flats["house_use"], float(flats["use_discount"])) == ("converted", round(0.2 * float(flats["estimate"]), -3))
    assert flats["value_as_is"] == flats["estimate"] - flats["works"] - 25000 - flats["use_discount"]
    offer = await fn.fetchrow("SELECT * FROM offer_price($1)", me)
    assert offer["use_discount"] == flats["use_discount"]
    with pytest.raises(asyncpg.InvalidRegularExpressionError):       # a pattern that does not compile is refused
        async with fn.transaction():
            await fn.execute("INSERT INTO house_condition_phrases VALUES ('[unclosed', 'touch_up', true)")
    await fn.execute("UPDATE listing_snapshots SET description = 'NB - Concrete Construction.' WHERE listing_id = $1",
                     me)

    # The dictionary is a table: a phrase added is found.
    await fn.execute("INSERT INTO house_condition_phrases VALUES ('concrete', 'touch_up')")
    found = {r["aspect"]: r["phrase"] for r in await fn.fetch("SELECT * FROM house_condition($1)", me)}
    assert found == {"condition": "concrete", "construction": "concrete construction"}


@pytest.mark.parametrize("street, key", [
    ("Tyle Rd", "TYLE ROAD"), ("Chitty's Walk", "CHITTYS WALK"), ("St Peters Road", "ST PETERS ROAD"),
    ("  hatford   road ", "HATFORD ROAD"), ("", None), (None, None),
])
async def test_streets_are_compared_written_out(fn, street, key):  # noqa: F811
    assert await fn.fetchval("SELECT street_key($1)", street) == key


async def test_fr127_the_house_s_own_street_and_postcode_come_first_and_weigh_more(pool, fn):  # noqa: F811
    me = await _semi(pool, fn)                  # on Itest Circuit Road
    await fn.execute("""UPDATE dwellings SET postcode = 'ZZ9 9AB'
                        WHERE id = (SELECT dwelling_id FROM listings WHERE listing_id = $1)""", me)
    await _sale(fn, 470000, 94, street="ITEST CIRCUIT RD", paon="7", km=0.9)       # its street, written short
    await _sale(fn, 455000, 93, street="ITEST CLOSE", paon="8", km=0.7, postcode="ZZ9 9AB")   # its postcode

    comps = await fn.fetch("SELECT * FROM sold_comps($1)", me)
    assert [(c["address"], c["same_as"]) for c in comps] == [
        ("8 ITEST CLOSE", "postcode"), ("7 ITEST CIRCUIT RD", "street"), ("1 ITEST ROAD", None),
        ("2 ITEST ROAD", None), ("3 ITEST ROAD", None), ("4 ITEST ROAD", None)]
    weights = {c["address"]: float(c["weight"]) for c in comps}
    assert weights["7 ITEST CIRCUIT RD"] == pytest.approx(2 / 1.9, abs=0.002)     # doubled, 0.9 km off
    assert weights["1 ITEST ROAD"] == pytest.approx(1 / 1.2, abs=0.002)
    assert weights["7 ITEST CIRCUIT RD"] > weights["1 ITEST ROAD"] > weights["4 ITEST ROAD"]

    found = await fn.fetchrow("SELECT * FROM estimate_price($1)", me)
    assert (found["median_price_per_m2"], found["comps"]) == (_weighted(comps, "0.5"), 6)
    assert (float(found["estimate_low"]), float(found["estimate_high"])) == (
        round(float(_weighted(comps, "0.25")) * float(found["area_m2"]), -3),
        round(float(_weighted(comps, "0.75")) * float(found["area_m2"]), -3))
    # The two dearer sales on its street and in its postcode pull the estimate up more than their number would.
    unweighted = sorted(c["price_per_m2"] for c in comps)[2]
    assert found["median_price_per_m2"] > unweighted


async def _its_street(fn):  # noqa: F811
    """Sales on the house's own street, Itest Circuit Road: houses of any
    type and size that count, and those that must not."""
    await _sale(fn, 300000, 70, kind="T", street="ITEST CIRCUIT ROAD", paon="31", km=0.1, months=12)
    await _sale(fn, 290000, None, kind="T", street="ITEST CIRCUIT RD", paon="33", km=0.2, months=30)  # no area
    await _sale(fn, 320000, 120, street="ITEST CIRCUIT ROAD", paon="35", km=0.3, months=50)
    await _sale(fn, 200000, 50, kind="F", street="ITEST CIRCUIT ROAD", paon="37", km=0.1)          # a flat
    await _sale(fn, 150000, 70, kind="T", category="B", street="ITEST CIRCUIT ROAD", paon="39", km=0.1)
    await _sale(fn, 250000, 70, kind="T", street="ITEST CIRCUIT ROAD", paon="41", km=0.1, months=66)  # too old
    await _sale(fn, 500000, 90, street="ITEST CIRCUIT ROAD", paon="43", km=1.5)   # a street of that name elsewhere


async def test_fr1216_what_houses_on_its_own_street_sold_for(pool, fn):  # noqa: F811
    me = await _semi(pool, fn)                  # on Itest Circuit Road; four semis sold on Itest Road
    plain = await fn.fetchrow("SELECT * FROM estimate_price($1)", me)
    assert (plain["street_sales"], plain["street_high"], float(plain["street_factor"])) == (0, None, 1)

    await _its_street(fn)
    found = await fn.fetchrow("SELECT * FROM estimate_price($1)", me)
    assert (found["street_sales"], found["street_median"], found["street_high"]) == (3, 300000, 320000)
    assert float(found["street_factor"]) == 1 and found["estimate"] == plain["estimate"]   # reported, not applied
    assert found["estimate"] > 320000

    # Capped at 1.1 × the street's highest sale: the range, the expected price and the value with it.
    capped = await fn.fetchrow("SELECT * FROM estimate_price($1, p_street_cap => 1.1)", me)
    factor = 352000 / float(found["estimate"])
    assert float(capped["estimate"]) == 352000
    assert float(capped["street_factor"]) == pytest.approx(factor, abs=0.002)
    assert float(capped["estimate_low"]) == pytest.approx(float(found["estimate_low"]) * factor, abs=1000)
    assert float(capped["estimate_high"]) == pytest.approx(float(found["estimate_high"]) * factor, abs=1000)
    assert capped["value_as_is"] == capped["estimate"]

    # The backtest values uncalibrated: it caps the estimate the stored calibration would give.
    await fn.execute("""INSERT INTO app_settings (key, value, description) VALUES ('valuation.calibration', '0.9', '')
                        ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value""")
    calibrated = await fn.fetchrow("SELECT * FROM estimate_price($1, p_street_cap => 1.1)", me)
    assert float(calibrated["estimate"]) == 352000 and calibrated["calibration"] == Decimal("0.9")
    bare = await BacktestRepository(fn).value(me, date.today(), street_cap=1.1 / 0.9)
    assert round(float(bare["estimate"]) * 0.9, -3) == 352000
    await fn.execute("DELETE FROM app_settings WHERE key = 'valuation.calibration'")

    # An estimate under the cap stands, and so does one with fewer than three sold on its street.
    loose = await fn.fetchrow("SELECT * FROM estimate_price($1, p_street_cap => 2)", me)
    assert (loose["estimate"], float(loose["street_factor"])) == (found["estimate"], 1)
    await fn.execute("DELETE FROM sold_prices WHERE paon = '35' AND street = 'ITEST CIRCUIT ROAD'")
    few = await fn.fetchrow("SELECT * FROM estimate_price($1, p_street_cap => 1.1)", me)
    assert (few["street_sales"], few["estimate"], float(few["street_factor"])) == (2, found["estimate"], 1)

    # As at a past day, the sales in the 5 years before it: the one 66 months old too.
    past = await fn.fetchrow("SELECT * FROM estimate_price($1, p_as_of => current_date - 400)", me)
    assert (past["street_sales"], past["street_high"]) == (2, 290000)


async def test_fr1216_show_prints_its_street_s_sales_and_an_area_given(pool, fn, capsys):  # noqa: F811
    me = await _semi(pool, fn)
    await _its_street(fn)
    await cli.show(fn, me)
    out = capsys.readouterr().out.splitlines()
    assert out[1].startswith("  On its street: 3 sold in 5 years, median £300,000, highest £320,000 at today's "
                             "prices; the estimate is ") and out[1].endswith("% above the highest")

    await cli.show(fn, me, area_m2=95)
    out = capsys.readouterr().out
    assert "of 95.0 m² (given)" in out


async def test_fr128_show_prints_a_house_s_estimate_and_sold_comparables(pool, fn, capsys):  # noqa: F811
    me = await _semi(pool, fn)
    assert await cli.show(fn, me) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith(f"{me}: £") and "from 4 semi-detached sales within 1 km and 15% of 92.9 m² (plan)" \
        in out[0]
    assert out[1].split()[:4] == ["Sold", "Price", "Today", "Index"]
    assert [line.rsplit("  ", 1)[-1] for line in out[2:6]] == [
        "1 ITEST ROAD, ZZ9 9AA", "2 ITEST ROAD, ZZ9 9AA", "3 ITEST ROAD, ZZ9 9AA", "4 ITEST ROAD, ZZ9 9AA"]
    assert "£380,000" in out[2] and out[-1].startswith("Contains HM Land Registry data")

    await _type(fn, me, "Cottage")
    await cli.show(fn, me)
    assert "neither its listings nor its description say whether it is detached, semi-detached or terraced: " \
           "pass --type; valued from 0 asking prices" in capsys.readouterr().out
    await cli.show(fn, me, kind="S")
    assert "from 4 semi-detached sales" in capsys.readouterr().out


async def test_show_says_when_the_functions_are_not_loaded(pool):  # noqa: F811
    if await pool.fetchval("SELECT EXISTS (SELECT 1 FROM pg_proc WHERE proname = 'sold_comps')"):
        pytest.skip("the valuation functions are loaded in this database")
    with pytest.raises(cli.UsageError, match="db/estimate_price.sql"):
        await cli.show(pool, IDS[0])


async def test_a_type_set_on_the_house_by_hand_comes_before_the_listing_s(pool, fn, tmp_path, capsys):  # noqa: F811
    me = await _semi(pool, fn)
    await _type(fn, me, "House")
    repo = SoldPriceRepository(pool)            # committed; the house goes with the test's listings
    assert await repo.set_house_type(me, "S") == {
        "dwelling_id": await fn.fetchval("SELECT dwelling_id FROM listings WHERE listing_id = $1", me), "was": None}
    found = await fn.fetchrow("SELECT sale_type, sale_type_from, sold_comps FROM estimate_price($1)", me)
    assert tuple(found) == ("S", "house", 4)

    # Set by hand, it is the house's type even over the listing's own; p_type still wins.
    await _type(fn, me, "Terraced house")
    assert tuple(await fn.fetchrow("SELECT kind, kind_from FROM listing_sale_type($1)", me)) == ("S", "house")
    assert tuple(await fn.fetchrow("SELECT kind, kind_from FROM listing_sale_type($1, 'd')", me)) == ("D", "given")

    # The command, one listing or a list noted from the photos.
    await cli.house_type(repo, me, "none")
    assert "is now without a type set (was semi-detached)" in capsys.readouterr().out
    assert tuple(await fn.fetchrow("SELECT kind, kind_from FROM listing_sale_type($1)", me)) == ("T", "listing")
    noted = tmp_path / "types.txt"
    noted.write_text(f"https://www.rightmove.co.uk/properties/{me}#/?channel=RES_BUY, S (semi)\n"
                     "https://www.rightmove.co.uk/properties/99999999, T\n"
                     "no listing, T\n")
    await cli.house_type(repo, None, None, str(noted))
    out = capsys.readouterr().out
    assert "1 listings typed, 1 houses; not stored: 99999999" in out
    assert "skipped, no listing or no type: no listing, T" in out
    assert await fn.fetchval("SELECT sale_type FROM dwellings WHERE id = (SELECT dwelling_id FROM listings "
                             "WHERE listing_id = $1)", me) == "S"
    with pytest.raises(cli.UsageError, match="Not a type: bungalow"):
        await cli.house_type(repo, me, "bungalow")

    # Other: written so in the list, it is not valued from house sales, though four semis sold near it.
    noted.write_text(f"https://www.rightmove.co.uk/properties/{me}, Park Home (Bungalow)\n")
    await cli.house_type(repo, None, None, str(noted))
    assert "1 listings typed, 1 houses, 1 of them other" in capsys.readouterr().out
    found = await fn.fetchrow("SELECT basis, sold_comps, sale_type, sale_type_from FROM estimate_price($1)", me)
    assert tuple(found) == ("asking", 0, "O", "house")
    await cli.show(fn, me)
    assert f"{me}: marked other, so not valued from house sales; valued from 0 asking prices" \
        in capsys.readouterr().out


async def _agreed(conn, listing_id, days_ago, price):
    """A snapshot of the listing showing sale agreed, days ago, at its asking price."""
    status = await conn.fetchval("SELECT id FROM statuses WHERE name = 'SOLD STC'") or await conn.fetchval(
        "INSERT INTO statuses (name) VALUES ('SOLD STC') RETURNING id")
    await conn.execute(
        """INSERT INTO listing_snapshots (listing_id, status_id, price, latitude, longitude, created_at)
           VALUES ($1, $2, $3, $4, $5, now() - make_interval(days => $6))""",
        listing_id, status, price, LAT, LON, days_ago)


async def test_fr723_a_plan_s_walk_through_bedroom_is_the_layout_two_plus_one(pool, fn):  # noqa: F811
    me = await _semi(pool, fn)                  # its descriptions name no layout
    assert await fn.fetch("SELECT * FROM house_condition($1) WHERE aspect = 'layout'", me) == []
    await fn.execute(
        """UPDATE listing_floorplans SET room_graph = $2::jsonb WHERE listing_id = $1""", me,
        '{"model": "claude-haiku-5-5", "walk_through": [{"floor": "first", "bedroom": "Bedroom 3", '
        '"through": ["Bedroom 2"]}]}')
    found = await fn.fetchrow("SELECT * FROM house_condition($1) WHERE aspect = 'layout'", me)
    assert (found["level"], found["phrase"], float(found["amount"])) == \
        ("two_plus_one", "plan: Bedroom 3 through Bedroom 2", 25000)
    value = await fn.fetchrow("SELECT layout, layout_phrase, layout_discount FROM estimate_price($1)", me)
    assert (value["layout"], value["layout_phrase"], float(value["layout_discount"])) == \
        ("two_plus_one", "plan: Bedroom 3 through Bedroom 2", 25000.0)


async def test_fr1215_a_level_set_by_hand_overrides_the_descriptions_and_plans(pool, fn, capsys):  # noqa: F811
    me = await _semi(pool, fn)
    await fn.execute("UPDATE listing_snapshots SET description = 'Requiring modernisation throughout.' "
                     "WHERE listing_id = $1", me)
    await fn.execute(
        "UPDATE listing_floorplans SET room_graph = $2::jsonb WHERE listing_id = $1", me,
        '{"walk_through": [{"floor": "first", "bedroom": "Bedroom 3", "through": ["Bedroom 2"]}]}')
    assert await cli.house_condition_cmd(fn, me, None, None) == 0
    out = capsys.readouterr().out
    assert "  condition: modernise (requiring modernisation)" in out
    assert "  layout: two_plus_one (plan: Bedroom 3 through Bedroom 2)" in out and "  use: none found" in out

    # Seen on the viewing: refurbishment, and the plan's 2+1 read wrong.
    await cli.house_condition_cmd(fn, me, "refurbish", None, "seen on the viewing")
    await cli.house_condition_cmd(fn, me, "none", "layout")
    out = capsys.readouterr().out
    assert "condition set by hand to refurbish" in out and "has no layout to take off, set by hand" in out
    rows = {r["aspect"]: r for r in await fn.fetch("SELECT * FROM house_condition($1)", me)}
    assert (rows["condition"]["level"], rows["condition"]["phrase"]) == ("refurbish", "set by hand: seen on the viewing")
    assert "layout" not in rows
    value = await fn.fetchrow("SELECT condition, layout, layout_discount FROM estimate_price($1)", me)
    assert (value["condition"], value["layout"], value["layout_discount"]) == ("refurbish", None, None)
    assert "  layout: none, set by hand" in (await cli.house_condition_cmd(fn, me, None, None), capsys.readouterr().out)[1]

    # Back to the descriptions and plans.
    await cli.house_condition_cmd(fn, me, "auto", "layout")
    assert "layout is left to its descriptions and plans" in capsys.readouterr().out
    assert (await fn.fetchrow("SELECT level FROM house_condition($1) WHERE aspect = 'layout'", me))["level"] == \
        "two_plus_one"
    for args, message in [(("loft", None), "Not a level: loft"), (("none", None), "Name the aspect for none"),
                          (("refurbish", "layout"), "refurbish is a condition, not a layout")]:
        with pytest.raises(cli.UsageError, match=message):
            await cli.house_condition_cmd(fn, me, *args)
    with pytest.raises(cli.UsageError, match="no such listing"):
        await cli.house_condition_cmd(fn, "99999999", None, None)


async def test_fr1215_a_merge_moves_what_was_set_by_hand_to_the_house_kept(pool, fn):  # noqa: F811
    from db.repositories.dwellings import _merge_dwellings
    from db.repositories.house_condition import set_condition
    me = await _semi(pool, fn)
    await _like(pool, 5, "3", 1000, 0.2)
    other = IDS[5]
    older, newer = [await fn.fetchval("SELECT dwelling_id FROM listings WHERE listing_id = $1", x) for x in (me, other)]
    await set_condition(fn, newer, "layout", "two_plus_one", "the plan")
    await set_condition(fn, newer, "condition", "touch_up")
    await set_condition(fn, older, "condition", "refurbish")
    await _merge_dwellings(fn, older, newer)
    rows = {r["aspect"]: r["level"] for r in await fn.fetch(
        "SELECT aspect, level FROM house_condition_set WHERE dwelling_id = $1", older)}
    assert rows == {"layout": "two_plus_one", "condition": "refurbish"}       # the house kept keeps its own
    assert await fn.fetchval("SELECT count(*) FROM house_condition_set WHERE dwelling_id = $1", newer) == 0


@pytest.mark.parametrize("text, found", [
    ("Bedroom three, which is accessed via bedroom two, overlooks the garden.", True),
    ("Access to the third bedroom is through the master bedroom.", True),
    ("Bedroom 3 off bedroom 2.", True),
    ("The en-suite shower room is accessed from the master bedroom.", False),
    ("Bedroom 3 off the landing.", False),
])
async def test_fr1215_agents_ways_of_saying_the_third_bedroom_is_through_another(pool, fn, text, found):  # noqa: F811
    me = await _semi(pool, fn)
    await fn.execute("UPDATE listing_snapshots SET description = $2 WHERE listing_id = $1", me, text)
    rows = await fn.fetch("SELECT level FROM house_condition($1) WHERE aspect = 'layout'", me)
    assert bool(rows) is found and all(r["level"] == "two_plus_one" for r in rows)


async def test_a_value_as_at_a_past_day_counts_only_the_sales_before_it(pool, fn):  # noqa: F811
    me = await _semi(pool, fn)                  # its four semis sold three months ago
    found = await fn.fetchrow("SELECT basis, sold_comps FROM estimate_price($1, p_as_of => current_date - 60)", me)
    assert tuple(found) == ("sold", 4)
    found = await fn.fetchrow("SELECT basis, sold_comps FROM estimate_price($1, p_as_of => current_date - 120)", me)
    assert tuple(found) == ("asking", 0)


async def test_an_area_factor_values_the_house_in_the_certificates_measure(pool, fn):  # noqa: F811
    me = await _semi(pool, fn)                  # 92.9 m² by its plan
    found = await fn.fetchrow("SELECT * FROM estimate_price($1, p_area_factor => 0.9)", me)
    comps = await fn.fetch("SELECT * FROM sold_comps($1, p_area_factor => 0.9)", me)
    assert float(found["area_m2"]) == 83.6 and found["sold_comps"] == 3          # 98 m² is no longer within 15%
    assert [float(c["m2"]) for c in comps] == [90.0, 92.0, 95.0]
    assert float(found["estimate"]) == round(float(_weighted(comps, "0.5")) * 92.903 * 0.9, -3)


async def test_the_backtest_values_a_sold_house_as_at_its_sale_agreed(pool, fn, capsys):  # noqa: F811
    me = await _semi(pool, fn)                  # on Itest Circuit Road; four semis on Itest Road sold 3 months ago
    await _agreed(fn, me, 60, 420000)
    await _sale(fn, 410000, 88, street="ITEST CIRCUIT RD", paon="12", km=0.1, months=1)   # its own sale
    await _sale(fn, 300000, 88, street="ITEST CIRCUIT ROAD", paon="14", km=0.1, months=1)  # too far below asking
    await _sale(fn, 415000, 88, street="OTHER ROAD", paon="16", km=0.1, months=1)          # another street
    await _sale(fn, 412000, 88, kind="T", street="ITEST CIRCUIT ROAD", paon="18", km=0.1, months=1)   # a terrace

    repo = BacktestRepository(fn)
    pairs = await repo.pairs()
    mine = [p for p in pairs if p["listing_id"] == me]
    assert [(p["asking"], p["sold_price"], float(p["epc_m2"])) for p in mine] == [(420000, 410000, 88.0)]

    assert await cli.backtest(fn, worst=1) == 0
    out = capsys.readouterr().out
    assert "houses linked to their own sale" in out and "Certificate area over floorplan area" in out
    stored = await fn.fetchrow("SELECT * FROM valuation_backtest WHERE variant = 'current' AND listing_id = $1", me)
    as_of = await fn.fetchrow("SELECT * FROM estimate_price($1, p_as_of => $2)", me, stored["agreed_on"])
    assert (stored["basis"], stored["sold_comps"], stored["estimate"]) == ("sold", 4, as_of["estimate"])
    assert float(stored["epc_m2"]) == 88.0 and stored["sold_price"] == 410000

    await cli.backtest(fn, estate=True, estate_km=0.5, worst=0)
    assert "Backtest estate 0.5 km:" in capsys.readouterr().out
    await cli.backtest(fn, street_cap=1.1, worst=0)
    out = capsys.readouterr().out
    assert "Backtest street cap 1.1:" in out and "Fewer than 3 sales on its street: 1 houses" in out
    stored = await fn.fetchrow("SELECT * FROM valuation_backtest WHERE variant = 'street cap 1.1'")
    assert (stored["street_sales"], float(stored["street_factor"])) == (0, 1)

    # A condition its description named as the sale was agreed is reported against the rest.
    await fn.execute("UPDATE listing_snapshots SET description = 'Requires refurbishment.' WHERE listing_id = $1", me)
    await cli.backtest(fn, worst=0)
    out = capsys.readouterr().out
    assert "Condition refurbish: 1 houses sold -/m² under the rest (the dictionary's £400/m²)" in out
    stored = await fn.fetchrow("SELECT condition, works FROM valuation_backtest WHERE variant = 'current'")
    assert stored["condition"] == "refurbish" and float(stored["works"]) > 0
    await fn.execute("UPDATE listing_snapshots SET description = 'Concrete construction.' WHERE listing_id = $1", me)
    await cli.backtest(fn, worst=0)
    assert "Construction non_standard: 1 houses sold - on the rest (the dictionary's -15.0%)" in \
        capsys.readouterr().out

    # A variant is stored apart, and compared with the model as it is on the houses both valued.
    await cli.backtest(fn, area_factor=0.95, worst=0)
    out = capsys.readouterr().out
    assert "Backtest area 0.95:" in out and "On the 1 houses the model as it is valued too" in out
    assert await fn.fetchval("SELECT count(DISTINCT variant) FROM valuation_backtest WHERE listing_id = $1", me) == 4

    # Valued at its own certificate's area, as given: no factor converts it.
    await cli.backtest(fn, area_factor=0.95, own_epc=True, worst=1)
    out = capsys.readouterr().out
    assert "Backtest area 0.95, own epc:" in out and "88.0 m² valued (given)" in out and "given 1 (error" in out
    stored = await fn.fetchrow("SELECT * FROM valuation_backtest WHERE variant = 'area 0.95, own epc'")
    assert (float(stored["area_m2"]), stored["area_from"], stored["area_factor"]) == (88.0, "given", 1)

    # Its own certificate, lodged before the sale was agreed, sizes it; --no-own-certificate leaves it to the plan.
    await _own_certificate(fn, me, m2=86)
    await cli.backtest(fn, worst=1)
    out = capsys.readouterr().out
    assert "own certificate 1 (error" in out and "86.0 m² valued (own certificate)" in out
    stored = await fn.fetchrow("SELECT * FROM valuation_backtest WHERE variant = 'current'")
    assert (float(stored["area_m2"]), stored["area_factor"]) == (86.0, 1)
    await cli.backtest(fn, own_certificate=False, worst=1)
    out = capsys.readouterr().out
    assert "Backtest no own certificate:" in out and "valued (plan)" in out
    await cli.backtest(fn, certificate_type=True, worst=0)
    assert "Backtest certificate type:" in capsys.readouterr().out
    await cli.backtest(fn, typical_garage=False, worst=0)
    assert "Backtest no typical garage:" in capsys.readouterr().out

    # A second sale that fits leaves the house out: only certain pairs count.
    await _sale(fn, 405000, 90, street="ITEST CIRCUIT ROAD", paon="20", km=0.1, months=1)
    assert me not in {p["listing_id"] for p in await repo.pairs()}


async def _like(pool, n, beds, sqft, km):  # noqa: F811
    """Another house for sale km north of the house, of this many bedrooms
    and area by its plan: terraced, as _scraped types it."""
    await _scraped(pool, IDS[n], "ITEST-M-DAVIS", building=f"Itest Like Road {n}", bedrooms=beds,
                   lat=LAT + km * KM, price=400000)
    await _plans(pool, IDS[n], sqft)


async def _unmeasured(pool, fn):  # noqa: F811
    """A three bedroom semi-detached house whose listing gives no area, five
    like it for sale within 2 km (900 to 1,300 sq ft by their plans: the
    fifth 1.5 km off), three not like it (four bedrooms, terraced, 4 km
    off), and four semi-detached sales of 98 to 108 m² near it."""
    me = IDS[0]
    await _scraped(pool, me, "ITEST-M-ROMANS", building="Itest Circuit Road", price=420000)
    for n, (sqft, km) in enumerate([(900, 0.2), (1000, 0.4), (1100, 0.6), (1200, 0.8), (1300, 1.5)], start=1):
        await _like(pool, n, "3", sqft, km)
    await _like(pool, 6, "4", 2000, 0.3)
    await _like(pool, 7, "3", 500, 0.3)        # terraced
    await _like(pool, 8, "3", 3000, 4.0)
    for listing in [me, *IDS[1:7], IDS[8]]:    # typed once every listing is in, as _type locks the type
        await _type(fn, listing, "Semi-detached house")
    for n, (price, m2) in enumerate([(392000, 98), (400000, 100), (416000, 104), (432000, 108)], start=1):
        await _sale(fn, price, m2, paon=str(n), km=0.2 * n)
    return me


async def test_the_usual_area_of_a_house_like_it(pool, fn):  # noqa: F811
    me = await _unmeasured(pool, fn)
    found = await fn.fetchrow("SELECT * FROM typical_area($1)", me)
    assert (float(found["m2"]), float(found["m2_low"]), float(found["m2_high"])) == (102.2, 92.9, 111.5)
    assert (found["houses"], found["radius_km"], found["source"]) == (5, 2.0, "listings")  # four in 1 km: too few
    assert await fn.fetchval("SELECT count(*) FROM typical_area($1, p_min => 6)", me) == 0
    assert await fn.fetchval("SELECT count(*) FROM typical_area($1, p_type => 'D')", me) == 0


async def _certificate(conn, n, address, m2, kind="S", rooms=4, lodged=date(2024, 5, 1), uprn=None,
                       postcode="ZZ9 9AC", form="Semi-Detached"):
    """A certificate of the postcode read for its form, as manage_sold_prices.py
    areas stores it: its area, built form, kind and habitable rooms."""
    await conn.execute(
        """INSERT INTO epc_certificates (certificate_id, postcode, address1, uprn, floor_m2, lodged_on, details_at,
                                         built_form, property_type, kind, habitable_rooms, form_read_at)
           VALUES ($1, $2, $3, $4, $5, $6, now(), $7, 'House', $8, $9, now())""",
        f"itest-cert-{n}", postcode, address, uprn or f"itest-uprn-{address}", m2, lodged, form, kind, rooms)


async def _on_an_estate(pool, fn):  # noqa: F811
    """_unmeasured's house in postcode ZZ9 9AC on Itest Circuit Road, whose
    certificates give three semi-detached houses of its size on its street
    80 to 88 m² (one also by an older certificate), a terrace and a larger
    house there, and a fourth semi in the postcode on another street; in
    ZZ9 9AD, on its street, two more semis and a terrace, and a semi on
    another street; and a flat, which is no house."""
    me = await _unmeasured(pool, fn)
    await fn.execute("""UPDATE dwellings SET postcode = 'ZZ9 9AC', street = 'Itest Circuit Rd'
                        WHERE id = (SELECT dwelling_id FROM listings WHERE listing_id = $1)""", me)
    await _certificate(fn, 1, "1 Itest Circuit Road", 80, uprn="itest-1")
    await _certificate(fn, 2, "1 Itest Circuit Road", 120, uprn="itest-1", lodged=date(2012, 5, 1))   # before
    await _certificate(fn, 3, "3, Itest Circuit Road", 84, rooms=5)
    await _certificate(fn, 4, "5 Itest Circuit Road", 88, rooms=None)
    await _certificate(fn, 5, "7 Itest Circuit Road", 60, kind="T", form="Mid-Terrace")
    await _certificate(fn, 6, "9 Itest Circuit Road", 150, rooms=7)           # not of its size
    await _certificate(fn, 7, "2 Itest Close", 100)
    await _certificate(fn, 8, "11 Itest Circuit Road", 90, postcode="ZZ9 9AD")
    await _certificate(fn, 9, "13 Itest Circuit Road", 92, postcode="ZZ9 9AD")
    await _certificate(fn, 10, "15 Itest Circuit Road", 62, postcode="ZZ9 9AD", kind="T", form="End-Terrace")
    await _certificate(fn, 11, "4 Itest Close", 200, postcode="ZZ9 9AD")
    await _certificate(fn, 12, "Flat 1, 17 Itest Circuit Road", 40, kind="F", form="Mid-Terrace")
    return me


async def test_fr1210_the_usual_area_comes_from_the_certificates_of_its_postcode(pool, fn):  # noqa: F811
    me = await _on_an_estate(pool, fn)
    found = await fn.fetchrow("SELECT * FROM certificate_area($1)", me)
    assert (float(found["m2"]), float(found["m2_low"]), float(found["m2_high"]), found["certificates"],
            found["scope"]) == (84.0, 82.0, 86.0, 3, "street")
    found = await fn.fetchrow("SELECT * FROM certificate_area($1, p_min => 4)", me)     # too few on the street
    assert (float(found["m2"]), found["certificates"], found["scope"]) == (86.0, 4, "postcode")
    found = await fn.fetchrow("SELECT * FROM certificate_area($1, p_min => 5)", me)     # the terrace too
    assert (float(found["m2"]), found["certificates"], found["scope"]) == (84.0, 5, "postcode, S and T")
    assert await fn.fetchval("SELECT count(*) FROM certificate_area($1, p_type => 'D')", me) == 0

    # Its postcode too small, the other postcodes of its street.
    await fn.execute("DELETE FROM epc_certificates WHERE certificate_id IN ('itest-cert-5', 'itest-cert-7')")
    found = await fn.fetchrow("SELECT * FROM certificate_area($1, p_min => 4)", me)
    assert (float(found["m2"]), found["certificates"], found["scope"]) == (88.0, 5, "street nearby")
    found = await fn.fetchrow("SELECT * FROM certificate_area($1, p_min => 6)", me)
    assert (float(found["m2"]), found["certificates"], found["scope"]) == (86.0, 6, "street nearby, S and T")
    assert await fn.fetchval("SELECT count(*) FROM certificate_area($1, p_min => 7)", me) == 0

    found = await fn.fetchrow("SELECT * FROM typical_area($1)", me)
    assert (float(found["m2"]), found["houses"], found["radius_km"], found["source"]) == (84.0, 3, None, "street")
    found = await fn.fetchrow("SELECT * FROM typical_area($1, p_certificates => false)", me)
    assert (float(found["m2"]), found["source"]) == (102.2, "listings")


async def test_fr1210_a_house_without_an_area_is_valued_at_its_postcode_s(pool, fn, capsys):  # noqa: F811
    me = await _on_an_estate(pool, fn)
    for n, (price, m2) in enumerate([(340000, 80), (352000, 84), (360000, 88)], start=5):
        await _sale(fn, price, m2, paon=str(n), km=0.1 * n)
    found = await fn.fetchrow("SELECT * FROM estimate_price($1)", me)
    comps = await fn.fetch("SELECT * FROM sold_comps($1, p_area_m2 => 84)", me)
    assert (found["area_from"], float(found["area_m2"]), float(found["typical_m2"]), found["typical_from"]) == \
        ("certificates", 84.0, 84.0, "street")
    assert found["sold_comps"] == len(comps) and float(found["estimate"]) == \
        round(float(_weighted(comps, "0.5")) * 84, -3)

    # In plans' measure, the certificates' converted to it and back.
    found = await fn.fetchrow("SELECT * FROM estimate_price($1, p_area_factor => 0.95)", me)
    assert (float(found["area_m2"]), float(found["typical_m2"])) == (84.0, 88.4)

    found = await fn.fetchrow("SELECT * FROM estimate_price($1, p_certificate_area => false)", me)
    assert (found["area_from"], float(found["area_m2"]), found["typical_from"]) == ("typical", 102.2, "listings")

    assert await cli.show(fn, me) == 0
    assert "of 84.0 m² (the usual area of houses like it by its postcode's certificates" in capsys.readouterr().out


async def test_fr1210_the_backtest_compares_the_certificates_usual_area(pool, fn, capsys):  # noqa: F811
    me = await _on_an_estate(pool, fn)
    await _agreed(fn, me, 60, 360000)
    await _sale(fn, 355000, 82, street="ITEST CIRCUIT ROAD", paon="12", km=0.1, months=1)   # its own sale
    assert await cli.backtest(fn, worst=0) == 0
    out = capsys.readouterr().out
    assert "certificates 1 (error" in out and "area off its certificate's by 2.4% of 1)" in out
    assert await cli.backtest(fn, certificate_area=False, worst=0) == 0
    out = capsys.readouterr().out
    assert "Backtest no certificate area:" in out and "area off its certificate's by 24.6% of 1)" in out


async def test_fr1210_the_postcodes_of_listings_without_an_area_are_read_for_their_form(pool):  # noqa: F811
    me, sized = IDS[:2]
    await _scraped(pool, me, "ITEST-M-ROMANS", building="Itest Circuit Road")
    await _scraped(pool, sized, "ITEST-M-DAVIS", building="Itest Other Road", size=1000)   # the agent's size
    for listing, postcode, street in [(me, "ZY8 9AA", "Itest Circuit Rd"), (sized, "ZY8 9AB", "Itest Other Road")]:
        await pool.execute("""UPDATE dwellings SET postcode = $2, street = $3
                              WHERE id = (SELECT dwelling_id FROM listings WHERE listing_id = $1)""",
                           listing, postcode, street)
    sales = ["0d1c2b3a-4e5f-4a6b-8c7d-0000000000f1", "0d1c2b3a-4e5f-4a6b-8c7d-0000000000f2"]
    for sale, postcode, street in [(sales[0], "ZY8 9AC", "ITEST CIRCUIT ROAD"),     # its street, another postcode
                                   (sales[1], "ZY8 9AD", "ITEST CLOSE")]:          # another street
        await pool.execute(
            """INSERT INTO sold_prices (transaction_id, price, sold_on, postcode, paon, street, property_type,
                                        new_build, tenure, category)
               VALUES ($1, 300000, current_date - 30, $2, '9', $3, 'S', false, 'F', 'A')""", sale, postcode, street)
    asked = []

    class Client:
        async def certificates(self, postcode):
            asked.append(postcode)
            n = postcode[-3:]
            return [Certificate(f"itest-form-{n}-1", postcode, "1 Itest Circuit Road", None, None, f"itest-{n}1",
                                None, date(2015, 1, 1)),
                    Certificate(f"itest-form-{n}-2", postcode, "1 Itest Circuit Road", None, None, f"itest-{n}1",
                                None, date(2024, 1, 1)),            # the same house since: read instead
                    Certificate(f"itest-form-{n}-3", postcode, "3 Itest Circuit Road", None, None, f"itest-{n}3",
                                None, date(2023, 1, 1)),
                    Certificate(f"itest-form-{n}-4", postcode, "Flat 2, 5 Itest Circuit Road", None, None,
                                f"itest-{n}5", None, date(2023, 1, 1))]   # a flat: not read

        async def details(self, certificate_id):
            asked.append(certificate_id)
            if certificate_id.endswith("-2"):
                return details_of({"total_floor_area": 80, "built_form": "Semi-Detached",
                                   "property_type": "House", "number_habitable_rooms": 4})
            return None                                         # the register has no such number

    epc = EpcRepository(pool)
    try:
        # Its own postcode, then, too few like it there, the other postcode its street's sales are in.
        assert await cli._listing_forms(epc, Client(), None, cli._Failures()) == (2, 4)
        assert asked == ["ZY8 9AA", "itest-form-9AA-2", "itest-form-9AA-3",
                         "ZY8 9AC", "itest-form-9AC-2", "itest-form-9AC-3"]
        rows = {r["certificate_id"]: dict(r) for r in await pool.fetch(
            """SELECT certificate_id, floor_m2, built_form, kind, habitable_rooms, form_read_at IS NOT NULL AS read
               FROM epc_certificates WHERE postcode = 'ZY8 9AA'""")}
        assert {k: (v["floor_m2"] and float(v["floor_m2"]), v["kind"], v["habitable_rooms"], v["read"])
                for k, v in rows.items()} == {"itest-form-9AA-1": (None, None, None, False),
                                              "itest-form-9AA-2": (80.0, "S", 4, True),
                                              "itest-form-9AA-3": (None, None, None, True),
                                              "itest-form-9AA-4": (None, None, None, False)}
        # Searched and read, the postcodes are not looked up again.
        assert await cli._listing_forms(epc, Client(), None, cli._Failures()) == (0, 0)
        assert len(asked) == 6
    finally:
        await pool.execute("DELETE FROM epc_certificates WHERE certificate_id LIKE 'itest-form-%'")
        await pool.execute("DELETE FROM epc_postcodes WHERE postcode LIKE 'ZY8 %'")
        await pool.execute("DELETE FROM sold_prices WHERE transaction_id = ANY($1::uuid[])", sales)


async def test_a_house_without_an_area_is_valued_at_the_usual_one(pool, fn, capsys):  # noqa: F811
    me = await _unmeasured(pool, fn)
    found = await fn.fetchrow("SELECT * FROM estimate_price($1, p_typical_area => false)", me)
    assert (found["estimate"], found["area_from"], found["typical_m2"]) == (None, None, None)

    found = await fn.fetchrow("SELECT * FROM estimate_price($1)", me)
    comps = await fn.fetch("SELECT * FROM sold_comps($1, p_area_m2 => 102.19)", me)
    assert (found["basis"], found["sold_comps"], found["area_from"], float(found["area_m2"])) == \
        ("sold", 4, "typical", 102.2)
    assert float(found["typical_m2"]) == 102.2
    assert float(found["estimate"]) == round(float(_weighted(comps, "0.5")) * 1100 / 10.764, -3)
    assert float(found["estimate_low"]) == round(float(_weighted(comps, "0.25")) * 1000 / 10.764, -3)  # its quartiles
    assert float(found["estimate_high"]) == round(float(_weighted(comps, "0.75")) * 1200 / 10.764, -3)
    assert found["asking_comps"] is None                    # sales sufficed: asking prices not searched

    # show lists the sales searched at the usual area.
    assert await cli.show(fn, me) == 0
    out = capsys.readouterr().out
    assert "of 102.2 m² (the usual area of houses like it, none listed)" in out and "4 ITEST ROAD" in out


async def test_a_listed_area_far_above_the_usual_one_is_capped(pool, fn):  # noqa: F811
    me = await _unmeasured(pool, fn)
    await _plans(pool, me, 1400)                # 130.1 m²: over 1.2 × 102.2
    for n, m2 in enumerate([118, 122, 126, 130], start=5):
        await _sale(fn, 480000, m2, paon=str(n), km=0.1 * n)
    found = await fn.fetchrow("SELECT * FROM estimate_price($1, p_area_cap => NULL)", me)
    assert (found["area_from"], float(found["area_m2"]), float(found["typical_m2"])) == ("plan", 130.1, 102.2)
    found = await fn.fetchrow("SELECT * FROM estimate_price($1)", me)
    assert (found["area_from"], float(found["area_m2"])) == ("capped", 122.6)
    comps = await fn.fetch("SELECT * FROM sold_comps($1, p_area_m2 => 122.6)", me)
    assert found["sold_comps"] == len(comps) and float(found["estimate"]) == \
        round(float(_weighted(comps, "0.5")) * 122.6, -3)
    found = await fn.fetchrow("SELECT * FROM estimate_price($1, p_area_cap => 1.3)", me)   # 132.9: under it
    assert found["area_from"] == "plan"


async def test_an_area_given_is_valued_as_it_is(pool, fn):  # noqa: F811
    me = await _semi(pool, fn)                  # 92.9 m² by its plan; sales of 90 to 98 m²
    found = await fn.fetchrow("SELECT * FROM estimate_price($1, p_area_factor => 0.5, p_area_m2 => 80)", me)
    assert (found["area_from"], float(found["area_m2"]), found["sold_comps"]) == ("given", 80.0, 4)  # widened
    assert float(found["living_m2"]) == 92.9
    assert [float(c["m2"]) for c in await fn.fetch("SELECT * FROM sold_comps($1, 1.0, 0.15, p_area_m2 => 80)", me)] \
        == [90.0, 92.0]


async def test_the_backtest_values_houses_without_an_area_at_the_usual_one(pool, fn, capsys):  # noqa: F811
    me = await _unmeasured(pool, fn)
    await _agreed(fn, me, 60, 420000)
    await _sale(fn, 410000, 100, street="ITEST CIRCUIT ROAD", paon="12", km=0.1, months=1)   # its own sale

    assert await cli.backtest(fn, typical_area=False, worst=0) == 0
    assert "Backtest no typical area: 1 houses linked to their own sale, 0 valued" in capsys.readouterr().out
    assert await cli.backtest(fn, worst=1) == 0
    out = capsys.readouterr().out
    assert "Backtest current: 1 houses linked to their own sale, 1 valued" in out
    assert "typical 1 (error" in out and "valued (typical), EPC 100 m², usual 102.2 m²" in out
    stored = await fn.fetchrow("SELECT * FROM valuation_backtest WHERE variant = 'current'")
    assert (stored["area_from"], float(stored["typical_m2"])) == ("typical", 102.2)

    # A listed area well above the usual one is capped, reported apart, and valued as listed in a variant.
    await _plans(pool, me, 1400)                # 130.1 m²: over 1.2 × 102.2
    for n, m2 in enumerate([118, 122, 126, 130], start=5):
        await _sale(fn, 520000, m2, paon=str(n), km=0.1 * n)
    await cli.backtest(fn, worst=1)
    out = capsys.readouterr().out
    assert "capped 1 (error" in out and "122.6 m² valued (capped)" in out
    assert "Listed area over 1.2× the usual for houses like it: 1 houses" in out
    await cli.backtest(fn, area_cap=None, worst=1)
    out = capsys.readouterr().out
    assert "Backtest no cap:" in out and "130.1 m² valued (plan)" in out


async def _own_certificate(conn, listing_id, number="itest-own-1", m2=88, lodged=date(2025, 6, 1)):
    """The house's own certificate, read in full, linked as areas links it."""
    await conn.execute(
        """INSERT INTO epc_certificates (certificate_id, postcode, address1, floor_m2, lodged_on, details_at)
           VALUES ($1, 'ZZ9 9AA', '12 Itest Circuit Road', $2, $3, now())""", number, m2, lodged)
    await conn.execute("""UPDATE dwellings SET epc_certificate_id = $2
                          WHERE id = (SELECT dwelling_id FROM listings WHERE listing_id = $1)""", listing_id, number)


async def test_fr1217_a_house_is_valued_at_its_own_certificate_s_area(pool, fn, capsys):  # noqa: F811
    me = await _semi(pool, fn)                  # 92.9 m² by its plan
    plan = await fn.fetchrow("SELECT * FROM estimate_price($1)", me)
    assert (plan["area_from"], plan["certificate_m2"]) == ("plan", None)

    await _own_certificate(fn, me)
    found = await fn.fetchrow("SELECT * FROM estimate_price($1)", me)
    assert (found["area_from"], float(found["area_m2"]), float(found["certificate_m2"])) == \
        ("own certificate", 88.0, 88.0)
    comps = await fn.fetch("SELECT * FROM sold_comps($1, p_area_m2 => 88)", me)
    assert float(found["estimate"]) == round(float(_weighted(comps, "0.5")) * 88 * 1, -3)
    # In the sales' own measure: no factor converts it.
    assert (await fn.fetchval("SELECT area_m2 FROM estimate_price($1, p_area_factor => 0.95)", me)) == 88
    # An area given wins; asked, or as at a day before it was lodged, the plan's.
    assert await fn.fetchval("SELECT area_m2 FROM estimate_price($1, p_area_m2 => 95)", me) == 95
    off = await fn.fetchrow("SELECT * FROM estimate_price($1, p_own_certificate => false)", me)
    assert (off["area_from"], off["estimate"], float(off["certificate_m2"])) == ("plan", plan["estimate"], 88.0)
    past = await fn.fetchrow("SELECT * FROM estimate_price($1, p_as_of => '2025-05-01')", me)
    assert (past["area_from"], past["certificate_m2"]) == ("plan", None)

    # offer_price values at an area given too.
    offer = await fn.fetchrow("SELECT * FROM offer_price($1, p_needs_refurb => false, p_area_m2 => 95)", me)
    assert offer["estimate"] == await fn.fetchval("SELECT estimate FROM estimate_price($1, p_area_m2 => 95)", me)
    assert offer["estimate"] != found["estimate"]

    await cli.show(fn, me)
    out = capsys.readouterr().out
    assert "of 88.0 m² (its own certificate)" in out and "Its own certificate gives" not in out
    await cli.show(fn, me, area_m2=95)
    assert "Its own certificate gives 88.0 m²" in capsys.readouterr().out


async def test_fr1217_a_merge_keeps_the_certificate_set_by_hand(pool, fn):  # noqa: F811
    from db.repositories.dwellings import _merge_dwellings
    older, newer = IDS[:2]
    for listing in (older, newer):
        await _scraped(pool, listing, "ITEST-M-ROMANS", building="Itest Circuit Road")
    await _own_certificate(fn, older, "itest-own-1")
    await _own_certificate(fn, newer, "itest-own-2")
    ids = [await fn.fetchval("SELECT dwelling_id FROM listings WHERE listing_id = $1", x) for x in (older, newer)]
    await fn.execute("UPDATE dwellings SET epc_by_hand = true WHERE id = $1", ids[1])
    await _merge_dwellings(fn, *ids)
    kept = await fn.fetchrow("SELECT epc_certificate_id, epc_by_hand FROM dwellings WHERE id = $1", ids[0])
    assert (kept["epc_certificate_id"], kept["epc_by_hand"]) == ("itest-own-2", True)


OWN = {      # a postcode's certificates as a search gives them, and what reading each in full finds
    "itest-own-old": ("12 Itest Circuit Road", date(2012, 1, 1), 95),
    "itest-own-new": ("12, Itest Circuit Road", date(2024, 1, 1), 88),     # the same house since: its own
    "itest-own-flat": ("Flat 1, 12 Itest Circuit Road", date(2025, 1, 1), 40),
    "itest-own-14": ("14 Itest Circuit Road", date(2025, 1, 1), 90),
}


class _OwnClient:
    def __init__(self, asked):
        self.asked = asked

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def certificates(self, postcode):
        self.asked.append(postcode)
        return [Certificate(n, postcode, address, None, None, None, None, lodged)
                for n, (address, lodged, _) in OWN.items()] if postcode == "ZY8 9BA" else []

    async def details(self, certificate_id):
        self.asked.append(certificate_id)
        return details_of({"total_floor_area": OWN[certificate_id][2], "built_form": "Semi-Detached",
                           "property_type": "House"})


async def test_fr1217_a_house_with_a_number_is_matched_to_its_own_certificate(pool, capsys, monkeypatch):  # noqa: F811
    me, unnumbered = IDS[:2]
    await _scraped(pool, me, "ITEST-M-ROMANS", building="Itest Circuit Road")
    await _scraped(pool, unnumbered, "ITEST-M-DAVIS", building="Itest Other Road")
    for listing, paon, postcode in [(me, "12", "ZY8 9BA"), (unnumbered, None, "ZY8 9BB")]:
        await pool.execute("""UPDATE dwellings SET paon = $2, street = 'Itest Circuit Road', postcode = $3
                              WHERE id = (SELECT dwelling_id FROM listings WHERE listing_id = $1)""",
                           listing, paon, postcode)
    asked = []
    epc = EpcRepository(pool)
    try:
        # Its postcode searched, its latest certificate read in full: not the older one, a flat's or the next door's.
        assert await cli._house_certificates(epc, _OwnClient(asked), None, cli._Failures()) == (1, 1, 1)
        assert asked == ["ZY8 9BA", "itest-own-new"]
        house = await epc.house_certificate(me)
        assert (house["certificate_id"], float(house["floor_m2"]), house["epc_by_hand"]) == \
            ("itest-own-new", 88.0, False)
        assert (await epc.house_certificate(unnumbered))["certificate_id"] is None
        # Searched and read, nothing is asked again.
        assert await cli._house_certificates(epc, _OwnClient(asked), None, cli._Failures()) == (1, 1, 0)
        assert len(asked) == 2

        # Set by hand, a match leaves it alone; none says it has none; auto leaves it to the next match.
        monkeypatch.setattr(cli, "epc_client", lambda: _OwnClient(asked))
        assert await cli.house_certificate_cmd(epc, me, "itest-own-old") == 0
        assert "is valued at its certificate itest-own-old, 95.0 m², lodged 01 Jan 2012, 12 Itest Circuit Road " \
               "(was itest-own-new)" in capsys.readouterr().out
        assert asked[-1] == "itest-own-old"     # stored already: read, not searched
        assert await cli._house_certificates(epc, _OwnClient(asked), None, cli._Failures()) == (0, 0, 0)
        await cli.house_certificate_cmd(epc, me, None)
        assert "itest-own-old, 95.0 m², lodged 01 Jan 2012 (set by hand)" in capsys.readouterr().out
        await cli.house_certificate_cmd(epc, me, "none")
        assert (await epc.house_certificate(me))["certificate_id"] is None
        await cli.house_certificate_cmd(epc, me, "auto")
        assert await cli._house_certificates(epc, _OwnClient(asked), None, cli._Failures()) == (1, 1, 0)
        assert (await epc.house_certificate(me))["certificate_id"] == "itest-own-new"

        # A number its postcode does not hold, or a listing not stored, is refused.
        with pytest.raises(cli.UsageError, match="itest-nowhere is not among the certificates of ZY8 9BA"):
            await cli.house_certificate_cmd(epc, me, "itest-nowhere")
        with pytest.raises(cli.UsageError, match="No listing 99999999 is stored"):
            await cli.house_certificate_cmd(epc, "99999999", "itest-own-new")
    finally:
        await pool.execute("UPDATE dwellings SET epc_certificate_id = NULL WHERE epc_certificate_id LIKE 'itest-own-%'")
        await pool.execute("DELETE FROM epc_certificates WHERE certificate_id LIKE 'itest-own-%'")
        await pool.execute("DELETE FROM epc_postcodes WHERE postcode LIKE 'ZY8 %'")


FORMS = {    # what reading each sale's certificate in full finds
    "itest-type-1": ("Mid-Terrace", 90), "itest-type-2": ("Semi-Detached", 92), "itest-type-3": ("End-Terrace", 95),
}


class _FormClient:
    def __init__(self, asked):
        self.asked = asked

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def details(self, certificate_id):
        self.asked.append(certificate_id)
        form, m2 = FORMS[certificate_id]
        return details_of({"total_floor_area": m2, "built_form": form, "property_type": "House"})


async def test_fr1218_a_sale_s_type_is_checked_against_its_certificate(pool, fn, capsys, monkeypatch):  # noqa: F811
    me = await _semi(pool, fn)                  # valued from semis at 1 to 4 Itest Road, 90 to 98 m²
    for n, (_, m2) in enumerate(FORMS.values(), start=1):      # sized before Alembic 065: no certificate kept
        await fn.execute(
            """INSERT INTO epc_certificates (certificate_id, postcode, address1, floor_m2, lodged_on, details_at)
               VALUES ($1, 'ZZ9 9AA', $2, $3, '2024-05-01', now())""", f"itest-type-{n}", f"{n} Itest Road", m2)
        await fn.execute("UPDATE sold_prices SET epc_lodged_on = '2024-05-01' WHERE paon = $1 AND street = 'ITEST ROAD'",
                         str(n))
    asked, epc = [], EpcRepository(fn)
    monkeypatch.setattr(cli, "epc_client", lambda: _FormClient(asked))
    before = await fn.fetchrow("SELECT * FROM estimate_price($1)", me)
    changed = await fn.fetchval("SELECT max(updated_at) FROM sold_prices")

    # The certificate each was sized by is found, and at most --limit read; the next run reads the rest.
    await cli.check_types(epc, me, limit=2)
    out = capsys.readouterr().out
    assert "3 sales linked to the certificate" in out and "2 certificates read for their form, 1 still to read" in out
    await cli.check_types(epc, me)
    out = capsys.readouterr().out
    assert sorted(asked) == sorted(FORMS)
    assert f"3 sales {me} is valued from checked against their certificates: 2 disagree (67%)" in out
    assert "1 registered semi-detached, mid-terrace by the certificate" in out
    assert "1 registered semi-detached, end-terrace by the certificate" in out
    assert "£380,000  1 ITEST ROAD, ZZ9 9AA" in out and "3 ITEST ROAD" not in out     # only a mid-terrace is listed
    assert await fn.fetchval("SELECT max(updated_at) FROM sold_prices") == changed    # no postcode searched again

    # Flagged, and nothing changed: show marks both, the estimate is as it was.
    assert (await fn.fetchrow("SELECT * FROM estimate_price($1)", me))["estimate"] == before["estimate"]
    await cli.show(fn, me)
    out = capsys.readouterr().out
    assert "1 ITEST ROAD, ZZ9 9AA (mid-terrace by its certificate)" in out
    assert "3 ITEST ROAD, ZZ9 9AA (end-terrace by its certificate)" in out
    assert "2 ITEST ROAD, ZZ9 9AA\n" in out

    # Asked, the mid-terrace is no comparable of a semi, but one of a terraced house; the end of terrace stays.
    async def numbers(kind, on):
        rows = await fn.fetch("SELECT address FROM sold_comps($1, 1.0, 0.15, p_type => $2, p_certificate_type => $3)",
                              me, kind, on)
        return sorted(r["address"].split()[0] for r in rows)
    assert (await numbers("S", False), await numbers("S", True)) == (["1", "2", "3", "4"], ["2", "3", "4"])
    assert (await numbers("T", False), await numbers("T", True)) == (["20"], ["1", "20"])
    typed = await fn.fetchrow("SELECT * FROM estimate_price($1, p_certificate_type => true)", me)
    assert (before["sold_comps"], typed["sold_comps"]) == (4, 3)
    await cli.show(fn, me, certificate_type=True)
    assert "1 ITEST ROAD" not in capsys.readouterr().out


@pytest.mark.parametrize("form, kind, words", [
    ("Mid-Terrace", "T", "mid-terrace"), ("Enclosed Mid-Terrace", "T", "mid-terrace"), ("4", "T", "mid-terrace"),
    ("End-Terrace", "T", "end-terrace"), ("Enclosed End-Terrace", "T", "end-terrace"), ("3", "T", "end-terrace"),
    ("Semi-Detached", "S", "semi-detached"), ("Mid-Terrace", "F", "flat"), ("NO DATA!", None, None),
])
async def test_fr1218_a_certificate_s_form_in_words(fn, form, kind, words):  # noqa: F811
    assert await fn.fetchval("SELECT certificate_form($1, $2)", form, kind) == words


GARAGE = '[{"kind": "living", "name": "Lounge"}, {"kind": "garage", "name": "Garage"}]'


async def _plan_of(conn, listing_id, *, rooms=GARAGE, graph=None, out=False, printed=None, sqft=1062):
    """The listing's plan: its rooms, room graph, and whether its total leaves the garage out."""
    await conn.execute("""UPDATE listing_floorplans SET rooms = $2::jsonb, room_graph = $3::jsonb, area_sqft = $6,
                                 area_excludes_garage = $4, area_garage_sqft = $5
                          WHERE listing_id = $1""", listing_id, rooms, graph, out, printed, sqft)


async def test_fr1219_a_garage_the_plan_gives_no_size_for_comes_off_the_area(pool, fn, capsys):  # noqa: F811
    me = await _semi(pool, fn)
    assert await fn.fetchval("SELECT garage_to_take_off($1)", me) is None       # no garage on its plan
    await _plan_of(fn, me)                                     # 1,062 sq ft (98.7 m²), its garage unsized
    stored = await fn.fetchval("SELECT living_sqft FROM v_plan_sizes WHERE listing_id = $1", me)
    found = await fn.fetchrow("SELECT * FROM estimate_price($1)", me)
    assert (found["area_from"], found["garage_m2"], float(found["area_m2"])) == \
        ("plan less garage", Decimal("12.5"), pytest.approx(1062 / 10.764 - 12.5, abs=0.06))
    # Valued from the sales of that size, as sold_comps lists them; left in when asked; the total area keeps it.
    comps = await fn.fetch("SELECT address FROM sold_comps($1)", me)
    assert found["sold_comps"] == len(comps)
    left = await fn.fetchrow("SELECT * FROM estimate_price($1, p_typical_garage => false)", me)
    assert (left["area_from"], left["garage_m2"], float(left["area_m2"])) == ("plan", None, 98.7)
    assert left["estimate"] > found["estimate"]
    total = await fn.fetchrow("SELECT * FROM estimate_price($1, p_living => false)", me)
    assert (total["area_from"], float(total["area_m2"])) == ("plan", 98.7)
    # The stored living area, which listings are matched by, stays.
    assert stored == 1062 == await fn.fetchval("SELECT living_sqft FROM v_plan_sizes WHERE listing_id = $1", me)

    await cli.show(fn, me)
    out = capsys.readouterr().out
    assert "of 86.2 m² (its plan less a typical garage, as the plan gives its garage no size: approximate)" in out
    # Its own certificate's area comes first.
    await _own_certificate(fn, me)
    own = await fn.fetchrow("SELECT * FROM estimate_price($1)", me)
    assert (own["area_from"], own["garage_m2"]) == ("own certificate", None)


@pytest.mark.parametrize("plan, off", [
    (dict(rooms='[{"kind": "garage", "size_m": [5.0, 2.5]}]'), False),                        # taken off already
    (dict(printed=150), False),
    (dict(out=True), False),                                                                  # the total leaves it out
    (dict(rooms='[{"kind": "garage", "name": "Garage Conversion"}]'), False),
    (dict(sqft=500), False),                                                                  # over a quarter of it
    (dict(rooms="[]", graph='{"floors": [{"rooms": ["Integral Garage", "Hall"]}]}'), True),   # only the graph saw it
    (dict(rooms="[]", graph='{"floors": [{"rooms": ["Former Garage"]}]}'), False),
    (dict(rooms="[]", graph='{"is_floorplan": false}'), False),
])
async def test_fr1219_which_garages_come_off(pool, fn, plan, off):  # noqa: F811
    me = await _semi(pool, fn)
    await _plan_of(fn, me, **plan)
    assert (await fn.fetchval("SELECT garage_to_take_off($1)", me) is not None) is off


async def test_fr1219_the_typical_garage_is_the_plans_median(pool, fn):  # noqa: F811
    me = await _semi(pool, fn)
    assert await fn.fetchval("SELECT typical_garage_m2()") == Decimal("12.5")    # none sized yet
    await fn.execute(
        """INSERT INTO listing_floorplans (listing_id, image_key, source_url, area_sqft, area_source, rooms,
                                           area_excludes_garage)
           SELECT $1, 'itest-garage-' || n, 'https://media/itest', 1000, 'TOTAL',
                  jsonb_build_array(jsonb_build_object('kind', 'garage', 'size_m',
                      jsonb_build_array(CASE WHEN n > 20 THEN 1 ELSE 5 END, 3))), false
           FROM generate_series(1, 25) n""", me)                                 # 20 of 15 m², 5 misread at 3 m²
    assert await fn.fetchval("SELECT typical_garage_m2()") == 15


OFFICE = '[{"kind": "living", "name": "Living Room", "size_m": [3.43, 2.95]}, ' \
         '{"kind": "study", "name": "Office", "size_m": [2.41, 3.99]}]'
APART = '{"floors": [{"floor": "ground", "rooms": ["Living Room", "Kitchen"]}, ' \
        '{"floor": "ground (Building 2)", "rooms": ["Office"]}]}'


async def test_fr1221_a_garden_office_comes_off_the_area(pool, fn, capsys):  # noqa: F811
    me = await _semi(pool, fn)
    await _plan_of(fn, me, rooms=OFFICE, graph=APART)
    found = await fn.fetchrow("SELECT * FROM estimate_price($1)", me)
    assert (found["area_from"], found["outbuilding_m2"], found["garage_m2"]) == \
        ("plan less outbuilding", Decimal("9.6"), None)
    assert float(found["area_m2"]) == pytest.approx(1062 / 10.764 - 9.6, abs=0.06)
    assert found["sold_comps"] == len(await fn.fetch("SELECT 1 FROM sold_comps($1)", me))
    total = await fn.fetchrow("SELECT * FROM estimate_price($1, p_living => false)", me)
    assert (total["area_from"], total["outbuilding_m2"], float(total["area_m2"])) == ("plan", None, 98.7)
    await cli.show(fn, me)
    out = capsys.readouterr().out
    assert "of 89.1 m² (its plan less the building apart from the house)" in out
    assert "Left out of its area: 9.6 m² in a building apart from the house" in out
    # With a garage of no size as well, both come off.
    await _plan_of(fn, me, rooms=OFFICE[:-1] + ', {"kind": "garage", "name": "Garage"}]', graph=APART)
    both = await fn.fetchrow("SELECT * FROM estimate_price($1)", me)
    assert (both["area_from"], both["garage_m2"], both["outbuilding_m2"]) == \
        ("plan less garage", Decimal("12.5"), Decimal("9.6"))
    assert float(both["area_m2"]) == pytest.approx(1062 / 10.764 - 9.6 - 12.5, abs=0.06)


def _floors(*floors):
    return json.dumps({"floors": [{"floor": name, "rooms": rooms} for name, *rooms in floors]})


@pytest.mark.parametrize("plan, m2", [
    (dict(rooms=OFFICE, graph=_floors(("outbuilding", "Office (outbuilding)"))), "9.6"),
    (dict(rooms=OFFICE, graph=_floors(("ground", "Living Room", "Office"))), None),               # in the house
    (dict(rooms=OFFICE, graph=_floors(("first", "Office"), ("outbuilding", "Office (garden)"))), None),   # which?
    (dict(rooms=OFFICE), None),                                                                   # no graph to say
    (dict(rooms='[{"kind": "study", "name": "Garden Office", "size_m": [3, 4]}]'), "12.0"),
    (dict(rooms='[{"kind": "store", "name": "Store", "size_m": [2, 2]}]', graph=_floors(("outbuilding", "Store"))), None),
    (dict(rooms='[{"kind": "garage", "name": "Garage", "size_m": [5, 2.5]}]', graph=_floors(("outbuilding", "Garage"))),
     None),                                                                                       # off already
    (dict(rooms='[{"kind": "living", "name": "Garden Room", "size_m": [4, 3]}]', graph=_floors(("ground", "Garden Room"))),
     None),
    (dict(rooms=OFFICE, graph=APART, sqft=250), None),                                            # over 40% of it
    (dict(rooms='[]', graph='{"is_floorplan": false}'), None),
])
async def test_fr1221_which_buildings_come_off(pool, fn, plan, m2):  # noqa: F811
    me = await _semi(pool, fn)
    await _plan_of(fn, me, **plan)
    assert await fn.fetchval("SELECT outbuilding_m2($1)", me) == (Decimal(m2) if m2 else None)


UNSIZED = '[{"kind": "living", "name": "Living Room", "size_m": [3.43, 2.95]}, ' \
          '{"kind": "study", "name": "Office", "size_m": null}]'


def _apart(*rooms, **graph):
    return json.dumps({**json.loads(APART), **graph, "apart": [{"room": r, "size": "", "size_m": m} for r, m in rooms]})


@pytest.mark.parametrize("plan, m2", [
    (dict(rooms=UNSIZED, graph=APART), None),                                                     # size not read
    (dict(rooms=UNSIZED, graph=_apart(("Office", [2.41, 3.99]))), "9.6"),                          # by the model
    (dict(rooms=OFFICE, graph=_apart(("Office", [2.41, 3.99]))), "9.6"),                           # once, not twice
    (dict(rooms=OFFICE, graph=_apart(("Office", None))), "9.6"),                                   # OCR's then
    (dict(rooms=UNSIZED, graph=_apart(("Office", [2.41, 3.99]), ("Garage", [5, 2.5]))), "9.6"),    # garage off already
    (dict(rooms=UNSIZED, graph=_apart(("Studio", [3, 3]), ("Shower", [1, 2]), floors=[])), "11.0"),
])
async def test_fr1221_the_size_the_model_read_comes_first(pool, fn, plan, m2):  # noqa: F811
    me = await _semi(pool, fn)
    await _plan_of(fn, me, **plan)
    assert await fn.fetchval("SELECT outbuilding_m2($1)", me) == (Decimal(m2) if m2 else None)


BIG = '[{"kind": "living", "name": "Living Room", "size_m": [10, 6]}, {"kind": "bedroom", "name": "Bedroom", ' \
      '"size_m": [6, 5]}, {"kind": "study", "name": "Office", "size_m": [2.41, 3.99]}]'           # 90 m² of its 98.7


@pytest.mark.parametrize("plan, m2", [
    (dict(rooms=OFFICE, graph=_apart(("Office", [2.41, 3.99]), apart_counted="no")), None),
    (dict(rooms=OFFICE, graph=_apart(("Office", [2.41, 3.99]), apart_counted="yes")), "9.6"),
    (dict(rooms=BIG, graph=_apart(("Office", [2.41, 3.99]), apart_counted="not stated")), None),   # under its rooms
    (dict(rooms=BIG, graph=_apart(("Office", [2.41, 3.99]), apart_counted="yes")), "9.6"),          # the plan says
])
async def test_fr1221_a_total_that_does_not_count_it_keeps_its_area(pool, fn, plan, m2):  # noqa: F811
    me = await _semi(pool, fn)
    await _plan_of(fn, me, **plan)
    assert await fn.fetchval("SELECT outbuilding_m2($1)", me) == (Decimal(m2) if m2 else None)


@pytest.mark.parametrize("certificate, m2", [(98, None), (90, "9.6")])
async def test_fr1221_its_own_certificate_says_whether_the_total_counts_it(pool, fn, certificate, m2):  # noqa: F811
    me = await _semi(pool, fn)
    await _plan_of(fn, me, rooms=OFFICE, graph=APART)
    await fn.execute("""INSERT INTO epc_certificates (certificate_id, postcode, address1, floor_m2, lodged_on, details_at)
                        VALUES ('itest-apart', 'ZZ9 9ZZ', '1 Itest Road', $1, '2020-01-01', now())""", certificate)
    await fn.execute("""UPDATE dwellings SET epc_certificate_id = 'itest-apart'
                        WHERE id = (SELECT dwelling_id FROM listings WHERE listing_id = $1)""", me)
    assert await fn.fetchval("SELECT outbuilding_m2($1)", me) == (Decimal(m2) if m2 else None)


async def test_fr1221_a_plan_of_the_house_alone_has_nothing_to_take_off(pool, fn):  # noqa: F811
    """A set of plans: both buildings, the house, each floor, the other building. Its settled size is the house's."""
    me = await _semi(pool, fn)
    await _plan_of(fn, me, rooms=OFFICE, graph=_apart(("Office", [2.41, 3.99]), ("Garage", [5, 2.5])))
    for key, sqft in (("house", 850), ("ground", 430), ("first", 420), ("other", 212)):
        await fn.execute("""INSERT INTO listing_floorplans (listing_id, image_key, source_url, area_sqft, area_source, rooms,
                                                            area_excludes_garage)
                            VALUES ($1, 'itest/' || $2, 'https://example.com', $3, 'TOTAL', '[]', false)""", me, key, sqft)
    assert await fn.fetchval("SELECT size_sqft FROM v_plan_sizes WHERE listing_id = $1", me) == 850
    assert await fn.fetchval("SELECT outbuilding_m2($1)", me) is None
    assert await fn.fetchval("SELECT garage_to_take_off($1)", me) is None


@pytest.mark.parametrize("graph, garage", [
    (_apart(("Garage / Office", [3.48, 2.47]), floors=[{"floor": "Building 2", "rooms": ["Garage / Office"]}]), "8.6"),
    (_apart(("Garage / Office", None), floors=[{"floor": "Building 2", "rooms": ["Garage / Office"]}]), "12.5"),
    (_apart(("Garage / Office", [3.48, 2.47]), floors=[{"floor": "Building 2", "rooms": ["Garage / Office"]}],
            apart_counted="no"), None),
])
async def test_fr1219_a_garage_apart_comes_off_once_at_its_own_size(pool, fn, graph, garage):  # noqa: F811
    me = await _semi(pool, fn)
    await _plan_of(fn, me, graph=graph,
                   rooms='[{"kind": "study", "name": "Garage / Office", "size_m": [3.48, 2.47]}]' if garage == "8.6" else "[]")
    assert await fn.fetchval("SELECT garage_to_take_off($1)", me) == (Decimal(garage) if garage else None)
    assert await fn.fetchval("SELECT outbuilding_m2($1)", me) is None


async def test_fr1221_a_total_that_leaves_its_parts_out_keeps_its_area(pool, fn):  # noqa: F811
    me = await _semi(pool, fn)
    await _plan_of(fn, me, rooms=OFFICE, graph=APART)
    await fn.execute("UPDATE listing_floorplans SET area_with_parts_sqft = 1165 WHERE listing_id = $1", me)
    assert await fn.fetchval("SELECT outbuilding_m2($1)", me) is None


@pytest.mark.parametrize("text, flat", [
    ("A beautifully presented and spacious top-floor apartment, offering generous accommodation", True),
    ("Key featuresSpacious Top-Floor ApartmentTwo Double Bedrooms", True),
    ("This fantastic apartment offers well-proportioned accommodation throughout", True),
    ("A ground floor flat with its own garden", True),
    ("this two double bedroom maisonette is offered", True),
    ("this well presented, first floor two bedroom flat", True),
    ("A Victorian house converted into two flats: a ground floor flat and a first floor flat", False),
    ("Arranged as two self contained flats, the ground floor flat let", False),
    ("This semi-detached home has a flat roof extension", False),
    ("This property has a flat lawn and is near the apartments", False),
    ("This flat fronted Victorian cottage", False),
    ("A house with a first floor landing, near new apartment blocks", False),
    ("A ground floor WC and a flat garden", False),
    (None, False),
])
async def test_fr1222_a_description_that_is_a_flat_s(fn, text, flat):  # noqa: F811
    assert await fn.fetchval("SELECT described_as_flat($1)", text) is flat


async def test_fr1222_a_flat_listed_as_a_house_is_not_valued_as_one(pool, fn, capsys):  # noqa: F811
    me = await _semi(pool, fn)
    assert await fn.fetchval("SELECT sale_type FROM offer_price($1)", me) == "S"
    await fn.execute("UPDATE listing_snapshots SET description = 'A spacious top-floor apartment' WHERE listing_id = $1", me)
    found = await fn.fetchrow("SELECT * FROM estimate_price($1)", me)
    assert (found["sale_type"], found["sale_type_from"]) == ("F", "described as a flat")
    assert found["basis"] == "asking"                          # no flat sold near it
    assert await fn.fetchval("SELECT sale_type FROM offer_price($1)", me) == "F"
    await cli.show(fn, me)
    assert "Listed as a house, and its description is a flat's" in capsys.readouterr().out
    # The type set on the house by hand comes first.
    await fn.execute("""UPDATE dwellings SET sale_type = 'S'
                        WHERE id = (SELECT dwelling_id FROM listings WHERE listing_id = $1)""", me)
    assert await fn.fetchval("SELECT sale_type FROM estimate_price($1)", me) == "S"


async def test_fr310_show_says_when_a_house_is_for_sale_by_auction(pool, fn, capsys):  # noqa: F811
    me = await _semi(pool, fn)
    await cli.show(fn, me)
    assert "auction" not in capsys.readouterr().out
    await fn.execute("UPDATE listing_snapshots SET is_auction = true WHERE listing_id = $1", me)
    await cli.show(fn, me)
    assert "For sale by auction: its asking price is a guide" in capsys.readouterr().out


async def _built(conn, paon, year, cid=None, *, asked=True):
    """Give the sale of this number on Itest Road a certificate saying when it was built (None: not saying)."""
    cid = cid or f"itest-age-{paon}"
    await conn.execute(
        """INSERT INTO epc_certificates (certificate_id, postcode, address1, floor_m2, lodged_on, details_at,
                                         form_read_at, built_year, age_read_at)
           VALUES ($1, 'ZZ9 9AA', $2, 90, '2024-05-01', now(), now(), $3::smallint,
                   CASE WHEN $4::boolean THEN now() END)""", cid, f"{paon} Itest Road", year, asked)
    await conn.execute("""UPDATE sold_prices SET epc_certificate_id = $1, epc_lodged_on = '2024-05-01'
                          WHERE paon = $2 AND street = 'ITEST ROAD'""", cid, paon)


async def _among_victorians(pool, fn):  # noqa: F811
    """A semi of 92.9 m² among ten Victorian ones sold at £4,000 a m² and three of a 2010 development at £5,000."""
    me = IDS[0]
    await _scraped(pool, me, "ITEST-M-ROMANS", building="Itest Circuit Road", price=420000)
    await _plans(pool, me, 1000)
    await _type(fn, me, "Semi-detached house")
    for n in range(1, 14):
        modern = n > 10
        await _sale(fn, 450000 if modern else 360000, 90, paon=str(n), km=0.3)
        await _built(fn, str(n), (2009 if n < 13 else 2012) if modern else 1890)
    return me


async def test_fr1220_a_house_is_valued_by_the_sales_near_its_age(pool, fn, capsys):  # noqa: F811
    me = await _among_victorians(pool, fn)
    plain = await fn.fetchrow("SELECT * FROM estimate_price($1)", me)
    assert (plain["median_price_per_m2"], plain["built_year"], plain["built_from"]) == (4000, None, None)
    # Its own age not known: asking for it changes nothing.
    assert (await fn.fetchrow("SELECT * FROM estimate_price($1, p_age_scale => 25)", me))["estimate"] == plain["estimate"]

    aged = await fn.fetchrow("SELECT * FROM estimate_price($1, p_age_scale => 25, p_built_year => 2010)", me)
    assert (aged["median_price_per_m2"], aged["built_year"], aged["built_from"]) == (5000, 2010, "given")
    assert (aged["sold_comps"], aged["radius_km"]) == (plain["sold_comps"], plain["radius_km"])    # the search stays
    old = await fn.fetchrow("SELECT * FROM estimate_price($1, p_age_scale => 25, p_built_year => 1850)", me)
    assert old["median_price_per_m2"] == 4000                       # before 1900 is one age

    comps = await fn.fetch("SELECT * FROM sold_comps($1, p_age_scale => 25, p_built_year => 2009)", me)
    weights = {c["address"].split()[0]: float(c["weight"]) for c in comps}
    base = 1 / 1.3
    assert weights["11"] == pytest.approx(base, abs=1e-3)
    assert weights["13"] == pytest.approx(base * 2.718281828 ** (-3 / 25), abs=1e-3)
    assert weights["1"] == pytest.approx(base * 2.718281828 ** (-119 / 25), abs=1e-3)
    assert {c["built_year"] for c in comps} == {1890, 2009, 2012}

    # Without it show still says how few of its sales are of its age, and what those fetched.
    await fn.execute("UPDATE listing_snapshots SET description = 'Built in 2010, this home' WHERE listing_id = $1", me)
    await cli.show(fn, me)
    out = capsys.readouterr().out
    assert ("Built about 2010 (its description): 3 of the 13 sales whose age is known are of houses built within "
            "20 years of it, at a median £5,000/m²") in out
    assert " <1900 " in out and "at £4,000/m²" in out
    await cli.show(fn, me, age_scale=25)
    assert "at £5,000/m²" in capsys.readouterr().out


async def test_fr1220_a_sale_of_unknown_age_counts_as_one_50_years_apart(pool, fn):  # noqa: F811
    me = await _among_victorians(pool, fn)
    await fn.execute("UPDATE epc_certificates SET built_year = NULL WHERE certificate_id = 'itest-age-1'")
    await fn.execute("UPDATE epc_certificates SET built_year = NULL WHERE certificate_id = 'itest-age-2'")
    await fn.execute("UPDATE sold_prices SET new_build = true WHERE paon = '2' AND street = 'ITEST ROAD'")
    comps = {c["address"].split()[0]: c for c in await fn.fetch(
        "SELECT * FROM sold_comps($1, p_age_scale => 25, p_built_year => 2009)", me)}
    assert comps["1"]["built_year"] is None
    assert float(comps["1"]["weight"]) == pytest.approx(2.718281828 ** -2 / 1.3, abs=1e-3)
    assert comps["2"]["built_year"] >= 2024                         # a new build was built as it sold


@pytest.mark.parametrize("text, year", [
    ("Built in 2010, this mid-terrace home", 2010), ("The house was constructed circa 1965 and", 1965),
    ("owned by the same family since it was built in 1963", 1963), ("A 1930s semi-detached house", 1935),
    ("this 1930's bay-fronted semi", 1935), ("A Victorian terrace house in town", 1890),
    ("a charming Edwardian family home", 1905), ("a well presented VICTORIAN mid-terrace property", 1890),
    # not when the house was built
    ("with an extension built in 2015", None), ("The garage was built in 2001", None),
    ("a Victorian style fireplace in the house", None), ("a 1930s style house", None),
    ("a modern three bedroom home", None), ("offers built-in 2 wardrobes", None), ("built to a high standard", None),
    ("close to the Victorian park", None), (None, None),
])
async def test_fr1220_the_year_a_description_gives(fn, text, year):  # noqa: F811
    assert await fn.fetchval("SELECT built_from_description($1)", text) == year


async def test_fr1220_what_says_when_a_house_was_built(pool, fn):  # noqa: F811
    me = await _semi(pool, fn)

    async def built():
        row = await fn.fetchrow("SELECT * FROM house_built($1)", me)
        return tuple(row) if row else None
    assert await built() is None
    await fn.execute("""UPDATE dwellings SET postcode = 'ZZ9 9AC'
                        WHERE id = (SELECT dwelling_id FROM listings WHERE listing_id = $1)""", me)
    for n, year in enumerate([2009, 2009], start=1):
        await _certificate(fn, n, f"{n} Itest Way", 90)
        await fn.execute("UPDATE epc_certificates SET built_year = $2 WHERE certificate_id = $1", f"itest-cert-{n}", year)
    assert await built() is None                                    # two certificates: too few
    await _certificate(fn, 3, "3 Itest Way", 90)
    await fn.execute("UPDATE epc_certificates SET built_year = 1890 WHERE certificate_id = 'itest-cert-3'")
    assert await built() == (2009, "postcode")                      # two of three agree
    await _certificate(fn, 4, "4 Itest Way", 90)
    await fn.execute("UPDATE epc_certificates SET built_year = 1890 WHERE certificate_id = 'itest-cert-4'")
    assert await built() is None                                    # half and half: a mixed postcode
    await fn.execute("UPDATE listing_snapshots SET description = 'A 1930s semi-detached house' WHERE listing_id = $1", me)
    assert await built() == (1935, "description")
    await _own_certificate(fn, me, m2=86)
    assert await built() == (1935, "description")                   # its certificate does not say
    await fn.execute("""UPDATE epc_certificates SET built_year = 1940 WHERE certificate_id =
                        (SELECT d.epc_certificate_id FROM dwellings d JOIN listings l ON l.dwelling_id = d.id
                         WHERE l.listing_id = $1)""", me)
    assert await built() == (1940, "own certificate")


class _OnePool:
    """The fn fixture's connection as a pool, for code that acquires one."""

    def __init__(self, conn):
        self._conn = conn

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def acquire(self):
        conn = self._conn

        class Held:
            async def __aenter__(self):
                return conn

            async def __aexit__(self, *exc):
                return False
        return Held()


async def test_fr1220_ages_asks_the_certificates_read_before(pool, fn, capsys, monkeypatch):  # noqa: F811
    me = await _semi(pool, fn)
    for paon in ("1", "2", "3"):
        await _built(fn, paon, None, asked=False)                   # read for their area and form, not their age
    asked = []

    class Client(_FormClient):
        async def certificates(self, postcode):
            self.asked.append(postcode)
            return [Certificate(f"itest-near-{n}", postcode, f"{n} Itest Way", None, None, None, None, date(2020, 1, n))
                    for n in range(1, 8)]

        async def details(self, certificate_id):
            self.asked.append(certificate_id)
            band = {"itest-age-1": "A", "itest-age-2": "NR"}.get(certificate_id, "K")
            return details_of({"total_floor_area": 90, "built_form": "2", "property_type": "0",
                               "sap_building_parts": [{"building_part_number": 1, "construction_age_band": band}]})
    monkeypatch.setattr(cli, "epc_client", lambda: Client(asked))
    epc = EpcRepository(_OnePool(fn))
    await cli.ages(epc, me, limit=2)
    assert "2 certificates asked when their house was built" in (out := capsys.readouterr().out)
    assert "1 of sales and houses still to ask: run again" in out
    await fn.execute("""UPDATE dwellings SET postcode = 'ZZ9 9AC'
                        WHERE id = (SELECT dwelling_id FROM listings WHERE listing_id = $1)""", me)
    await cli.ages(epc, me)
    # The third sale's, then five of the seven houses of its own postcode, nothing else saying when it was built.
    assert sorted(asked[:3]) == ["itest-age-1", "itest-age-2", "itest-age-3"]
    assert asked[3:] == ["ZZ9 9AC", *(f"itest-near-{n}" for n in (7, 6, 5, 4, 3))]
    assert "6 certificates asked when their house was built, 6 say" in capsys.readouterr().out
    years = {r["paon"]: r["built_year"] for r in await fn.fetch(
        """SELECT s.paon, c.built_year FROM sold_prices s JOIN epc_certificates c
           ON c.certificate_id = s.epc_certificate_id WHERE s.street = 'ITEST ROAD'""")}
    assert years == {"1": 1890, "2": None, "3": 2009}
    assert tuple(await fn.fetchrow("SELECT * FROM house_built($1)", me)) == (2009, "postcode")
    # One that does not say is not asked again.
    before = len(asked)
    await cli.ages(epc, me)
    assert len(asked) == before and "0 certificates asked" in capsys.readouterr().out


async def test_fr1220_the_backtest_measures_the_age(pool, fn, capsys):  # noqa: F811
    me = await _among_victorians(pool, fn)
    await _agreed(fn, me, 60, 460000)
    await _sale(fn, 455000, 90, street="ITEST CIRCUIT RD", paon="12", km=0.1, months=1)       # its own sale
    with pytest.raises(cli.UsageError, match="--own-age is for --age"):
        await cli.backtest(fn, own_age=True)
    await cli.backtest(fn, worst=0)
    assert "By when it was built" not in capsys.readouterr().out        # its sale's certificate not known
    await fn.execute("""INSERT INTO epc_certificates (certificate_id, postcode, address1, floor_m2, lodged_on, built_year)
                        VALUES ('itest-age-own', 'ZZ9 9AA', '12 Itest Circuit Road', 90, '2024-05-01', 2009)""")
    await fn.execute("""UPDATE sold_prices SET epc_certificate_id = 'itest-age-own'
                        WHERE street = 'ITEST CIRCUIT RD'""")
    await cli.backtest(fn, worst=0)
    out = capsys.readouterr().out
    assert "By when it was built: 1983 on 1 (error" in out and "Age known to the model" not in out
    await cli.backtest(fn, age_scale=25, own_age=True, worst=0)
    out = capsys.readouterr().out
    assert "Backtest age 25 own:" in out and "Age known to the model of 1 of 1 houses" in out
    rows = {r["variant"]: r for r in await fn.fetch("SELECT * FROM valuation_backtest WHERE listing_id = $1", me)}
    assert rows["current"]["estimate"] < 380000 < 450000 < rows["age 25 own"]["estimate"]
    assert (rows["age 25 own"]["built_year"], rows["age 25 own"]["built_from"]) == (2009, "given")
