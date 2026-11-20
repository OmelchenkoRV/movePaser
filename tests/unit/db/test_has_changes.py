"""
Unit tests for SnapshotRepository.has_changes(): the description flag
check of FR-3.5 beside the existing price, status, offer type and
reduced_on checks (FR-3.1, FR-3.4).
"""
from unittest.mock import AsyncMock, MagicMock

import pytest

from db.repositories.snapshots import SnapshotRepository
from utils.description_flags import DEFAULT_FLAGS, FlagPhrases

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]

LATEST = dict(price=300000, status_id=None, offer_type_id=2, reduced_on=None,
              description="A three bedroom house. No onward chain.")


def _repo(latest, flags=DEFAULT_FLAGS):
    conn = MagicMock()
    conn.fetchrow = AsyncMock(return_value=latest)
    acquire = MagicMock()
    acquire.__aenter__ = AsyncMock(return_value=conn)
    acquire.__aexit__ = AsyncMock(return_value=False)
    pool = MagicMock()
    pool.acquire = MagicMock(return_value=acquire)
    return SnapshotRepository(pool, flags)


def _scraped(**changes):
    data = dict(price=300000, status_id=None, offer_type_id=2, reduced_on=None,
                description="A three bedroom house. No onward chain.")
    data.update(changes)
    return data


async def test_same_data_is_no_change():
    assert await _repo(LATEST).has_changes("L1", _scraped()) is False


async def test_other_description_edits_are_no_change():
    edited = _scraped(description="A lovely three bedroom family house with a garden. NO ONWARD CHAIN.")
    assert await _repo(LATEST).has_changes("L1", edited) is False


async def test_ac13_a_flag_phrase_appearing_is_a_change(caplog):
    with caplog.at_level("INFO", logger="db.repositories.snapshots"):
        changed = await _repo(LATEST).has_changes(
            "L1", _scraped(description="A three bedroom house. No onward chain. Sold at auction."))
    assert changed is True
    record = next(r for r in caplog.records if r.getMessage() == "Property change detected vs. latest snapshot")
    assert record.changes == {"description_flags": {
        "from": ["no onward chain"], "to": ["auction", "no onward chain", "sold at auction"]}}


async def test_a_flag_phrase_going_is_a_change():
    assert await _repo(LATEST).has_changes("L1", _scraped(description="A three bedroom house.")) is True


@pytest.mark.parametrize("stored, scraped", [(None, "Sold at auction."), (LATEST["description"], None)])
async def test_an_unknown_description_is_no_change(stored, scraped):
    assert await _repo({**LATEST, "description": stored}).has_changes("L1", _scraped(description=scraped)) is False


async def test_the_run_s_phrases_decide(caplog):
    """FR-10.4: the scrape passes the phrases it read from app_settings."""
    flags = FlagPhrases.parse(["chain-free"])
    assert await _repo(LATEST, flags).has_changes("L1", _scraped(description="A three bedroom house.")) is False
    with caplog.at_level("INFO", logger="db.repositories.snapshots"):
        assert await _repo(LATEST, flags).has_changes(
            "L1", _scraped(description="A three bedroom house. Chain-free.")) is True
    record = next(r for r in caplog.records if r.getMessage() == "Property change detected vs. latest snapshot")
    assert record.changes == {"description_flags": {"from": [], "to": ["chain-free"]}}


async def test_offer_type_change_still_counts_only_when_known():
    repo = _repo(LATEST)
    assert await repo.has_changes("L1", _scraped(offer_type_id=3)) is True
    assert await repo.has_changes("L1", _scraped(offer_type_id=None)) is False


# FR-3.8: the auction flag

@pytest.mark.parametrize("stored, scraped", [(False, True), (True, False)])
async def test_ac40_the_auction_flag_turning_is_a_change(stored, scraped, caplog):
    with caplog.at_level("INFO", logger="db.repositories.snapshots"):
        changed = await _repo(dict(LATEST, is_auction=stored)).has_changes("L1", _scraped(is_auction=scraped))
    assert changed is True
    record = next(r for r in caplog.records if r.getMessage() == "Property change detected vs. latest snapshot")
    assert record.changes == {"is_auction": {"from": stored, "to": scraped}}


@pytest.mark.parametrize("stored, scraped", [
    (None, True),       # a snapshot from before the flag: filled in, not a change
    (None, False),
    (True, None),       # a page that did not say
    (True, True),
    (False, False),
])
async def test_an_unknown_or_unchanged_auction_flag_is_no_change(stored, scraped):
    latest = dict(LATEST, is_auction=stored)
    assert await _repo(latest).has_changes("L1", _scraped(is_auction=scraped)) is False


async def test_a_stored_row_without_the_column_reads_as_unknown():
    assert await _repo(LATEST).has_changes("L1", _scraped(is_auction=True)) is False
