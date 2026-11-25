"""
Freshness audit against saved real Rightmove listing pages (AC-35).

The pages in tests/fixtures/rightmove/ were downloaded on 17 Nov 2026 with
a browser User-Agent, the same way check_property() fetches them, and are
kept gzipped and unmodified. See tests/fixtures/rightmove/README.md for how
to refresh them when Rightmove changes its page format.
"""
import asyncio
import gzip
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from workers.freshness_audit import (
    ListingPage,
    check_property,
    decide_and_apply,
    detect_removal,
    read_listing_page,
)


pytestmark = [pytest.mark.unit, pytest.mark.asyncio]

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "rightmove"

# The normalised names production loads from `statuses`.
KNOWN_STATUSES = frozenset({"SOLDSTC", "UNDEROFFER", "RESERVED"})

# The size: "Ask agent" on three pages, which give an empty sizings list
# (FR-4.14); 928 sq ft over 86 sq m for three bedrooms, and 1,101 sq ft
# over 102 sq m for four. Each page lists one floorplan (FR-7.15).
FLOORPLANS = {
    "sold_stc": "https://media.rightmove.co.uk/property-floorplan/8da16c016/94556889/8da16c016c439871b59dc39d567b6fd3.jpeg",
    "under_offer": "https://media.rightmove.co.uk/property-floorplan/8d21d9ead/94510578/8d21d9ead14dc8755d6badb2b748d280.jpeg",
    "reserved": "https://media.rightmove.co.uk/property-floorplan/817308281/173702435/81730828121650d3e6b93c3ab25edb83.jpeg",
    "available": "https://media.rightmove.co.uk/property-floorplan/4531146e0/94253073/4531146e075107103dee6af661076398.png",
    "removed": "https://media.rightmove.co.uk/property-floorplan/a16be90a9/93801438/a16be90a9a63c7fb26e752a2d36e2408.jpeg",
}
EXPECTED_PAGES = {
    "sold_stc": ListingPage(350000, ["SOLD_STC"], 6443, "Parkers, Woodley", None, True,
                            [FLOORPLANS["sold_stc"]]),
    "under_offer": ListingPage(300000, ["UNDER_OFFER"], 119512, "Winkworth, Reading", None, True,
                               [FLOORPLANS["under_offer"]]),
    "reserved": ListingPage(
        400000, ["RESERVED"], 146192, "Savills New Homes, Thames Valley & West New Homes", 1101, True,
        [FLOORPLANS["reserved"]],
    ),
    "available": ListingPage(360000, [], 12227, "Romans, Reading", 928, True, [FLOORPLANS["available"]]),
    # Removed by the agent. Rightmove served it with HTTP 410, which the
    # audit treats as removed without reading the body; the body still
    # carries the last data and the banner, which covers removed pages
    # served with 200.
    "removed": ListingPage(350000, [], 245048, "Colubrid, Chelmsford", None, True, [FLOORPLANS["removed"]]),
}

EXPECTED_STATUS = {
    "sold_stc": "SOLD_STC",
    "under_offer": "UNDER_OFFER",
    "reserved": "RESERVED",
    "available": "",
    "removed": "",
}


def load_page(name: str) -> str:
    return gzip.decompress((FIXTURES / f"{name}.html.gz").read_bytes()).decode("utf-8")


class _Response:
    def __init__(self, text: str):
        self.status = 200
        self._text = text

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def text(self):
        return self._text


async def check_saved_page(name: str):
    session = MagicMock()
    session.get = MagicMock(return_value=_Response(load_page(name)))
    return await check_property(
        session, name, asyncio.Semaphore(1), known_statuses=KNOWN_STATUSES,
    )


def _conn():
    conn = MagicMock()
    conn.execute = AsyncMock()
    return conn


@pytest.mark.parametrize("name", sorted(EXPECTED_PAGES))
def test_read_listing_page(name):
    assert read_listing_page(load_page(name)) == EXPECTED_PAGES[name]


