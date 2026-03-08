"""
Scraper V2 - Crash-Safe Two-Phase Strategy

Phase 1: URL Discovery - Collect property URLs from search pages
Phase 2: Smart Scraping - Only scrape changed properties with hash comparison
"""
import asyncio
import hashlib
from playwright.async_api import async_playwright
from urllib.parse import parse_qs, urlparse
from scraper.utils import accept_cookies
from scraper.property_parser import extract_property_details
from scraper.search_urls import get_enabled_urls, PAGE_SIZE, MAX_PAGES
from db.database import DatabaseConnector
from db.config import DB_CONFIG
from db.property_state_v2 import PropertyStateManager
from db.property_scrapes import PropertyScrapesManager
import asyncpg

# Browser restart configuration
BROWSER_RESTART_INTERVAL = 75


def compute_scrape_hash(price: int, status: str) -> str:
    """Compute hash from minimal signals for change detection"""
    import json
    # Use same hash function as PropertyScrapesManager for consistency
    content = {'price': price, 'status': status}
    content_json = json.dumps(content, sort_keys=True)
    return hashlib.sha256(content_json.encode()).hexdigest()[:16]


def extract_property_id(url: str) -> str:
    """Extract property ID from URL"""
    # Example: https://www.rightmove.co.uk/properties/123456789#/ -> 123456789
    parts = url.split('/properties/')
    if len(parts) > 1:
        prop_id = parts[1].split('#')[0].split('?')[0].split('/')[0]
        return prop_id
    return None


def extract_town_from_url(url: str) -> str:
    """Extract town name from Rightmove search URL"""
    try:
        parsed = urlparse(url)
        params = parse_qs(parsed.query)

        if 'displayLocationIdentifier' in params:
            town = params['displayLocationIdentifier'][0]
            if town.endswith('.html'):
                town = town[:-5]
            return town

        if 'locationIdentifier' in params:
            location_id = params['locationIdentifier'][0]
            return location_id.split('^')[-1] if '^' in location_id else location_id

        return "Unknown"
    except Exception as e:
        print(f"[WARNING] Failed to extract town from URL: {e}")
        return "Unknown"


async def phase1_discover_urls(page, base_url, manager: PropertyStateManager, page_size=24, max_pages=50):
    """
    Phase 1: URL Discovery
    Collect property URLs from search pages and insert into property_state
    """
    print("\n[PHASE 1] URL DISCOVERY")
    print("=" * 60)

    property_urls = []

    # Remove existing index parameter
    if '&index=' in base_url or '?index=' in base_url:
        base_url = base_url.split('&index=')[0].split('?index=')[0]

    for page_num in range(max_pages):
        offset = page_num * page_size
        page_url = f"{base_url}&index={offset}"

        print(f"  [Page {page_num + 1}] Scraping search results (index={offset})")
        await page.goto(page_url, wait_until="domcontentloaded")

        if page_num == 0:
            await accept_cookies(page)

        await page.wait_for_timeout(3000)

        try:
            await page.wait_for_selector('.propertyCard-wrapper, .propertyCard', timeout=5000)
        except:
            print(f"  [Page {page_num + 1}] Warning: propertyCard selector not found")

        links = await page.query_selector_all('a[href^="/properties/"]')

        if not links:
            print(f"  [Page {page_num + 1}] No property links found. Ending pagination.")
            break

        before = len(property_urls)

        for link in links:
            href = await link.get_attribute("href")
            if not href or "/properties/" not in href:
                continue

            clean = href.split("#")[0].split("?")[0]
            full_url = "https://www.rightmove.co.uk" + clean
            property_id = extract_property_id(full_url)

            if property_id:
                property_urls.append((property_id, full_url))

        after = len(property_urls)
        print(f"  [Page {page_num + 1}] New properties found: {after - before}")

        if after == before:
            print(f"  [Page {page_num + 1}] No new properties. Pagination complete.")
            break

    # Insert discovered URLs into property_state
    print(f"\n[PHASE 1] Discovered {len(property_urls)} properties")
    print("[PHASE 1] Inserting into property_state...")

    inserted = await manager.insert_discovered_urls_batch(property_urls)
    print(f"[PHASE 1] Inserted {inserted} new properties")
    print(f"[PHASE 1] Skipped {len(property_urls) - inserted} existing properties")

    return property_urls


