"""
Unit tests for scraper/run_v2_pom.py

Covers log_summary() which contains testable pure logic.
main() is an integration entry-point and is not unit-tested here.

Renamed from `print_summary` when the file was migrated from print()
to structured logging; the assertions moved from `capsys` (stdout
text) to `caplog` (logging records + their structured fields).
"""
import logging

import pytest

from scraper.run_v2_pom import log_summary

pytestmark = [pytest.mark.unit]


# ---------------------------------------------------------------------------
# log_summary
# ---------------------------------------------------------------------------


class TestLogSummary:
    def test_emits_one_info_record_with_empty_results(self, caplog):
        with caplog.at_level(logging.INFO, logger="scraper.run_v2_pom"):
            log_summary([], 0)

        records = [r for r in caplog.records if r.message == "Scraping complete"]
        assert len(records) == 1
        rec = records[0]
        assert rec.levelno == logging.INFO
        assert rec.total_searches == 0
        assert rec.total_checked == 0
        assert rec.inserted == 0
        assert rec.errors == 0

    def test_extra_fields_populated_from_single_result(self, caplog):
        results = [{
            "inserted": 6, "skipped": 1, "errors": 1,
            "no_change": 3, "total_checked": 11,
        }]
        with caplog.at_level(logging.INFO, logger="scraper.run_v2_pom"):
            log_summary(results, 3)

        rec = [r for r in caplog.records if r.message == "Scraping complete"][0]
        assert rec.total_searches == 3
        assert rec.total_checked == 11
        assert rec.no_change == 3
        assert rec.inserted == 6
        assert rec.skipped == 1
        assert rec.errors == 1

    def test_handles_missing_keys_with_zero_defaults(self, caplog):
        """Result dicts missing some keys should fall back to 0, not raise."""
        with caplog.at_level(logging.INFO, logger="scraper.run_v2_pom"):
            log_summary([{}], 1)

        rec = [r for r in caplog.records if r.message == "Scraping complete"][0]
        assert rec.total_searches == 1
        assert rec.total_checked == 0
        assert rec.no_change == 0
        assert rec.inserted == 0
        assert rec.skipped == 0
        assert rec.errors == 0
