"""
Unit tests for scraper/run_v2_pom.py

Covers print_summary() which contains testable pure logic.
main() is an integration entry-point and is not unit-tested here.
"""
import pytest
from unittest.mock import MagicMock, AsyncMock
from scraper.run_v2_pom import print_summary

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _state_service():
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


# ---------------------------------------------------------------------------
# print_summary
# ---------------------------------------------------------------------------

class TestPrintSummary:
    def test_runs_without_error_empty_results(self, capsys):
        print_summary([], 0, _state_service())
        out = capsys.readouterr().out
        assert "SCRAPING COMPLETE" in out

    def test_shows_stats_from_single_result(self, capsys):
        results = [{"inserted": 6, "skipped": 1, "errors": 1, "no_change": 3, "total_checked": 11}]
        print_summary(results, 3, _state_service())
        out = capsys.readouterr().out
        assert "6" in out   # inserted
        assert "1" in out   # errors
        assert "11" in out  # total_checked

    def test_shows_search_url_count(self, capsys):
        results = [{"inserted": 0, "skipped": 0, "errors": 0, "no_change": 0, "total_checked": 0}]
        print_summary(results, 3, _state_service())
        out = capsys.readouterr().out
        assert "3" in out  # total_searches shown in Phase 1 line

    def test_handles_missing_keys_gracefully(self, capsys):
        """Results dicts with missing keys should default to 0."""
        results = [{}]
        print_summary(results, 1, _state_service())
        out = capsys.readouterr().out
        assert "SCRAPING COMPLETE" in out
