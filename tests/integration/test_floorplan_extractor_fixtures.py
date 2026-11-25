"""
The floorplan extractor's JavaScript in a real browser, against the saved
Rightmove pages in tests/fixtures/rightmove/ (FR-7.15). Network requests
are blocked, so only the saved markup and its inline page data are used.
Set CHROMIUM_EXECUTABLE to use a browser other than the one
`playwright install chromium` provides.
"""
import gzip
import os
from pathlib import Path

import pytest

from scraper.extractors.floorplans import extract_floorplans
from tests.unit.workers.test_freshness_audit_fixtures import FLOORPLANS

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "rightmove"


@pytest.fixture
async def page():
    playwright_api = pytest.importorskip("playwright.async_api")
    async with playwright_api.async_playwright() as p:
        executable = os.environ.get("CHROMIUM_EXECUTABLE")
        try:
            browser = await p.chromium.launch(executable_path=executable) if executable \
                else await p.chromium.launch()
        except Exception as e:  # browser not installed here
            pytest.skip(f"Chromium not available: {e}")
        page = await browser.new_page()
        await page.route("**/*", lambda route: route.abort())
        try:
            yield page
        finally:
            await browser.close()


@pytest.mark.parametrize("name", sorted(FLOORPLANS))
async def test_floorplans_from_packed_page_data(page, name):
    html = gzip.decompress((FIXTURES / f"{name}.html.gz").read_bytes()).decode("utf-8")
    await page.set_content(html, wait_until="domcontentloaded")

    assert await extract_floorplans(page, name) == [FLOORPLANS[name]]


async def test_a_page_without_page_data_says_nothing(page):
    await page.set_content("<html><body><p>No page data</p></body></html>")

    assert await extract_floorplans(page, "none") is None
