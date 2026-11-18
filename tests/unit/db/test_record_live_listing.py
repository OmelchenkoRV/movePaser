"""
Unit tests for DatabaseConnector.record_live_listing() and the scraper's
call to it after a successful save (FR-4.1, FR-9.3, FR-9.4).

The SQL runs against a real database in
tests/integration/test_listings_repository.py.
"""
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

import pytest

from db.database import DatabaseConnector
from scraper.services.scraper_service import ScraperService

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


def _connector(agent_id=17, outcome="created"):
    agents = MagicMock()
    agents.get_or_create = AsyncMock(return_value=agent_id)
    listings = MagicMock()
    listings.record_live_scrape = AsyncMock(return_value=outcome)
    return DatabaseConnector(), agents, listings


class TestRecordLiveListing:
    async def test_agent_is_created_then_the_listing_points_to_it(self):
        connector, agents, listings = _connector()
        with patch.object(DatabaseConnector, "_agents", new_callable=PropertyMock, return_value=agents), \
             patch.object(DatabaseConnector, "_listings", new_callable=PropertyMock, return_value=listings):
            outcome = await connector.record_live_listing(
                "160520009", {"branch_id": "6443", "branch_name": "Parkers, Woodley"},
            )

        assert outcome == "created"
        agents.get_or_create.assert_awaited_once_with("6443", "Parkers, Woodley")
        listings.record_live_scrape.assert_awaited_once_with("160520009", 17)

    @pytest.mark.parametrize("agent", [None, {}, {"branch_id": None, "branch_name": "Name only"}])
    async def test_without_branch_id_no_agent_is_created(self, agent):
        connector, agents, listings = _connector(outcome="no_agent")
        with patch.object(DatabaseConnector, "_agents", new_callable=PropertyMock, return_value=agents), \
             patch.object(DatabaseConnector, "_listings", new_callable=PropertyMock, return_value=listings):
            outcome = await connector.record_live_listing("160520009", agent)

        assert outcome == "no_agent"
        agents.get_or_create.assert_not_awaited()
        listings.record_live_scrape.assert_awaited_once_with("160520009", None)


def _service(db):
    state = MagicMock()
    state.mark_completed = AsyncMock()
    state.mark_failed = AsyncMock()
    scrapes = MagicMock()
    scrapes.record_success = AsyncMock()
    scrapes.record_failure = AsyncMock()
    service = ScraperService(
        search_page=MagicMock(), detail_page=MagicMock(), db=db,
        state_service=state, scrapes_service=scrapes,
    )
    service._queue_images = AsyncMock()
    return service


AGENT = {"branch_id": "6443", "branch_name": "Parkers, Woodley"}


class TestScraperRecordsTheListing:
    @pytest.mark.parametrize("db_status, result_key", [("inserted", "inserted"), ("skipped", "no_change")])
    async def test_every_successful_save_records_the_listing(self, db_status, result_key):
        """Also when nothing changed, so a pre-capture listing gets its
        agent from its next full scrape (AC-23)."""
        db = MagicMock()
        db.insert_property = AsyncMock(return_value=(True, db_status))
        db.record_live_listing = AsyncMock(return_value="agent_set")
        service = _service(db)

        result = await service._handle_changed_property("1", {"agent": AGENT}, 300000, None, "h")

        assert result == {result_key: True}
        db.record_live_listing.assert_awaited_once_with("1", AGENT)

    async def test_failed_save_records_nothing(self):
        db = MagicMock()
        db.insert_property = AsyncMock(return_value=(False, "error"))
        db.record_live_listing = AsyncMock()
        service = _service(db)

        result = await service._handle_changed_property("1", {"agent": AGENT}, 300000, None, "h")

        assert result == {"errors": True}
        db.record_live_listing.assert_not_awaited()

    async def test_a_failure_to_record_does_not_fail_the_scrape(self, caplog):
        db = MagicMock()
        db.insert_property = AsyncMock(return_value=(True, "inserted"))
        db.record_live_listing = AsyncMock(side_effect=RuntimeError("db down"))
        service = _service(db)

        result = await service._handle_changed_property("1", {"agent": AGENT}, 300000, None, "h")

        assert result == {"inserted": True}
        assert any("Could not record the listing" in r.getMessage() for r in caplog.records)

    async def test_removed_listing_gets_no_row(self):
        """A listing first seen already removed gets neither a row nor a
        dwelling (FR-4.1): the removed path never records the listing."""
        db = MagicMock()
        db.get_latest_snapshot = AsyncMock(return_value=None)
        db.insert_property = AsyncMock(return_value=(True, "inserted"))
        db.record_live_listing = AsyncMock()
        service = _service(db)
        service.scrapes_service.record_removed = AsyncMock()
        service.state_service.mark_completed_removed = AsyncMock()

        await service._handle_removed_property("1")

        db.record_live_listing.assert_not_awaited()