async def phase2_smart_scrape(page, db, manager: PropertyStateManager, scrapes_manager: PropertyScrapesManager, max_properties: int = None):
    """
    Phase 2: Smart Scraping
    Get properties from property_state, check for changes, scrape only if changed
    Records all scrape attempts in property_scrapes for historical tracking

    Note: town_id is now derived from property's postcode, not from search URL
    """
    print("\n[PHASE 2] SMART SCRAPING WITH CHANGE DETECTION")
    print("=" * 60)

    # Crash recovery first
    recovered = await manager.recover_crashed_scrapes(timeout_minutes=30)
    if recovered > 0:
        print(f"[PHASE 2] Recovered {recovered} crashed scrapes")

    # Get properties to check
    properties = await manager.get_properties_to_recheck(limit=max_properties or 1000)
    print(f"[PHASE 2] Found {len(properties)} properties to recheck")

    if not properties:
        print("[PHASE 2] No properties need rechecking")
        return {
            "inserted": 0,
            "skipped": 0,
            "errors": 0,
            "no_change": 0
        }

    inserted_count = 0
    skipped_count = 0
    error_count = 0
    no_change_count = 0

    for i, prop in enumerate(properties, 1):
        property_id = prop['property_id']
        url = prop['url']
        stored_hash = prop['scrape_hash']

        print(f"\n[{i}/{len(properties)}] Checking: {property_id}")

        # Atomic claim
        claimed = await manager.claim_property(property_id)
        if not claimed:
            print(f"  [SKIP] Already being scraped by another worker")
            skipped_count += 1
            continue

        try:
            # Navigate to property page
            await page.goto(url, wait_until="domcontentloaded", timeout=30000)
            await page.wait_for_timeout(2000)

            # Extract FULL property details (for now, optimize later)
            data = await extract_property_details(page, url)

            # Check if property was removed by agent
            if data.get('removed', False):
                print(f"  [REMOVED] Property has been removed by agent - saving tracking record")

                # Save to database with status="removed" and description containing removal message
                success, db_status = await db.insert_property(data)

                if success:
                    print(f"  [OK] Removed property record saved for tracking")
                    inserted_count += 1

                    # Record as failed scrape for tracking (property no longer exists)
                    await scrapes_manager.record_scrape(
                        property_id=property_id,
                        content={'status': 'removed'},
                        scrape_status='failed',
                        error_message="Property removed by agent"
                    )

                    # Compute hash for removed status
                    removed_hash = compute_scrape_hash(0, 'removed')
                    await manager.mark_completed(property_id, removed_hash)
                else:
                    print(f"  [ERROR] Failed to save removed property record")
                    error_count += 1
                    await manager.mark_failed(property_id, "Failed to save removed property")

                continue

            # Compute hash from minimal signals
            price = data.get('price', 0)
            status = data.get('status', 'Unknown')
            new_hash = compute_scrape_hash(price, status)

            print(f"  Hash: old={stored_hash}, new={new_hash}")

            # Compare hash
            if new_hash == stored_hash:
                # No change - skip full save
                print(f"  [NO CHANGE] Skipping full scrape")

                # Record in property_scrapes (no change detected)
                await scrapes_manager.record_scrape(
                    property_id=property_id,
                    content={'price': price, 'status': status},
                    scrape_status='success'
                )

                await manager.mark_completed(property_id, new_hash)
                no_change_count += 1
                continue

            # Changed - save to database
            print(f"  [CHANGED] Saving to database")
            # Note: town_id is now derived from property's postcode inside insert_property
            success, db_status = await db.insert_property(data)

            if success:
                if db_status == 'inserted':
                    inserted_count += 1
                    print(f"  [OK] New snapshot saved")
                elif db_status == 'skipped':
                    skipped_count += 1
                    print(f"  [SKIP] No DB changes")

                # Record successful scrape in property_scrapes (changed data)
                await scrapes_manager.record_scrape(
                    property_id=property_id,
                    content={'price': price, 'status': status},
                    scrape_status='success'
                )

                # Queue image downloads
                if data.get('images') and data['images'].get('full'):
                    try:
                        from workers.task_queue import trigger_image_download
                        task_id = await trigger_image_download(
                            property_id=property_id,
                            image_urls=data['images']['full']
                        )
                        print(f"  [IMAGES] Queued {len(data['images']['full'])} images (Task: #{task_id})")
                    except Exception as e:
                        print(f"  [WARNING] Failed to queue images: {e}")

                # Mark as completed with new hash
                await manager.mark_completed(property_id, new_hash)
            else:
                error_count += 1

                # Record database save failure in property_scrapes
                await scrapes_manager.record_scrape(
                    property_id=property_id,
                    content={'price': price, 'status': status},
                    scrape_status='failed',
                    error_message="Database save failed"
                )

                await manager.mark_failed(property_id, "Database save failed")
                print(f"  [ERROR] Failed to save to database")

        except Exception as e:
            print(f"  [ERROR] Failed to scrape: {e}")

            # Record scrape failure in property_scrapes
            await scrapes_manager.record_scrape(
                property_id=property_id,
                scrape_status='failed',
                error_message=str(e)
            )

            await manager.mark_failed(property_id, str(e))
            error_count += 1

    return {
        "inserted": inserted_count,
        "skipped": skipped_count,
        "errors": error_count,
        "no_change": no_change_count,
        "total_checked": len(properties)
    }


