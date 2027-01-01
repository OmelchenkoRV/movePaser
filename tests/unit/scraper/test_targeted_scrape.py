"""
Targeted scrape (phase 2: FR-2.9, FR-2.10, AC-12).

A scraper task with listing_ids scrapes exactly those listings, runs no
URL discovery and triggers neither geocoding nor a task chain. A task
without listing_ids behaves as before.
"""
import logging
from unittest.mock import AsyncMock, MagicMock

import pytest

import scraper.run_v2_pom as run_v2_pom
from scraper.run_v2_pom import run_phases
from scraper.services.scraper_service import ScraperService
from workers.task_handlers import _parse_listing_ids, scraper_handler

pytestmark = [pytest.mark.unit]

CONFIGS = [{"url": "https://search/1", "name": "Reading"},
           {"url": "https://search/2", "name": "Reading-2-bed-semis"}]


def _scraper():
    scraper = MagicMock()
    scraper.discover_urls = AsyncMock(return_value=["a", "b"])
    scraper.smart_scrape = AsyncMock(return_value={"total_checked": 1})
    return scraper


@pytest.mark.asyncio
class TestRunPhases:
    async def test_ac12_targeted_run_does_no_url_discovery(self):
        scraper = _scraper()

        stats = await run_phases(scraper, CONFIGS, None, ["95439672"])

        scraper.discover_urls.assert_not_awaited()
        scraper.smart_scrape.assert_awaited_once_with(max_properties=None, listing_ids=["95439672"])
        assert stats == {"total_checked": 1}

    async def test_daily_run_discovers_every_search_then_scrapes_the_idle_pool(self):
        scraper = _scraper()

        await run_phases(scraper, CONFIGS, 50, None)

        assert [c.args[0] for c in scraper.discover_urls.await_args_list] == ["https://search/1", "https://search/2"]
        assert [c.kwargs["search"] for c in scraper.discover_urls.await_args_list] == ["Reading", "Reading-2-bed-semis"]
        scraper.smart_scrape.assert_awaited_once_with(max_properties=50)


@pytest.mark.asyncio
async def test_a_search_is_on_record_before_its_listings_are_stored():
    """Stored first, they would pass for listings of before, and a quiet
    search's would be in the email."""
    calls = []
    state = MagicMock()
    state.note_search = AsyncMock(side_effect=lambda *a: calls.append(a))
    state.insert_discovered_urls_with_hash = AsyncMock(
        side_effect=lambda cards: calls.append("stored") or {"inserted": 1, "reset": 0, "skipped": 0})
    page = MagicMock(load_search_page=AsyncMock(), has_property_cards=AsyncMock(return_value=True),
                     get_property_cards=AsyncMock(side_effect=[[("111", "u", 300000, None)], []]))
    service = ScraperService(search_page=page, detail_page=MagicMock(), db=MagicMock(),
                             state_service=state, scrapes_service=MagicMock())
    await service.discover_urls("https://search/2", search="Reading-2-bed-semis")
    assert calls == [("Reading-2-bed-semis", ["111"]), "stored"]


def _service(rows):
    state = MagicMock()
    state.recover_crashed_scrapes = AsyncMock(return_value=0)
    state.get_properties_by_ids = AsyncMock(return_value=rows)
    state.get_properties_to_check = AsyncMock(return_value=[])
    service = ScraperService(
        search_page=MagicMock(), detail_page=MagicMock(), db=MagicMock(),
        state_service=state, scrapes_service=MagicMock(),
    )
    service._scrape_property = AsyncMock(return_value={"no_change": True})
    return service, state


