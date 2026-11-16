"""
End-to-end test fixtures

Fixtures for full workflow testing with all dependencies.
"""
import pytest
import asyncpg
from playwright.async_api import async_playwright
from db.config import DB_CONFIG


@pytest.fixture
async def db_connection():
    """Provide a real database connection for E2E tests"""
    conn = await asyncpg.connect(**DB_CONFIG)
    try:
        yield conn
    finally:
        await conn.close()


@pytest.fixture
async def browser():
    """Provide a real Playwright browser for E2E tests"""
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        try:
            yield browser
        finally:
            await browser.close()


@pytest.fixture
async def page(browser):
    """Provide a browser page for E2E tests"""
    context = await browser.new_context()
    page = await context.new_page()
    try:
        yield page
    finally:
        await page.close()
        await context.close()


@pytest.fixture
async def clean_test_data(db_connection):
    """Clean up test data before and after E2E tests"""
    # Cleanup before test
    await db_connection.execute(
        "DELETE FROM listing_snapshots WHERE listing_id LIKE 'e2e_test_%'"
    )

    yield

    # Cleanup after test
    await db_connection.execute(
        "DELETE FROM listing_snapshots WHERE listing_id LIKE 'e2e_test_%'"
    )
