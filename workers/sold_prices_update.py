"""
The weekly sold-prices update (FR-12.8): the scheduled task
sold_prices_update runs manage_sold_prices.py's update, areas, hpi and
calibrate in turn, and logs what each printed.

- update: the Land Registry's current monthly file, applied by
  transaction ID for the listings' postcode districts, then the new
  sales' coordinates and local authorities.
- areas: the new sales' floor areas from the EPC register: postcodes not
  searched, or searched before a sale was loaded, are searched (again),
  and the sales matched. Skipped, with a warning, without EPC_API_TOKEN.
- hpi: the latest House Price Index file for the sales' areas.
- calibrate: the backtest of the model as it is, with the new sales,
  storing its calibration as valuation.calibration when it holds
  (backtest --calibrate, FR-12.12): a factor that drifts with the market
  follows it. It needs db/estimate_price.sql loaded, and takes a minute
  or two.

The files come out monthly and a week is the schedule's interval, so a
month's files are applied within a week of coming out; applying a file
again changes nothing. A step that fails is logged and the next runs.
"""
import io
import logging
from contextlib import redirect_stdout
from typing import Any, Dict, Iterable, Optional

import asyncpg

from db.config import DB_CONFIG

logger = logging.getLogger(__name__)

TASK_TYPE = "sold_prices_update"
STEPS = ("update", "areas", "hpi", "calibrate")


async def _step(name: str, pool: asyncpg.Pool) -> int:
    import manage_sold_prices as cli
    from db.repositories.epc import EpcRepository
    from db.repositories.sold_prices import SoldPriceRepository
    repo = SoldPriceRepository(pool)
    if name == "update":
        return await cli.update(repo, None, None)
    if name == "areas":
        return await cli.areas(repo, EpcRepository(pool), None, None, None)
    if name == "hpi":
        return await cli.hpi(repo)
    if name == "calibrate":
        return await cli.backtest(pool, worst=0, calibrate=True)
    raise ValueError(f"Unknown sold_prices_update step: {name}")


async def run_sold_prices_update(steps: Optional[Iterable[str]] = None, pool: Optional[asyncpg.Pool] = None
                                 ) -> Dict[str, Any]:
    """Run the steps in turn. Returns {step: {"exit": code} or {"error":
    message}, "lines": what it printed}."""
    owns = pool is None
    pool = pool or await asyncpg.create_pool(**DB_CONFIG, min_size=1, max_size=2)
    results: Dict[str, Any] = {}
    try:
        for name in steps or STEPS:
            printed = io.StringIO()
            try:
                with redirect_stdout(printed):          # the CLI prints; the worker logs
                    results[name] = {"exit": await _step(name, pool)}
            except PermissionError as e:                # no EPC_API_TOKEN: the other steps still run
                logger.warning("Sold prices update step skipped", extra={"step": name, "error": str(e)})
                results[name] = {"skipped": str(e)}
            except Exception as e:                      # one step failing leaves the rest to run
                logger.exception("Sold prices update step failed", extra={"step": name})
                results[name] = {"error": str(e)}
            lines = [line for line in printed.getvalue().splitlines() if line.strip()]
            for line in lines:
                logger.info("Sold prices update", extra={"step": name, "line": line})
            results[name]["lines"] = lines
    finally:
        if owns:
            await pool.close()
    return results
