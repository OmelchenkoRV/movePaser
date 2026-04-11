"""
Unit tests for scraper/utils.py

Tests accept_cookies() with mocked Playwright page and frames.
"""
import pytest
from unittest.mock import AsyncMock, MagicMock, call
from playwright.async_api import TimeoutError as PlaywrightTimeoutError
from scraper.utils import accept_cookies

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


def _make_page(click_raises=None, selector_raises=None, frames=None):
    """Build a minimal mock Playwright page."""
    page = AsyncMock()
    page.wait_for_load_state = AsyncMock()

    if selector_raises:
        page.wait_for_selector = AsyncMock(side_effect=selector_raises)
    else:
        page.wait_for_selector = AsyncMock()

    if click_raises:
        page.click = AsyncMock(side_effect=click_raises)
    else:
        page.click = AsyncMock()

    page.frames = frames or []
    return page


def _make_frame(selector_raises=None, click_raises=None):
    frame = AsyncMock()
    if selector_raises:
        frame.wait_for_selector = AsyncMock(side_effect=selector_raises)
    else:
        frame.wait_for_selector = AsyncMock()
    if click_raises:
        frame.click = AsyncMock(side_effect=click_raises)
    else:
        frame.click = AsyncMock()
    return frame


class TestAcceptCookies:
    async def test_clicks_onetrust_button_when_found(self):
        page = _make_page()
        await accept_cookies(page)
        # Should have attempted to click one of the selectors
        page.click.assert_called()

    async def test_returns_without_error_when_no_banner(self):
        """When both selectors time out, should exit silently."""
        page = _make_page(selector_raises=PlaywrightTimeoutError("timeout"))
        # Should not raise
        await accept_cookies(page)

    async def test_tries_iframe_after_main_page_timeout(self):
        """After main-page selector times out, tries frames."""
        frame = _make_frame()
        page = _make_page(
            selector_raises=PlaywrightTimeoutError("timeout"),
            frames=[frame],
        )
        await accept_cookies(page)
        frame.wait_for_selector.assert_called()

    async def test_accepts_in_iframe_if_main_page_timeout(self):
        """If cookie button is only in an iframe, click happens on the frame."""
        frame = _make_frame()
        page = _make_page(
            selector_raises=PlaywrightTimeoutError("timeout"),
            frames=[frame],
        )
        await accept_cookies(page)
        frame.click.assert_called()

    async def test_stops_after_first_successful_click(self):
        """Once cookies are accepted, remaining selectors are not tried."""
        page = _make_page()
        await accept_cookies(page)
        # click should be called at most once (first selector succeeded)
        assert page.click.call_count <= 1

    async def test_handles_generic_exception_on_selector(self):
        """A non-timeout exception on wait_for_selector is swallowed."""
        page = _make_page(selector_raises=Exception("unexpected"))
        await accept_cookies(page)  # must not raise

    async def test_handles_load_state_timeout(self):
        """PlaywrightTimeoutError from wait_for_load_state is handled."""
        page = _make_page()
        page.wait_for_load_state = AsyncMock(
            side_effect=PlaywrightTimeoutError("timeout")
        )
        await accept_cookies(page)  # must not raise

    async def test_no_frames_when_page_click_succeeds(self):
        """When the main page click works, no frame is accessed."""
        frame = _make_frame()
        page = _make_page(frames=[frame])
        await accept_cookies(page)
        frame.wait_for_selector.assert_not_called()

    async def test_multiple_frames_tried(self):
        """All frames are tried until button found."""
        frame1 = _make_frame(selector_raises=PlaywrightTimeoutError("t"))
        frame2 = _make_frame()
        page = _make_page(
            selector_raises=PlaywrightTimeoutError("t"),
            frames=[frame1, frame2],
        )
        await accept_cookies(page)
        frame1.wait_for_selector.assert_called()
        frame2.wait_for_selector.assert_called()
