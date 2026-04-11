"""
Unit tests for scraper/run_v2_pom.py

Covers process_search() and print_summary() which contain
testable pure/orchestration logic. main() is an integration
entry-point and is not unit-tested here.
"""
import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from scraper.run_v2_pom import process_search, print_summary

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_scraper(discovered=None, smart_stats=None):
    """Return a mock ScraperService."""
    scraper = MagicMock()
    scraper.discover_urls = AsyncMock(return_value=discovered or [])
    scraper.smart_scrape = AsyncMock(return_value=smart_stats or {
        "inserted": 0,
        "skipped": 0,
        "errors": 0,
        "no_change": 0,
        "total_checked": 0,
    })
    return scraper


def _make_config(url="https://example.com/search", description="Test Search"):
    return {"url": url, "description": description}


# ---------------------------------------------------------------------------
# process_search
# ---------------------------------------------------------------------------

class TestProcessSearch:
    async def test_calls_discover_urls_with_config_url(self):
        scraper = _make_scraper()
        config = _make_config(url="https://test.url/search")
        await process_search(scraper, config, 1, 1)
        scraper.discover_urls.assert_awaited_once_with("https://test.url/search")

    async def test_calls_smart_scrape(self):
        scraper = _make_scraper()
        await process_search(scraper, _make_config(), 1, 1)
        scraper.smart_scrape.assert_awaited_once()

    async def test_returns_stats_dict(self):
        expected = {"inserted": 3, "skipped": 1, "errors": 0, "no_change": 5, "total_checked": 9}
        scraper = _make_scraper(discovered=[("a", "u1"), ("b", "u2")], smart_stats=expected)
        result = await process_search(scraper, _make_config(), 1, 1)
        assert result == expected

    async def test_description_fallback_when_missing(self):
        """process_search should not raise if description key is absent."""
        scraper = _make_scraper()
        config = {"url": "https://test.url"}  # no description key
        result = await process_search(scraper, config, 1, 1)
        assert isinstance(result, dict)

    async def test_num_and_total_accepted(self):
        scraper = _make_scraper()
        # Should not raise with various num/total values
        await process_search(scraper, _make_config(), 3, 10)
        scraper.discover_urls.assert_awaited_once()


# ---------------------------------------------------------------------------
# print_summary
# ---------------------------------------------------------------------------

class TestPrintSummary:
    def _state_service(self):
        svc = MagicMock()
        svc.get_stats = AsyncMock(return_value={
            "total_properties": 50,
            "idle": 10,
            "pending": 5,
            "completed": 30,
            "failed": 5,
            "with_hash": 28,
        })
        return svc

    def test_runs_without_error_empty_results(self, capsys):
        print_summary([], 0, self._state_service())
        out = capsys.readouterr().out
        assert "SCRAPING COMPLETE" in out

    def test_aggregates_totals(self, capsys):
        results = [
            {"inserted": 2, "skipped": 1, "errors": 0, "no_change": 3, "total_checked": 6},
            {"inserted": 4, "skipped": 0, "errors": 1, "no_change": 2, "total_checked": 7},
        ]
        print_summary(results, 2, self._state_service())
        out = capsys.readouterr().out
        # total inserted = 6
        assert "6" in out
        # total errors = 1
        assert "1" in out

    def test_shows_search_count(self, capsys):
        results = [{"inserted": 0, "skipped": 0, "errors": 0, "no_change": 0, "total_checked": 0}]
        print_summary(results, 3, self._state_service())
        out = capsys.readouterr().out
        assert "1/3" in out

    def test_handles_missing_keys_gracefully(self, capsys):
        """Results dicts with missing keys should default to 0."""
        results = [{}]
        print_summary(results, 1, self._state_service())
        out = capsys.readouterr().out
        assert "SCRAPING COMPLETE" in out
