"""
Unit tests for extract_is_auction (FR-3.8): what it returns for each
answer of the page script. The script itself runs in a real browser in
tests/integration/test_auction_extractor_fixtures.py.
"""
from unittest.mock import AsyncMock

import pytest

from scraper.extractors.auction import AUCTION_SCRIPT, extract_is_auction

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


def _page(result=None, error=None):
    page = AsyncMock()
    page.evaluate = AsyncMock(return_value=result, side_effect=error)
    return page


@pytest.mark.parametrize("answer, flag", [(True, True), (False, False), (None, None), ("true", None), (1, None)])
async def test_only_a_boolean_answer_is_a_flag(answer, flag):
    page = _page(answer)
    assert await extract_is_auction(page, "L1") is flag
    page.evaluate.assert_awaited_once_with(AUCTION_SCRIPT)


async def test_a_failed_script_is_unknown():
    assert await extract_is_auction(_page(error=RuntimeError("page closed?")), "L1") is None


async def test_a_browser_crash_is_raised():
    with pytest.raises(Exception, match="Target crashed"):
        await extract_is_auction(_page(error=Exception("Target crashed")), "L1")


def test_the_script_reads_the_flag_then_the_fees_text():
    assert AUCTION_SCRIPT.index("auctionOnly") < AUCTION_SCRIPT.index("auctionFeesDisclaimer")
    assert "analyticsProperty" in AUCTION_SCRIPT


@pytest.mark.parametrize("flag", [False, None, True])
async def test_fr310_a_description_that_says_auction_sets_the_flag(monkeypatch, flag):
    from scraper import property_parser

    async def _flag(page, listing_id):
        return flag

    async def _description(page, listing_id):
        return text

    monkeypatch.setattr(property_parser, "extract_is_auction", _flag)
    monkeypatch.setattr(property_parser, "extract_description", _description)
    page = AsyncMock()
    page.query_selector.return_value = None
    page.query_selector_all.return_value = []
    url = "https://www.rightmove.co.uk/properties/987654"
    text = "For Sale via auction on 21st December"
    assert (await property_parser.extract_property_details(page, url))["is_auction"] is True
    text = "A terraced house"
    assert (await property_parser.extract_property_details(page, url))["is_auction"] is flag