@pytest.mark.parametrize("name", sorted(EXPECTED_PAGES))
def test_legacy_property_data_is_gone(name):
    """The defect behind FR-2.17: the old parser's source is not served."""
    assert "window.PAGE_MODEL.propertyData" not in load_page(name)


@pytest.mark.parametrize("name", sorted(EXPECTED_PAGES))
def test_removal_detected_only_on_removed_page(name):
    assert detect_removal(load_page(name)) is (name == "removed")


@pytest.mark.parametrize("name", sorted(EXPECTED_STATUS))
async def test_check_property_reads_saved_page(name):
    signal = await check_saved_page(name)

    expected = EXPECTED_PAGES[name]
    assert signal.error is None
    assert signal.unreadable is False
    assert signal.current_price == expected.price
    assert signal.current_status_text == EXPECTED_STATUS[name]
    assert signal.branch_id == expected.branch_id
    assert signal.branch_name == expected.branch_name
    assert (signal.size, signal.size_read) == (expected.size, expected.size_read)
    assert signal.floorplans == expected.floorplans
    assert signal.removed is (name == "removed")


async def test_ac35_sold_stc_page_with_different_stored_price_requeues_for_drift():
    """AC-35: saved Sold STC page + stored snapshot with a different price
    -> the check returns the price, Sold STC and the branch ID, and the
    listing is re-queued for drift."""
    signal = await check_saved_page("sold_stc")
    candidate = {
        "listing_id": "sold_stc",
        "latest_price": 365000,
        "latest_status_name": "SOLD STC",
        "last_checked_at": None,
    }

    outcome = await decide_and_apply(_conn(), candidate, signal)

    assert signal.current_price == 350000
    assert signal.current_status_text == "SOLD_STC"
    assert signal.branch_id == 6443
    assert outcome == "re_queued_drift"


async def test_sold_stc_page_matching_snapshot_is_unchanged():
    """No false drift: tag SOLD_STC equals stored 'SOLD STC'."""
    signal = await check_saved_page("sold_stc")
    candidate = {
        "listing_id": "sold_stc",
        "latest_price": 350000,
        "latest_status_name": "SOLD STC",
        "last_checked_at": None,
    }

    assert await decide_and_apply(_conn(), candidate, signal) == "unchanged"


async def test_available_page_matching_snapshot_is_unchanged():
    """No tag = available, which equals a stored NULL status."""
    signal = await check_saved_page("available")
    candidate = {
        "listing_id": "available",
        "latest_price": 360000,
        "latest_status_name": None,
        "last_checked_at": None,
    }

    assert await decide_and_apply(_conn(), candidate, signal) == "unchanged"


async def test_status_change_on_saved_page_requeues_for_drift():
    """Stored available, page now Under Offer at the same price."""
    signal = await check_saved_page("under_offer")
    candidate = {
        "listing_id": "under_offer",
        "latest_price": 300000,
        "latest_status_name": None,
        "last_checked_at": None,
    }

    assert await decide_and_apply(_conn(), candidate, signal) == "re_queued_drift"


async def test_removed_page_requeues_as_removed():
    signal = await check_saved_page("removed")
    candidate = {
        "listing_id": "removed",
        "latest_price": 350000,
        "latest_status_name": None,
        "last_checked_at": None,
    }

    assert await decide_and_apply(_conn(), candidate, signal) == "re_queued_removed"


async def test_removed_page_as_served_with_410():
    """How Rightmove actually served the removed page: 410 is enough."""
    response = _Response(load_page("removed"))
    response.status = 410
    session = MagicMock()
    session.get = MagicMock(return_value=response)

    signal = await check_property(
        session, "removed", asyncio.Semaphore(1), known_statuses=KNOWN_STATUSES,
    )

    assert signal.removed is True
    assert signal.http_status == 410
