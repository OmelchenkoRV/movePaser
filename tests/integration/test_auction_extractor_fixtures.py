"""
The auction flag extractor's JavaScript in a real browser, against the
saved Rightmove pages in tests/fixtures/rightmove/ (FR-3.8, AC-40).

None of the saved pages is an auction lot, so the auction cases take a
saved page and point its flag, or its auction fees text, at a new value
in the packed page data, the way an auction lot's page holds them
(checked on live auction lots on 20 Nov 2026: auctionOnly true, and the
fees text "... as it is to be sold via auction ...").

Network requests are blocked. Set CHROMIUM_EXECUTABLE to use a browser
other than the one `playwright install chromium` provides.
"""
import gzip
import os
from pathlib import Path

import pytest

from scraper.extractors.auction import extract_is_auction

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "rightmove"

FEES = ("<strong>Auction Fees:</strong> The purchase of this property may include associated fees "
        "not listed here, as it is to be sold via auction.")

# Point a key of an object in the packed data at a new value appended to
# the array, or remove the key: path is the chain of keys from entry 0.
_SET_JS = """
([path, key, value, remove]) => {
    const d = JSON.parse(window.__PAGE_MODEL.data);
    const ref = (v) => (typeof v === 'number') ? d[v] : v;
    let obj = d[0];
    for (const k of path) obj = ref(obj[k]);
    if (remove) { delete obj[key]; } else { d.push(value); obj[key] = d.length - 1; }
    window.__PAGE_MODEL.data = JSON.stringify(d);
}
"""
FLAG = (["analyticsInfo", "analyticsProperty"], "auctionOnly")
FEES_TEXT = (["propertyData", "text"], "auctionFeesDisclaimer")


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


async def _set(page, where, value=None, remove=False):
    path, key = where
    await page.evaluate(_SET_JS, [path, key, value, remove])


@pytest.mark.parametrize("name", ["available", "sold_stc", "under_offer", "reserved"])
async def test_a_private_sale_is_not_an_auction(page, name):
    await _load(page, name)
    assert await extract_is_auction(page, name) is False


async def test_an_auction_lot_is_an_auction(page):
    await _load(page, "available")
    await _set(page, FLAG, True)
    assert await extract_is_auction(page, "auction") is True


async def test_without_the_flag_the_fees_text_says_auction(page):
    await _load(page, "available")
    await _set(page, FLAG, remove=True)
    # A private sale has no fees text, so without the flag it is unknown,
    # not False.
    assert await extract_is_auction(page, "private") is None
    await _set(page, FEES_TEXT, FEES)
    assert await extract_is_auction(page, "auction") is True


async def test_the_flag_outranks_the_fees_text(page):
    await _load(page, "available")
    await _set(page, FEES_TEXT, FEES)
    assert await extract_is_auction(page, "private") is False


async def test_a_page_without_page_data_is_unknown(page):
    await _load(page, "available")
    await page.evaluate("() => { window.__PAGE_MODEL = undefined; }")
    assert await extract_is_auction(page, "none") is None


async def test_a_page_with_neither_is_unknown(page):
    await _load(page, "available")
    await _set(page, FLAG, remove=True)
    await _set(page, FEES_TEXT, remove=True)
    assert await extract_is_auction(page, "none") is None
