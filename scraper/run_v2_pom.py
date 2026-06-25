"""
Scraper V2 - Page Object Model Implementation
Clean separation of concerns using POM pattern

Usage:
    python -m scraper.run_v2_pom
"""
import asyncio
from playwright.async_api import async_playwright
from scraper.pages.search_results_page import SearchResultsPage
from scraper.pages.property_detail_page import PropertyDetailPage
from scraper.services.scraper_service import ScraperService
from scraper.services.property_state_service import PropertyStateService
from scraper.services.property_scrapes_service import PropertyScrapesService
from scraper.search_urls import get_enabled_urls
from db.database import DatabaseConnector
from db.config import DB_CONFIG
import asyncpg


async def main(max_properties: int = None):
    """Main entry point - Page Object Model style

    Args:
        max_properties: Maximum properties to scrape per run (None = unlimited).
                        Use this to cap memory usage when running in constrained environments.
    """

    # Get enabled search URLs
    search_configs = get_enabled_urls()
    if not search_configs:
        print("[ERROR] No enabled search URLs found!")
        return

    print("\n" + "=" * 80)
    print("RIGHTMOVE SCRAPER V2 - PAGE OBJECT MODEL")
    print("=" * 80)
    print(f"Search URLs to process: {len(search_configs)}")
    for i, config in enumerate(search_configs, 1):
        print(f"  {i}. {config.get('description', 'No description')}")
    print("=" * 80)

    # Initialize database. Schema is owned by Alembic now (consolidated
    # baseline in alembic/versions/012); the worker just connects and
    # trusts the schema is already up-to-date. CI/CD runs
    # `alembic upgrade head` before the worker starts.
    db = DatabaseConnector()
    try:
        await db.connect(**DB_CONFIG)
        print("[OK] Database connected")
    except Exception as e:
        print(f"[ERROR] Database connection failed: {e}")
        return

    # Initialize services
    pool = await asyncpg.create_pool(**DB_CONFIG)
    state_service = PropertyStateService(pool)
    scrapes_service = PropertyScrapesService(pool)
    print("[OK] Services initialized")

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

        # Phase 1: Discover URLs from all search URLs first
        total_discovered = 0
        for i, config in enumerate(search_configs, 1):
            try:
                discovered = await scraper.discover_urls(config["url"])
                total_discovered += len(discovered)
                print(f"[PHASE 1] Search {i}/{len(search_configs)}: {len(discovered)} properties discovered")
            except Exception as e:
                print(f"[ERROR] Discovery for search {i} failed: {e}")
                import traceback
                traceback.print_exc()

        print(f"\n[PHASE 1] Total discovered across all searches: {total_discovered}")

        # Phase 2: Smart scrape once against the full idle pool
        scrape_stats = await scraper.smart_scrape(max_properties=max_properties)

        await browser.close()

    # Print summary
    print_summary([scrape_stats], len(search_configs), state_service)

    # Get property state statistics
    stats = await state_service.get_stats()
    print("\nProperty State Statistics:")
    print(f"  Total tracked: {stats['total_properties']}")
    print(f"  Idle: {stats['idle']}")
    print(f"  Pending: {stats['pending']}")
    print(f"  Completed: {stats['completed']}")
    print(f"  Failed: {stats['failed']}")
    print(f"  With hash: {stats['with_hash']}")

    # Cleanup
    await pool.close()
    await db.disconnect()

    return scrape_stats



def print_summary(results: list, total_searches: int, state_service: PropertyStateService):
    """
    Print overall summary

    Args:
        results: List of result dictionaries
        total_searches: Total number of searches processed in Phase 1
        state_service: Property state service for stats
    """
    print("\n" + "=" * 80)
    print("SCRAPING COMPLETE - OVERALL SUMMARY")
    print("=" * 80)

    stats = results[0] if results else {}

    print(f"Search URLs processed (Phase 1): {total_searches}")
    print(f"Properties checked: {stats.get('total_checked', 0)}")
    print(f"No changes (hash match): {stats.get('no_change', 0)}")
    print(f"New snapshots: {stats.get('inserted', 0)}")
    print(f"Skipped (DB): {stats.get('skipped', 0)}")
    print(f"Errors: {stats.get('errors', 0)}")
    print("=" * 80)


if __name__ == "__main__":
    asyncio.run(main())
