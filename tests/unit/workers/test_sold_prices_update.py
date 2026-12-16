"""
The weekly sold-prices update (workers/sold_prices_update.py, FR-12.8):
update, areas, hpi and calibrate run in turn, what each prints is logged, a step
without the EPC token is skipped and one that fails leaves the rest to
run.
"""
import logging

import pytest

import manage_sold_prices as cli
from workers.sold_prices_update import STEPS, TASK_TYPE, run_sold_prices_update
from workers.task_handlers import TASK_HANDLERS

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@pytest.fixture
def steps(monkeypatch):
    ran = []

    async def update(repo, file, named):
        ran.append(("update", file, named))
        print("pp-monthly-update-new-version.csv: 90,000 rows read, 120 kept in RG30: 100 added")  # noqa: T201
        return 0

    async def areas(repo, epc, named, limit, files):
        ran.append(("areas", named, limit, files))
        raise PermissionError("EPC_API_TOKEN is not set")

    async def hpi(repo):
        ran.append(("hpi",))
        raise RuntimeError("the file could not be read")

    async def backtest(pool, worst, calibrate):
        ran.append(("backtest", worst, calibrate))
        print("  Stored valuation.calibration = 0.935")  # noqa: T201
        return 0

    for name, fake in (("update", update), ("areas", areas), ("hpi", hpi), ("backtest", backtest)):
        monkeypatch.setattr(cli, name, fake)
    return ran


async def test_fr128_each_step_runs_and_what_it_prints_is_logged(steps, caplog):
    caplog.set_level(logging.INFO, logger="workers.sold_prices_update")
    results = await run_sold_prices_update(pool=object())
    assert steps == [("update", None, None), ("areas", None, None, None), ("hpi",), ("backtest", 0, True)]
    assert results["update"] == {"exit": 0, "lines": [
        "pp-monthly-update-new-version.csv: 90,000 rows read, 120 kept in RG30: 100 added"]}
    assert results["areas"] == {"skipped": "EPC_API_TOKEN is not set", "lines": []}
    assert results["hpi"] == {"error": "the file could not be read", "lines": []}
    assert results["calibrate"] == {"exit": 0, "lines": ["  Stored valuation.calibration = 0.935"]}
    assert any(getattr(r, "line", "").startswith("pp-monthly") for r in caplog.records)


async def test_a_payload_picks_the_steps(steps):
    await run_sold_prices_update(["hpi"], pool=object())
    assert steps == [("hpi",)]


def test_the_task_type_has_a_handler():
    assert TASK_TYPE in TASK_HANDLERS and STEPS == ("update", "areas", "hpi", "calibrate")
