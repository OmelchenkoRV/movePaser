"""
Unit tests for workers/push/step.py configuration and for the push step's
place in scraper_handler (FR-5.1, FR-5.9, FR-5.10, AC-26).
"""
import logging
from unittest.mock import AsyncMock, patch

import pytest

from workers.push import step
from workers.push.step import PushSettings, run_push_step
from workers.task_handlers import scraper_handler

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


def test_settings_come_from_the_environment(monkeypatch):
    monkeypatch.setenv("NTFY_URL", "http://ntfy")
    monkeypatch.setenv("NTFY_TOPIC", " movepaser-watchlist ")
    monkeypatch.setenv("NTFY_TOKEN", "")
    assert PushSettings.from_env() == PushSettings("http://ntfy", "movepaser-watchlist", None)


async def test_ac26_no_topic_means_no_push_and_a_warning(monkeypatch, caplog):
    create_pool = AsyncMock()
    monkeypatch.setattr(step.asyncpg, "create_pool", create_pool)

    with caplog.at_level(logging.WARNING, logger="workers.push.step"):
        stats = await run_push_step(PushSettings(url="http://ntfy", topic=None, token="tk_x"))

    assert stats["skipped"] == "ntfy_topic_not_set" and stats["sent"] == 0
    create_pool.assert_not_awaited()       # not even the database is touched
    assert any("NTFY_TOPIC is not set" in r.getMessage() for r in caplog.records)


async def test_no_url_means_no_push(monkeypatch):
    monkeypatch.setattr(step.asyncpg, "create_pool", AsyncMock())
    stats = await run_push_step(PushSettings(url=None, topic="t", token=None))
    assert stats["skipped"] == "ntfy_url_not_set"


class TestScraperHandlerRunsThePushStep:
    @pytest.fixture
    def scrape(self, monkeypatch):
        monkeypatch.setattr("scraper.run_v2_pom.main", AsyncMock(return_value={"checked": 1}))

    @pytest.mark.parametrize("payload", [{"listing_ids": ["1"]}, {"auto_trigger_geocoding": False}])
    async def test_after_targeted_and_daily_scrapes(self, scrape, payload):
        push = AsyncMock(return_value={"sent": 1})
        with patch("workers.push.run_push_step", push):
            result = await scraper_handler(payload, task_id=None)

        push.assert_awaited_once()
        assert result["status"] == "success" and result["push"] == {"sent": 1}

    async def test_fr59_a_push_failure_never_fails_the_scrape(self, scrape, caplog):
        with patch("workers.push.run_push_step", AsyncMock(side_effect=RuntimeError("db down"))):
            with caplog.at_level(logging.WARNING, logger="workers.task_handlers"):
                result = await scraper_handler({"listing_ids": ["1"]}, task_id=None)

        assert result["status"] == "success"
        assert result["push"] == {"error": "RuntimeError: db down"}
        assert any("Push step failed" in r.getMessage() for r in caplog.records)
