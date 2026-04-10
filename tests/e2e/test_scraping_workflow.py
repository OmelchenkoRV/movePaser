"""
End-to-end tests for complete scraping workflow

Tests full scraping cycle with real browser, parser, and database.

Run with pytest:
    pytest tests/e2e/test_scraping_workflow.py -v --tb=short
"""
import pytest
from playwright.async_api import async_playwright
from scraper.pages.search_results_page import SearchResultsPage
from scraper.pages.property_detail_page import PropertyDetailPage
from scraper.services.scraper_service import ScraperService
from scraper.services.property_state_service import PropertyStateService
from scraper.services.property_scrapes_service import PropertyScrapesService
from asyncpg import create_pool
from db.config import DB_CONFIG

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.slow,
    pytest.mark.requires_db,
    pytest.mark.requires_browser,
    pytest.mark.asyncio
]


@pytest.mark.asyncio
async def test_complete_scraping_cycle(clean_test_data):
    """
    Test complete scraping workflow:
    Browser → Search → Extract URLs → Parse Details → Save to Database
    """
    pool = await create_pool(**DB_CONFIG)

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context()
        page = await context.new_page()

        try:
            # Initialize services
            property_state_service = PropertyStateService(pool)
            property_scrapes_service = PropertyScrapesService(pool)

            scraper_service = ScraperService(
                property_state_service=property_state_service,
                property_scrapes_service=property_scrapes_service
            )

            # Step 1: Navigate to search results (use a small search to avoid long tests)
            search_page = SearchResultsPage(page)
            await search_page.load_search_page(
                location="Epsom",
                radius=1.0,  # Small radius for faster test
                index=0
            )

            # Step 2: Extract property URLs from search results
            property_urls = await search_page.extract_property_urls()

            # Verify we got some properties
            assert len(property_urls) > 0, "Should find at least one property"

            # Step 3: Scrape the first property (limit to 1 for E2E test speed)
            test_url = property_urls[0]

            # Step 4: Load property detail page
            property_page = PropertyDetailPage(page)
            await property_page.load_property(test_url)

            # Step 5: Extract property details
            details = await property_page.extract_details()

            # Verify extracted details
            assert details is not None
            assert 'property_id' in details
            assert 'price' in details
            assert details['price'] > 0

            # Mark as E2E test property
            property_id = f"e2e_test_{details['property_id']}"

            # Step 6: Save to database
            snapshot_id = await property_state_service.save_snapshot(
                property_id=property_id,
                url=test_url,
                **details
            )

            assert snapshot_id is not None

            # Step 7: Verify data in database
            conn = await pool.acquire()
            try:
                snapshot = await conn.fetchrow(
                    "SELECT * FROM properties WHERE property_id = $1",
                    property_id
                )

                assert snapshot is not None
                assert snapshot['price'] == details['price']
                assert snapshot['bedrooms'] == details['bedrooms']

            finally:
                await pool.release(conn)

        finally:
            await context.close()
            await browser.close()
            await pool.close()


@pytest.mark.asyncio
async def test_price_change_detection_workflow(db_connection, clean_test_data):
    """
    Test price change detection:
    Scrape Property → Save → Change Price → Re-scrape → Detect Change
    """
    pool = await create_pool(**DB_CONFIG)

    try:
        property_state_service = PropertyStateService(pool)

        property_id = "e2e_test_price_change_123"

        # Step 1: Save initial snapshot
        initial_snapshot_id = await property_state_service.save_snapshot(
            property_id=property_id,
            url=f'https://www.rightmove.co.uk/properties/{property_id}',
            price=450000,
            bedrooms='3',
            bathrooms='2',
            property_type='House',
            offer_type='For sale',
            status='Available',
            display_address='E2E Test Street',
            description='E2E test property',
            added_on='2026-01-01',
        )

        assert initial_snapshot_id is not None

        # Step 2: Save new snapshot with reduced price
        reduced_snapshot_id = await property_state_service.save_snapshot(
            property_id=property_id,
            url=f'https://www.rightmove.co.uk/properties/{property_id}',
            price=420000,  # Reduced by £30,000
            bedrooms='3',
            bathrooms='2',
            property_type='House',
            offer_type='For sale',
            status='Available',
            display_address='E2E Test Street',
            description='E2E test property',
            added_on='2026-01-01',
            reduced_on='2026-04-10',
        )

        assert reduced_snapshot_id is not None
        assert reduced_snapshot_id != initial_snapshot_id

        # Step 3: Query both snapshots to verify price change
        snapshots = await db_connection.fetch(
            """
            SELECT id, price, reduced_on, created_at
            FROM properties
            WHERE property_id = $1
            ORDER BY created_at ASC
            """,
            property_id
        )

        assert len(snapshots) == 2
        assert snapshots[0]['price'] == 450000
        assert snapshots[1]['price'] == 420000
        assert snapshots[1]['reduced_on'] == '2026-04-10'

        # Step 4: Calculate price change
        price_difference = snapshots[0]['price'] - snapshots[1]['price']
        assert price_difference == 30000

    finally:
        await pool.close()
