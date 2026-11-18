"""
Unit tests for the push_log event keys of the watchlist alerts
(FR-2.13, NFR-2), and the step that rebuilds an alert from its key.
"""
from datetime import date, datetime, timezone
from unittest.mock import AsyncMock

import pytest

from db.repositories.push_log import (
    ALERT_PREFIXES, PUSHED_PREFIXES, backoff_key, check_failing_key, check_failing_listing, parse_backoff_key,
)
from workers.push.step import _alert_messages, _send_order

pytestmark = pytest.mark.unit


def test_check_failing_key_is_one_per_listing_and_day():
    key = check_failing_key("94253073", date(2026, 11, 18))
    assert key == "check_failing:94253073:2026-11-18"
    assert check_failing_listing(key) == "94253073"


def test_backoff_key_round_trip():
    until = datetime(2026, 11, 18, 15, 15, 42, tzinfo=timezone.utc)
    key = backoff_key(until, 429)
    assert key == "backoff:20261118T1515Z:429"
    assert parse_backoff_key(key) == {"event_key": key, "until": until.replace(second=0), "http_status": 429}


@pytest.mark.parametrize("key", ["snapshot:x", "backoff:soon:403"])
def test_other_keys_are_not_backoffs(key):
    assert parse_backoff_key(key) is None


def test_alerts_are_pushed_kinds():
    assert set(ALERT_PREFIXES) <= set(PUSHED_PREFIXES)


@pytest.mark.asyncio
async def test_alert_messages_rebuilds_both_kinds_and_drops_recovered_checks():
    watchlist = AsyncMock()
    watchlist.failing_check_events = AsyncMock(return_value=[
        dict(listing_id="1", check_errors=6, street="Tyle Road", display_address=None, agent=None, hot=False),
    ])
    keys = ["check_failing:1:2026-11-17", "check_failing:1:2026-11-18", "check_failing:2:2026-11-18",
            "backoff:20261118T1515Z:403", "snapshot:abc"]
    events, messages = {}, {}

    await _alert_messages(watchlist, keys, events, messages)

    watchlist.failing_check_events.assert_awaited_once_with(["1", "2"])
    assert sorted(messages) == ["backoff:20261118T1515Z:403", "check_failing:1:2026-11-17",
                                "check_failing:1:2026-11-18"]
    assert messages["check_failing:1:2026-11-18"].title == "Watchlist: Tyle Road, checks failing"
    assert events["check_failing:1:2026-11-18"]["event_key"] == "check_failing:1:2026-11-18"
    assert messages["backoff:20261118T1515Z:403"].title == "Watchlist paused: Rightmove returned HTTP 403"


def test_send_order_puts_alerts_after_matches():
    events = {
        "backoff:20261118T1515Z:403": {"until": None},
        "match:1:2:POSSIBLE": {"updated_at": "2026-11-18 10:00"},
        "snapshot:a": {"created_at": "2026-11-18 11:00"},
    }
    keys = sorted([*events, "snapshot:gone"], key=_send_order(events))
    assert keys == ["snapshot:gone", "snapshot:a", "match:1:2:POSSIBLE", "backoff:20261118T1515Z:403"]
