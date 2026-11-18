"""
The agent extractor's JavaScript in a real browser, against the saved
Rightmove pages in tests/fixtures/rightmove/ (FR-9.1, FR-9.2, AC-23).

Network requests are blocked, so only the saved markup and its inline
page data are used. Set CHROMIUM_EXECUTABLE to use a browser other than
the one `playwright install chromium` provides.
"""
import gzip
import os
from pathlib import Path

import pytest

from scraper.extractors.agent import extract_agent

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "rightmove"

EXPECTED = {
    "sold_stc": ("6443", "Parkers, Woodley"),
    "under_offer": ("119512", "Winkworth, Reading"),
    "reserved": ("146192", "Savills New Homes, Thames Valley & West New Homes"),
    "available": ("12227", "Romans, Reading"),
    "removed": ("245048", "Colubrid, Chelmsford"),
}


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


async def _load(page, name):
    html = gzip.decompress((FIXTURES / f"{name}.html.gz").read_bytes()).decode("utf-8")
    await page.set_content(html, wait_until="domcontentloaded")


@pytest.mark.parametrize("name", sorted(EXPECTED))
async def test_agent_from_packed_page_data(page, name):
    await _load(page, name)

    agent = await extract_agent(page, name)

    assert (agent["branch_id"], agent["branch_name"]) == EXPECTED[name]


@pytest.mark.parametrize("name", ["sold_stc", "available"])
async def test_markup_fallback_without_page_data(page, name):
    await _load(page, name)
    await page.evaluate("() => { window.__PAGE_MODEL = undefined; }")

    agent = await extract_agent(page, name)

    assert (agent["branch_id"], agent["branch_name"]) == EXPECTED[name]


async def test_page_without_agent_gives_none(page):
    await page.set_content("<html><body><p>No agent here</p></body></html>")

    assert await extract_agent(page, "none") == {"branch_id": None, "branch_name": None}