async def scrape_search_url_v2(page, db, manager: PropertyStateManager, scrapes_manager: PropertyScrapesManager, search_config, search_num, total_searches):
    """
    Scrape a single search URL using V2 two-phase strategy
    """
    url = search_config["url"]
    description = search_config.get("description", "No description")

    print("\n" + "=" * 80)
    print(f"SEARCH {search_num}/{total_searches}: {description}")
    print("=" * 80)

    # Note: town_id is now derived from property's postcode, not from search URL
    print(f"[INFO] Town will be derived from property postcodes (not search URL)")

    # Phase 1: Discover URLs
    discovered_urls = await phase1_discover_urls(page, url, manager, PAGE_SIZE, MAX_PAGES)

    # Phase 2: Smart scraping
    results = await phase2_smart_scrape(page, db, manager, scrapes_manager)

    # Summary
    print("\n" + "-" * 80)
    print(f"SEARCH {search_num} COMPLETE: {description}")
    print("-" * 80)
    print(f"  • Properties discovered: {len(discovered_urls)}")
    print(f"  • Properties checked: {results.get('total_checked', 0)}")
    print(f"  • No changes (hash match): {results['no_change']}")
    print(f"  • New snapshots: {results['inserted']}")
    print(f"  • Skipped (DB): {results['skipped']}")
    print(f"  • Errors: {results['errors']}")
    print("-" * 80)

    return results


async def main():
    """Main scraper V2 - Crash-safe two-phase strategy"""

    search_configs = get_enabled_urls()
    total_searches = len(search_configs)

    if total_searches == 0:
        print("[ERROR] No enabled search URLs found!")
        return

    print("\n" + "=" * 80)
    print("RIGHTMOVE SCRAPER V2 - CRASH-SAFE TWO-PHASE STRATEGY")
    print("=" * 80)
    print(f"Total search URLs to process: {total_searches}")
    for i, config in enumerate(search_configs, 1):
        print(f"  {i}. {config.get('description', 'No description')}")
    print("=" * 80)

    # Initialize database and property_state manager
    db = DatabaseConnector()
    try:
        await db.connect(**DB_CONFIG)
        await db.init_schema()
        print("[OK] Database connected")
    except Exception as e:
        print(f"[ERROR] Failed to connect to database: {e}")
        return

    # Initialize PropertyStateManager and PropertyScrapesManager
    pool = await asyncpg.create_pool(**DB_CONFIG)
    manager = PropertyStateManager(pool)
    scrapes_manager = PropertyScrapesManager(pool)
    print("[OK] PropertyStateManager initialized")
    print("[OK] PropertyScrapesManager initialized")

    # Initialize browser
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page()

        # Process each search URL
        all_results = []
        for i, search_config in enumerate(search_configs, 1):
            try:
                result = await scrape_search_url_v2(
                    page, db, manager, scrapes_manager, search_config, i, total_searches
                )
                all_results.append(result)
            except Exception as e:
                print(f"[ERROR] Search {i} failed: {e}")
                import traceback
                traceback.print_exc()

        await browser.close()

    # Overall summary
    print("\n" + "=" * 80)
    print("SCRAPING COMPLETE - OVERALL SUMMARY")
    print("=" * 80)

    total_checked = sum(r.get('total_checked', 0) for r in all_results)
    total_no_change = sum(r.get('no_change', 0) for r in all_results)
    total_inserted = sum(r.get('inserted', 0) for r in all_results)
    total_skipped = sum(r.get('skipped', 0) for r in all_results)
    total_errors = sum(r.get('errors', 0) for r in all_results)

    print(f"Searches processed: {len(all_results)}/{total_searches}")
    print(f"Properties checked: {total_checked}")
    print(f"No changes (skipped): {total_no_change}")
    print(f"New snapshots: {total_inserted}")
    print(f"Skipped (DB): {total_skipped}")
    print(f"Errors: {total_errors}")
    print("=" * 80)

    # Get property_state statistics
    stats = await manager.get_stats()
    print("\nProperty State Statistics:")
    print(f"  Total tracked: {stats['total_properties']}")
    print(f"  Idle: {stats['idle']}")
    print(f"  Pending: {stats['pending']}")
    print(f"  Completed: {stats['completed']}")
    print(f"  Failed: {stats['failed']}")
    print(f"  With hash: {stats['with_hash']}")

    await pool.close()
    await db.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