@pytest.mark.asyncio
class TestSmartScrapeTargeted:
    async def test_ac12_visits_only_the_given_listings(self):
        rows = [{"listing_id": "1", "url": "u1"}, {"listing_id": "2", "url": "u2"}]
        service, state = _service(rows)

        stats = await service.smart_scrape(listing_ids=["1", "2"])

        state.get_properties_by_ids.assert_awaited_once_with(["1", "2"])
        state.get_properties_to_check.assert_not_awaited()
        assert [c.args[2]["listing_id"] for c in service._scrape_property.await_args_list] == ["1", "2"]
        assert stats["total_checked"] == 2 and stats["no_change"] == 2

    async def test_listings_not_in_listing_state_are_logged_and_skipped(self, caplog):
        service, _ = _service([{"listing_id": "1", "url": "u1"}])

        with caplog.at_level(logging.WARNING, logger="scraper.services.scraper_service"):
            stats = await service.smart_scrape(listing_ids=["1", "999"])

        assert stats["total_checked"] == 1
        assert any("not in listing_state" in r.getMessage() and r.listing_ids == "999" for r in caplog.records)

    async def test_max_properties_still_caps_a_targeted_run(self):
        rows = [{"listing_id": str(i), "url": f"u{i}"} for i in range(5)]
        service, _ = _service(rows)

        stats = await service.smart_scrape(max_properties=2, listing_ids=[r["listing_id"] for r in rows])

        assert stats["total_checked"] == 2

    async def test_daily_run_still_uses_the_idle_pool(self):
        service, state = _service([])

        await service.smart_scrape(max_properties=10)

        state.get_properties_to_check.assert_awaited_once_with(limit=10)
        state.get_properties_by_ids.assert_not_awaited()


class TestParseListingIds:
    @pytest.mark.parametrize("value, expected", [
        (None, None),
        ([], []),
        (["95439672", 95372238], ["95439672", "95372238"]),
        ([" 95439672 ", "95439672"], ["95439672"]),        # trimmed, duplicates dropped
    ])
    def test_valid(self, value, expected):
        assert _parse_listing_ids(value) == expected

    @pytest.mark.parametrize("value", ["95439672", ["abc"], [True], [None], {"id": 1}])
    def test_invalid(self, value):
        with pytest.raises(ValueError):
            _parse_listing_ids(value)


@pytest.fixture
def handler_env(monkeypatch):
    main = AsyncMock(return_value={"total_checked": 1, "inserted": 1})
    enqueue = AsyncMock(return_value=77)
    complete = AsyncMock()
    monkeypatch.setattr(run_v2_pom, "main", main)
    import workers.scheduler
    import workers.task_queue
    monkeypatch.setattr(workers.task_queue, "enqueue_task", enqueue)
    monkeypatch.setattr(workers.scheduler, "handle_task_completion", complete)
    return main, enqueue, complete


@pytest.mark.asyncio
class TestScraperHandler:
    @pytest.mark.parametrize("task_id, auto_trigger", [(None, None), (None, True), (12, True), (12, None)])
    async def test_fr210_targeted_scrape_triggers_no_geocoding_and_no_chain(self, handler_env, task_id, auto_trigger):
        main, enqueue, complete = handler_env
        payload = {"listing_ids": ["95439672"]}
        if auto_trigger is not None:
            payload["auto_trigger_geocoding"] = auto_trigger

        result = await scraper_handler(payload, task_id=task_id)

        main.assert_awaited_once_with(max_properties=None, listing_ids=["95439672"])
        enqueue.assert_not_awaited()
        complete.assert_not_awaited()
        assert result["targeted"] is True and result["status"] == "success"

    async def test_daily_task_in_a_chain_hands_over_to_the_chain(self, handler_env):
        main, enqueue, complete = handler_env

        result = await scraper_handler({}, task_id=12)

        main.assert_awaited_once_with(max_properties=None, listing_ids=None)
        enqueue.assert_not_awaited()
        complete.assert_awaited_once_with(12)
        assert "targeted" not in result

    async def test_daily_run_outside_a_chain_queues_geocoding(self, handler_env):
        main, enqueue, complete = handler_env

        result = await scraper_handler({"max_properties": 50}, task_id=None)

        main.assert_awaited_once_with(max_properties=50, listing_ids=None)
        enqueue.assert_awaited_once_with("geocoding", {"auto_trigger_email": True})
        assert result["geocoding_task_id"] == 77

    async def test_invalid_listing_ids_fail_the_task(self, handler_env):
        main, _, _ = handler_env
        with pytest.raises(ValueError):
            await scraper_handler({"listing_ids": "95439672"}, task_id=1)
        main.assert_not_awaited()
