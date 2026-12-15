"""
estimate_price (db/estimate_price.sql) against the test database: a
house's area is the one its plans give it (v_plan_sizes, Alembic 047),
else the agent's size, and too few comparables within 1 km widen the
search, which the answer names.
"""
from pathlib import Path

import pytest

from db.repositories.floorplans import record
from tests.integration.test_matching import IDS, _create_views, _scraped, pool  # noqa: F401  (pool is a fixture)
from utils.floorplans import StoredPlan

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.asyncio]

FUNCTIONS = Path(__file__).resolve().parents[2] / "db" / "estimate_price.sql"
KM = 1 / 111.0          # degrees of latitude in a kilometre


@pytest.fixture
async def fn(pool):  # noqa: F811
    """A connection holding the views and the file's functions in a
    transaction rolled back after the test; the listings come through the
    pool and are seen here."""
    async with pool.acquire() as conn:
        tx = conn.transaction()
        await tx.start()
        try:
            await _create_views(conn)
            await conn.execute(FUNCTIONS.read_text(encoding="utf-8"))
            yield conn
        finally:
            await tx.rollback()
    await pool.execute("DELETE FROM listing_floorplans WHERE listing_id = ANY($1::text[])", IDS)


async def _plans(pool, listing_id, *totals):  # noqa: F811
    """Plans printing these totals, their rooms read (none named), so each
    plan's living area is its total."""
    async with pool.acquire() as conn:
        await record(conn, listing_id, [StoredPlan(f"floorplans/{listing_id}/{n}.png", f"https://media/{n}", None,
                                                   sqft, "TOTAL", []) for n, sqft in enumerate(totals)])


async def _street(pool):  # noqa: F811
    """The house (1,000 sq ft by its plan) and four others for sale: two
    within 1 km, by the agents' sizes, one of them drawn a floor per plan,
    which settles no size; two 1.5 km off, one by its plan."""
    me, near_agent, near_floors, far_plan, far_agent = IDS[:5]
    await _scraped(pool, me, "ITEST-M-ROMANS", building="Itest Circuit Road", price=340000)
    await _plans(pool, me, 1000)
    await _scraped(pool, near_agent, "ITEST-M-DAVIS", building="Itest North Road", lat=51.45 + 0.5 * KM,
                   price=300000, size=1000)
    await _scraped(pool, near_floors, "ITEST-M-DAVIS", building="Itest South Road", lat=51.45 - 0.5 * KM,
                   price=320000, size=1000)
    await _plans(pool, near_floors, 541, 459)                     # one floor each: the largest is not the house
    await _scraped(pool, far_plan, "ITEST-M-ROMANS", building="Itest Far Road", lat=51.45 + 1.5 * KM,
                   price=340000)
    await _plans(pool, far_plan, 1100)
    await _scraped(pool, far_agent, "ITEST-M-ROMANS", building="Itest Farther Road", lat=51.45 - 1.5 * KM,
                   price=380000, size=1200)
    return me


async def test_a_house_is_sized_by_its_plans_else_by_its_agent(pool, fn):  # noqa: F811
    me = await _street(pool)
    comps = await fn.fetch("SELECT listing_id, m2, area_from FROM neighbour_comps($1, 2.0, 0.25) ORDER BY listing_id",
                           me)
    assert [(c["listing_id"], float(c["m2"]), c["area_from"]) for c in comps] == [
        (IDS[1], 92.9, "agent"), (IDS[2], 92.9, "agent"), (IDS[3], 102.2, "plan"), (IDS[4], 111.5, "agent")]


async def test_too_few_comparables_within_1_km_widen_the_search(pool, fn):  # noqa: F811
    me = await _street(pool)
    found = await fn.fetchrow("SELECT * FROM estimate_price($1)", me)
    assert (found["comps"], found["radius_km"], found["size_tol"]) == (4, 2.0, 0.25)
    assert (float(found["area_m2"]), found["area_from"], float(found["living_m2"])) == (92.9, "plan", 92.9)
    assert found["estimate"] is not None

    # A search passed runs once, and too few give no estimate.
    once = await fn.fetchrow("SELECT * FROM estimate_price($1, 1.0)", me)
    assert (once["comps"], once["radius_km"], once["size_tol"], once["estimate"]) == (2, 1.0, 0.15, None)

    offer = await fn.fetchrow("SELECT comps, radius_km, size_tol, area_from, estimate FROM offer_price($1)", me)
    assert (offer["comps"], offer["radius_km"], offer["area_from"], offer["estimate"]) == \
        (4, 2.0, "plan", found["estimate"])


async def test_with_too_few_at_3_km_it_says_how_many_the_widest_search_found(pool, fn):  # noqa: F811
    me = await _street(pool)
    found = await fn.fetchrow("SELECT * FROM estimate_price($1, p_min_comps => 5)", me)
    assert (found["comps"], found["radius_km"], found["size_tol"], found["estimate"]) == (4, 3.0, 0.25, None)
