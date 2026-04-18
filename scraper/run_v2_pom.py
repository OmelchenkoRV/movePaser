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


async def main():
    """Main entry point - Page Object Model style"""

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

    # Initialize database
    db = DatabaseConnector()
    try:
        await db.connect(**DB_CONFIG)
        await db.init_schema()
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
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page()

        def _make_scraper(pg):
            search_page = SearchResultsPage(pg)
            detail_page = PropertyDetailPage(pg)
            return ScraperService(
                search_page=search_page,
                detail_page=detail_page,
                db=db,
                state_service=state_service,
                scrapes_service=scrapes_service
            )

        scraper = _make_scraper(page)

        # Process each search URL
        all_results = []
        for i, config in enumerate(search_configs, 1):
            try:
                result = await process_search(scraper, config, i, len(search_configs))
                all_results.append(result)
            except Exception as e:
                error_msg = str(e)
                if any(phrase in error_msg for phrase in ("Page crashed", "Target crashed", "Target closed", "Browser closed")):
                    print(f"[CRASH] Browser crash detected during search {i}: {e}")
                    print("[CRASH] Restarting browser and continuing...")
                    try:
                        await browser.close()
                    except Exception:
                        pass
                    browser = await p.chromium.launch(headless=True)
                    page = await browser.new_page()
                    scraper = _make_scraper(page)
                    # Retry the same search with the fresh browser
                    try:
                        result = await process_search(scraper, config, i, len(search_configs))
                        all_results.append(result)
                    except Exception as retry_e:
                        print(f"[ERROR] Search {i} failed after browser restart: {retry_e}")
                        import traceback
                        traceback.print_exc()
                else:
                    print(f"[ERROR] Search {i} failed: {e}")
                    import traceback
                    traceback.print_exc()

        await browser.close()

    # Print summary
    print_summary(all_results, len(search_configs), state_service)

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


async def process_search(scraper: ScraperService, config: dict, num: int, total: int) -> dict:
    """
    Process single search URL

    Args:
        scraper: Scraper service instance
        config: Search configuration
        num: Current search number
        total: Total number of searches

    Returns:
        Statistics dictionary
    """
    url = config["url"]
    description = config.get("description", "No description")

    print("\n" + "=" * 80)
    print(f"SEARCH {num}/{total}: {description}")
    print("=" * 80)
    print("[INFO] Town will be derived from property postcodes (not search URL)")

    # Phase 1: Discover URLs
    discovered = await scraper.discover_urls(url)

    # Phase 2: Smart scraping
    stats = await scraper.smart_scrape()

    # Print search summary
    print("\n" + "-" * 80)
    print(f"SEARCH {num} COMPLETE: {description}")
    print("-" * 80)
    print(f"  • Properties discovered: {len(discovered)}")
    print(f"  • Properties checked: {stats['total_checked']}")
    print(f"  • No changes (hash match): {stats['no_change']}")
    print(f"  • New snapshots: {stats['inserted']}")
    print(f"  • Skipped (DB): {stats['skipped']}")
    print(f"  • Errors: {stats['errors']}")
    print("-" * 80)

    return stats


def print_summary(results: list, total_searches: int, state_service: PropertyStateService):
    """
    Print overall summary

    Args:
        results: List of result dictionaries
        total_searches: Total number of searches
        state_service: Property state service for stats
    """
    print("\n" + "=" * 80)
    print("SCRAPING COMPLETE - OVERALL SUMMARY")
    print("=" * 80)

    total_checked = sum(r.get('total_checked', 0) for r in results)
    total_no_change = sum(r.get('no_change', 0) for r in results)
    total_inserted = sum(r.get('inserted', 0) for r in results)
    total_skipped = sum(r.get('skipped', 0) for r in results)
    total_errors = sum(r.get('errors', 0) for r in results)

    print(f"Searches processed: {len(results)}/{total_searches}")
    print(f"Properties checked: {total_checked}")
    print(f"No changes (skipped): {total_no_change}")
    print(f"New snapshots: {total_inserted}")
    print(f"Skipped (DB): {total_skipped}")
    print(f"Errors: {total_errors}")
    print("=" * 80)


if __name__ == "__main__":
    asyncio.run(main())
