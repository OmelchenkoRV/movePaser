"""
Scraper V2 - Page Object Model Implementation
Clean separation of concerns using POM pattern

Usage:
    python -m scraper.run_v2_pom
"""
import asyncio
import logging

from playwright.async_api import async_playwright
from scraper.pages.search_results_page import SearchResultsPage
from scraper.pages.property_detail_page import PropertyDetailPage
from scraper.services.scraper_service import ScraperService
from scraper.services.property_state_service import PropertyStateService
from scraper.services.property_scrapes_service import PropertyScrapesService
from scraper.search_urls import get_enabled_urls
from db.database import DatabaseConnector
from db.repositories.search_areas import SearchAreaRepository
from db.config import DB_CONFIG
import asyncpg


logger = logging.getLogger(__name__)


async def run_phases(scraper, search_configs, max_properties=None, listing_ids=None):
    """Run Phase 1 (URL discovery) and Phase 2 (smart scrape).

    A targeted run (listing_ids given, FR-2.9) skips Phase 1 entirely and
    scrapes exactly those listings.
    """
    if listing_ids is not None:
        logger.info(
            "Targeted scrape: skipping Phase 1 discovery",
            extra={"listing_id_count": len(listing_ids)},
        )
        return await scraper.smart_scrape(max_properties=max_properties, listing_ids=listing_ids)

    # Phase 1: Discover URLs from all search URLs first
    total_discovered = 0
    for i, config in enumerate(search_configs, 1):
        try:
            discovered = await scraper.discover_urls(config["url"], search=config.get("name"))
            total_discovered += len(discovered)
            logger.info(
                "Phase 1 discovery complete for search",
                extra={
                    "search_index": i,
                    "search_total": len(search_configs),
                    "discovered_count": len(discovered),
                },
            )
        except Exception:
            logger.exception(
                "Phase 1 discovery failed for search",
                extra={"search_index": i},
            )

    logger.info(
        "Phase 1 total discovered",
        extra={"total_discovered": total_discovered},
    )

    # Phase 2: Smart scrape once against the full idle pool
    return await scraper.smart_scrape(max_properties=max_properties)


async def main(max_properties: int = None, listing_ids=None):
    """Main entry point - Page Object Model style

    Args:
        max_properties: Maximum properties to scrape per run (None = unlimited).
                        Use this to cap memory usage when running in constrained environments.
        listing_ids: Scrape exactly these listings and skip URL discovery
                     (a targeted scrape, FR-2.9). None runs the daily scrape.
    """
    # If called directly (not via run_postgres_worker), ensure logging is
    # configured so logger.info/error reach stdout/Loki. When invoked via
    # the task handler, run_postgres_worker.py has already set this up
    # and `logging.getLogger().handlers` is non-empty, so we skip.
    if not logging.getLogger().handlers:
        from utils.logging_config import setup_logging
        setup_logging()

    # Initialize database. Schema is owned by Alembic now (consolidated
    # baseline in alembic/versions/012); the worker just connects and
    # trusts the schema is already up-to-date. CI/CD runs
    # `alembic upgrade head` before the worker starts.
    db = DatabaseConnector()
    try:
        await db.connect(**DB_CONFIG)
        logger.info("Database connected")
    except Exception:
        logger.exception("Database connection failed")
        return

    # Initialize services
    pool = await asyncpg.create_pool(**DB_CONFIG)
    state_service = PropertyStateService(pool)
    scrapes_service = PropertyScrapesService(pool)
    logger.info("Services initialized")

    # FR-10.8: the enabled rows of search_areas, read once per run (a
    # targeted scrape does not use them).
    search_configs = [] if listing_ids is not None else get_enabled_urls(
        await SearchAreaRepository(pool).enabled())
    if listing_ids is None and not search_configs:
        logger.error("No enabled searches in search_areas")
        await pool.close()
        await db.disconnect()
        return

    logger.info(
        "Starting Rightmove scraper v2 (POM)",
        extra={"search_url_count": len(search_configs)},
    )
    for i, config in enumerate(search_configs, 1):
        logger.info(
            "Configured search URL",
            extra={
                "search_index": i,
                "search_description": config.get('description', 'No description'),
            },
        )

    # Initialize browser and page objects
    BROWSER_ARGS = [
        "--disable-dev-shm-usage",   # use /tmp instead of /dev/shm — critical in Docker
        "--disable-gpu",             # no GPU needed in headless mode
        "--no-sandbox",
        "--disable-extensions",
        "--disable-background-networking",
        "--disable-default-apps",
    ]

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True, args=BROWSER_ARGS)
        page = await browser.new_page()

        async def restart_browser():
            """Restart the browser and return fresh page objects."""
            nonlocal browser, page
            try:
                await browser.close()
            except Exception:
                pass
            browser = await p.chromium.launch(headless=True, args=BROWSER_ARGS)
            page = await browser.new_page()
            return SearchResultsPage(page), PropertyDetailPage(page)

        async def recycle_page():
            """Close and reopen the page to release accumulated memory."""
            nonlocal page
            try:
                await page.close()
            except Exception:
                pass
            page = await browser.new_page()
            return SearchResultsPage(page), PropertyDetailPage(page)

        def _make_scraper():
            return ScraperService(
                search_page=SearchResultsPage(page),
                detail_page=PropertyDetailPage(page),
                db=db,
                state_service=state_service,
                scrapes_service=scrapes_service,
                on_browser_crash=restart_browser,
                on_page_recycle=recycle_page
            )

        scraper = _make_scraper()
        scrape_stats = await run_phases(scraper, search_configs, max_properties, listing_ids)

        await browser.close()

    # Log run summary (Phase 2 outcomes)
    log_summary([scrape_stats], len(search_configs))

    # Log property state statistics as one structured event so Grafana
    # can chart any field (e.g. avg(failed) over time) without text grep.
    stats = await state_service.get_stats()
    logger.info(
        "Property state statistics",
        extra={
            "total_tracked": stats['total_properties'],
            "idle": stats['idle'],
            "pending": stats['pending'],
            "completed": stats['completed'],
            "failed": stats['failed'],
            "with_hash": stats['with_hash'],
        },
    )

    # Cleanup
    await pool.close()
    await db.disconnect()

    return scrape_stats


def log_summary(results: list, total_searches: int):
    """
    Emit a single structured log event for the scrape run.

    Renamed from print_summary - it no longer prints. One INFO record
    with all counts as `extra` fields so Loki / Grafana can chart any
    individual metric without parsing message text.

    Args:
        results: List of result dictionaries (currently always length 1)
        total_searches: Total number of searches processed in Phase 1
    """
    stats = results[0] if results else {}
    logger.info(
        "Scraping complete",
        extra={
            "total_searches": total_searches,
            "total_checked": stats.get('total_checked', 0),
            "no_change": stats.get('no_change', 0),
            "inserted": stats.get('inserted', 0),
            "skipped": stats.get('skipped', 0),
            "errors": stats.get('errors', 0),
        },
    )


if __name__ == "__main__":
    asyncio.run(main())
