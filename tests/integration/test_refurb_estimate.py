"""
A house's refurbishment estimate (FR-11.4, FR-11.5) and offer_price taking
it (FR-11.7): AC-51 and AC-53, against the functions of
db/estimate_price.sql and the repository, which must give one answer.
"""
from pathlib import Path

import pytest

from db.repositories.viewings import ViewingRepository
from tests.integration.test_matching import IDS, _create_views, _scraped, pool  # noqa: F401  (pool is a fixture)
from tests.integration.test_viewings import db  # noqa: F401  (db is a fixture)

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.asyncio]

FUNCTIONS = Path(__file__).resolve().parents[2] / "db" / "estimate_price.sql"


@pytest.fixture
async def fn(db):  # noqa: F811
    """A connection that holds the views and db/estimate_price.sql's functions
    in a transaction rolled back after the test, as test_matching does with
    the views; the findings are added through the pool and seen here."""
    async with db.acquire() as conn:
        tx = conn.transaction()
        await tx.start()
        try:
            await _create_views(conn)                   # estimate_price reads properties_summary
            await conn.execute(FUNCTIONS.read_text(encoding="utf-8"))
            yield conn
        finally:
            await tx.rollback()


async def _findings(db, listing_id, *findings):  # noqa: F811
    repo = ViewingRepository(db)
    for f in findings:
        await repo.add_finding(listing_id, **f)


async def _both(db, fn, listing_id):  # noqa: F811
    """The estimate as the repository and as refurb_estimate() read it, which must agree."""
    mine = await ViewingRepository(db).estimate(listing_id)
    theirs = dict(await fn.fetchrow("SELECT low, high, findings, provisional, why FROM refurb_estimate($1)", listing_id))
    assert mine == theirs
    return mine


async def test_ac51_open_and_confirmed_findings_count_optional_and_dismissed_do_not(db, fn):  # noqa: F811
    a = IDS[0]
    await _scraped(db, a, "ITEST-M-ROMANS")
    await _findings(db, a,
                    dict(category="damp", severity="moderate", description="Damp patch", cost_low=1000, cost_high=2000),
                    dict(category="roof", severity="moderate", description="Worn felt", cost_low=3000, cost_high=5000,
                         status="confirmed"),
                    dict(category="layout", severity="cosmetic", description="Open up the kitchen", cost_low=500,
                         cost_high=800, optional=True),
                    dict(category="windows", severity="moderate", description="Blown units", cost_low=2000,
                         cost_high=4000, status="dismissed"))
    assert await _both(db, fn, a) == {"low": 4000, "high": 7000, "findings": 2, "provisional": False, "why": []}


async def test_an_estimate_is_provisional_while_a_finding_is_serious_waits_or_has_no_cost(db, fn):  # noqa: F811
    a = IDS[0]
    await _scraped(db, a, "ITEST-M-ROMANS")
    await _findings(db, a,
                    dict(category="cracks", severity="moderate", description="Hairline cracks", cost_low=500,
                         cost_high=1500, specialist="structural engineer"),
                    dict(category="roof", severity="serious", description="Flat roof at its end", cost_low=4000,
                         cost_high=6000),
                    dict(category="heating", severity="moderate", description="Old boiler"))
    estimate = await _both(db, fn, a)
    assert (estimate["low"], estimate["high"], estimate["findings"], estimate["provisional"]) == (4500, 7500, 3, True)
    assert estimate["why"] == ["structural engineer to look first: Hairline cracks", "serious: Flat roof at its end",
                               "no cost yet: Old boiler"]


async def test_a_house_with_no_findings_has_nothing_counted(db, fn):  # noqa: F811
    await _scraped(db, IDS[0], "ITEST-M-ROMANS")
    assert await _both(db, fn, IDS[0]) == {"low": 0, "high": 0, "findings": 0, "provisional": False, "why": []}


async def _offer(fn, listing_id, **args):
    named = "".join(f", {k} => ${i}" for i, k in enumerate(args, start=2))
    return dict(await fn.fetchrow(
        f"SELECT refurb_cost, refurb_from, refurb_provisional, max_offer "
        f"FROM offer_price($1, p_value => 400000{named})", listing_id, *args.values()))


async def test_ac53_offer_price_takes_the_estimate_unless_a_cost_is_passed(db, fn):  # noqa: F811
    a = IDS[0]
    await _scraped(db, a, "ITEST-M-ROMANS")
    await _findings(db, a,
                    dict(category="cracks", severity="moderate", description="Crack over the back door",
                         cost_low=5000, cost_high=10000, specialist="structural engineer"),
                    dict(category="roof", severity="moderate", description="Re-roof", cost_low=10000, cost_high=20000,
                         status="confirmed"))

    estimated = await _offer(fn, a)
    assert (float(estimated["refurb_cost"]), estimated["refurb_from"], estimated["refurb_provisional"]) == \
        (22500.0, "estimate", True)
    passed = await _offer(fn, a, p_refurb_cost=20000)
    assert (float(passed["refurb_cost"]), passed["refurb_from"], passed["refurb_provisional"]) == \
        (20000.0, "passed", False)
    assert passed["max_offer"] > estimated["max_offer"]

    high = await _offer(fn, a, p_refurb_high=True)
    assert (float(high["refurb_cost"]), high["refurb_from"]) == (30000.0, "estimate")
    none = await _offer(fn, a, p_needs_refurb=False)
    assert (float(none["refurb_cost"]), none["refurb_from"], none["refurb_provisional"]) == (0.0, "none", False)


async def test_offer_price_without_findings_counts_no_works(db, fn):  # noqa: F811
    await _scraped(db, IDS[0], "ITEST-M-ROMANS")
    offer = await _offer(fn, IDS[0])
    assert (float(offer["refurb_cost"]), offer["refurb_from"], offer["refurb_provisional"]) == (0.0, "none", False)
