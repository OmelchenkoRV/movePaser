import asyncio
from playwright.async_api import async_playwright
from urllib.parse import parse_qs, urlparse
from scraper.utils import accept_cookies
from scraper.property_parser import extract_property_details
from db.database import DatabaseConnector
from db.config import DB_CONFIG


BASE_SEARCH_URL = (
    "https://www.rightmove.co.uk/property-for-sale/find.html?useLocationIdentifier=true&locationIdentifier=REGION%5E488&buy=For+sale&radius=0.0&maxPrice=300000&minBedrooms=3&_includeSSTC=on&includeSSTC=true&index=0&sortType=2&channel=BUY&transactionType=BUY&displayLocationIdentifier=Epsom.html"
)

PAGE_SIZE = 24
MAX_PAGES = 50


def extract_town_from_url(url: str) -> str:
    """
    Extract town name from Rightmove search URL

    """
    try:
        parsed = urlparse(url)
        params = parse_qs(parsed.query)

        # Try to get displayLocationIdentifier parameter
        if 'displayLocationIdentifier' in params:
            town = params['displayLocationIdentifier'][0]
            # Remove .html suffix if present
            town = town.replace('.html', '')
            return town.strip()

        # Fallback: try to extract from searchLocation
        if 'searchLocation' in params:
            location = params['searchLocation'][0]
            # Take first part before comma
            return location.split(',')[0].strip()

        # Default if can't extract
        return "Unknown"
    except Exception as e:
        print(f"[WARNING] Failed to extract town from URL: {e}")
        return "Unknown"


async def collect_property_links(page):
    property_links = set()

    for page_num in range(MAX_PAGES):
        offset = page_num * PAGE_SIZE
        page_url = f"{BASE_SEARCH_URL}&index={offset}"

        print(f"Scraping search page (index={offset})")
        await page.goto(page_url, wait_until="domcontentloaded")

        if page_num == 0:
            await accept_cookies(page)

        # Wait for DOM to settle instead of "visibility"
        await page.wait_for_timeout(1500)

        links = await page.query_selector_all(
            'a[href^="/properties/"]'
        )

        if not links:
            print("No property links found. Ending pagination.")
            break

        before = len(property_links)

        for link in links:
            href = await link.get_attribute("href")
            if not href:
                continue

            if "/properties/" in href:
                clean = href.split("#")[0].split("?")[0]
                property_links.add(
                    "https://www.rightmove.co.uk" + clean
                )

        after = len(property_links)
        print(f"New properties found: {after - before}")

        # If this page produced nothing new → stop
        if after == before:
            print("No new properties on this page. Pagination complete.")
            break

    return list(property_links)


async def main():
    # Extract town from search URL
    town_name = extract_town_from_url(BASE_SEARCH_URL)
    print(f"\n[INFO] Searching in: {town_name}")

    # Initialize database connection
    db = DatabaseConnector()
    try:
        await db.connect(**DB_CONFIG)
        await db.init_schema()
    except Exception as e:
        print(f"[ERROR] Failed to connect to database: {e}")
        print("  Please ensure PostgreSQL is running and credentials are correct.")
        print("  You can set credentials in db/config.py or via environment variables.")
        return

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=False)
        page = await browser.new_page()

        print("Opening Rightmove search page...")
        property_links = await collect_property_links(page)

        print(f"\nTotal unique properties found: {len(property_links)}")
        for link in property_links:
            print(link)

        results = []
        inserted_count = 0
        skipped_count = 0
        error_count = 0

        for url in property_links:
            print(f"\nExtracting property: {url}")
            data = await extract_property_details(page, url)
            results.append(data)

            # Save to database (snapshot approach) with town
            success, status = await db.insert_property(data, town_name)
            if success:
                if status == 'inserted':
                    inserted_count += 1
                    print(f"[OK] New snapshot saved: {data.get('property_id')}")
                elif status == 'skipped':
                    skipped_count += 1
            else:
                error_count += 1

        print(f"\n{'='*80}")
        print(f"Scraping complete!")
        print(f"  • Extracted: {len(results)} properties")
        print(f"  • New snapshots: {inserted_count}")
        print(f"  • Skipped (no changes): {skipped_count}")
        print(f"  • Errors: {error_count}")

        # Show database stats
        stats = await db.get_stats()
        print(f"\nDatabase Statistics:")
        print(f"  • Total snapshots: {stats['total_snapshots']}")
        print(f"  • Unique properties: {stats['unique_properties']}")
        print(f"  • Average price: {stats['average_price']}")
        print(f"  • Properties with price changes: {stats['properties_with_price_changes']}")
        print(f"{'='*80}")

        for item in results:
            print(item)
            print("-" * 80)

        await db.disconnect()

        print("\nBrowser will remain open.")
        await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
