"""
Unit tests for workers/watchlist.py, the watchlist check (FR-2).

The database is a small fake that answers the handful of queries a run
makes, the HTTP check is a stub returning FreshnessSignals, and the clock
moves forward only when the run sleeps. Covers AC-6, AC-8, AC-14 and
AC-30, the settings, the gates, decide() and the run loop; and the run's
side of AC-9, AC-10 and AC-34 (back-off, error counter and alerts) and
of FR-2.14 (the 24-hour full scrape).
"""
import inspect
import logging
from datetime import datetime, time, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock
from zoneinfo import ZoneInfo

import pytest

from workers import watchlist
from workers.freshness_audit import FreshnessSignal
from workers.task_handlers import TASK_HANDLERS, watchlist_check_handler
from workers.watchlist import (
    BACKED_OFF,
    BLOCKED,
    DAILY_CAP_REACHED,
    MAX_RUN_REACHED,
    OUTSIDE_ACTIVE_HOURS,
    PAYLOAD_KEYS,
    QUIET_WINDOW,
    SCRAPER_RUNNING,
    TARGETED_SCRAPE_PRIORITY,
    CheckSettings,
    decide,
    in_active_hours,
    in_quiet_window,
    london_day_start,
    run_watchlist_check,
)

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]

LONDON = ZoneInfo("Europe/London")


def london(*args) -> datetime:
    return datetime(*args, tzinfo=LONDON).astimezone(timezone.utc)


def _signal(listing_id="L1", **kwargs):
    defaults = dict(
        listing_id=listing_id,
        http_status=200,
        removed=False,
        current_price=300000,
        current_status_text="",
        error=None,
    )
    defaults.update(kwargs)
    return FreshnessSignal(**defaults)


def _candidate(listing_id="L1", status=None, price=300000):
    return {
        "listing_id": listing_id,
        "latest_price": price,
        "latest_status_name": status,
        "last_checked_at": None,
        "dwelling_id": 7,
    }


# ---------------------------------------------------------------------------
# A fake database, clock and HTTP check
# ---------------------------------------------------------------------------


class FakeDB:
    """Answers the queries a run makes. `scraper_in_flight` may be a
    callable, so a test can start or finish a scraper task mid-run."""

    def __init__(self, due=(), waiting=(), schedules=(), scraper_in_flight=False, requests_today=0,
                 full_scrape=(), blocked_at=None, check_errors=None):
        self.due = list(due)
        self.waiting = list(waiting)
        self.schedules = list(schedules)
        self.scraper_in_flight = scraper_in_flight
        self.requests_today = requests_today
        self.full_scrape = list(full_scrape)       # FR-2.14: not fully scraped for 24 hours
        self.blocked_at = blocked_at               # NFR-2: end of the last refused run
        self.check_errors = dict(check_errors or {})   # FR-2.13, kept apart from `executed`
        self.push_log = {}                         # event_key -> title, all pending
        self.executed = []

    async def fetch(self, sql, *args):
        if "listing_scrapes" in sql:
            return [{"listing_id": x} for x in self.full_scrape]
        if "v_listing_latest" in sql:
            return self.due
        if "scrape_status = 'idle'" in sql:
            return [{"listing_id": x} for x in self.waiting]
        if "FROM scheduled_tasks" in sql:
            return self.schedules
        if "INSERT INTO push_log" in sql:
            new = [k for k in args[0] if k not in self.push_log]
            self.push_log.update({k: t for k, t in zip(args[0], args[1]) if k in new})
            return [{"event_key": k} for k in new]
        raise AssertionError(f"unexpected fetch: {sql}")

    async def fetchval(self, sql, *args):
        if "max(processed_at)" in sql:
            return self.blocked_at
        if "processed_events" in sql:
            return self.requests_today
        if "task_queue" in sql:
            flight = self.scraper_in_flight
            return flight() if callable(flight) else flight
        if "check_errors + 1" in sql:
            self.check_errors[args[0]] = self.check_errors.get(args[0], 0) + 1
            return self.check_errors[args[0]]
        if "FROM push_log" in sql:
            return any(k.split(":", 1)[0] + ":" in args[0] for k in self.push_log)
        raise AssertionError(f"unexpected fetchval: {sql}")

    async def fetchrow(self, sql, *args):
        return None     # record_checked_agent(): no listings row

    async def execute(self, sql, *args):
        if "check_errors = 0" in sql:
            cleared = self.check_errors.pop(args[0], 0)
            return f"UPDATE {1 if cleared else 0}"
        self.executed.append((" ".join(sql.split()), args))
        return "UPDATE 1"

    def updates_for(self, listing_id):
        return [sql for sql, args in self.executed if args and args[0] == listing_id]


class _Acquire:
    def __init__(self, conn):
        self.conn = conn

    async def __aenter__(self):
        return self.conn

    async def __aexit__(self, *exc):
        return False


def _pool(db):
    pool = MagicMock()
    pool.acquire = MagicMock(side_effect=lambda: _Acquire(db))
    pool.close = AsyncMock()
    return pool


class Clock:
    """Starts at `start`; moves forward only when the run sleeps."""

    def __init__(self, start):
        self.now = start
        self.sleeps = []

    def __call__(self):
        return self.now

    async def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += timedelta(seconds=seconds)


def _fetch(signals):
    """A stub HTTP check: signals maps listing ID to its FreshnessSignal."""
    calls = []

    async def fetch(listing_id):
        calls.append(listing_id)
        return signals[listing_id]

    fetch.calls = calls
    return fetch


@pytest.fixture
def run(monkeypatch):
    """Run one check against a FakeDB; returns (stats, enqueue mock)."""

    async def _run(db, clock, fetch, settings=None, push=None):
        monkeypatch.setattr(watchlist.asyncpg, "create_pool", AsyncMock(return_value=_pool(db)))
        enqueue = AsyncMock(return_value=501)
        stats = await run_watchlist_check(
            settings or CheckSettings(), fetch=fetch, clock=clock, sleep=clock.sleep, enqueue=enqueue,
            push=push or AsyncMock(return_value={"sent": 0}),
        )
        return stats, enqueue

    return _run


TUESDAY_10AM = london(2026, 11, 17, 10, 0)


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------


class TestCheckSettings:
    def test_empty_payload_gives_the_defaults(self):
        settings = CheckSettings.from_payload({})
        assert settings == CheckSettings()
        assert (settings.active_from, settings.active_until) == (time(7), time(21))
        assert (settings.quiet_before, settings.quiet_after) == (timedelta(minutes=30), timedelta(minutes=30))
        assert (settings.max_delay_seconds, settings.daily_request_cap) == (120, 300)
        assert CheckSettings.from_payload(None) == CheckSettings()

    def test_every_key_can_be_set(self):
        settings = CheckSettings.from_payload({
            "active_from": "08:30", "active_until": "20:00",
            "quiet_before_minutes": 45, "quiet_after_minutes": 15,
            "max_delay_seconds": 0, "daily_request_cap": 50, "max_run_minutes": 20,
        })
        assert settings == CheckSettings(
            active_from=time(8, 30), active_until=time(20),
            quiet_before=timedelta(minutes=45), quiet_after=timedelta(minutes=15),
            max_delay_seconds=0, daily_request_cap=50, max_run=timedelta(minutes=20),
        )

    def test_phase_6_keys(self):
        settings = CheckSettings.from_payload(
            {"backoff_hours": 2, "check_failing_after": 3, "full_scrape_hours": 12})
        assert (settings.backoff, settings.check_failing_after, settings.full_scrape_every) == (
            timedelta(hours=2), 3, timedelta(hours=12))
        assert (CheckSettings().backoff, CheckSettings().check_failing_after,
                CheckSettings().full_scrape_every) == (timedelta(hours=6), 5, timedelta(hours=24))

    def test_the_payload_keys_and_their_defaults(self):
        """FR-10.6: the settings routes list these keys with these defaults."""
        defaults = {key: entry.default for key, entry in PAYLOAD_KEYS.items()}
        assert defaults == {
            "active_from": "07:00", "active_until": "21:00", "quiet_before_minutes": 30,
            "quiet_after_minutes": 30, "max_delay_seconds": 120, "daily_request_cap": 300,
            "max_run_minutes": 60, "backoff_hours": 6, "check_failing_after": 5, "full_scrape_hours": 24,
        }
        assert CheckSettings.from_payload(defaults) == CheckSettings()
        assert {e.field for e in PAYLOAD_KEYS.values()} == set(CheckSettings.__dataclass_fields__)

    @pytest.mark.parametrize("key, value, stored", [
        ("active_from", "08:30:00", "08:30"),
        ("quiet_before_minutes", 7.5, 7.5),
        ("backoff_hours", 1.5, 1.5),
        ("max_delay_seconds", 30.0, 30),
        ("daily_request_cap", 150.0, 150),
    ])
    def test_a_payload_value_is_written_as_the_check_reads_it(self, key, value, stored):
        entry = PAYLOAD_KEYS[key]
        assert entry.dump(entry.parse(value)) == stored

    def test_check_failing_after_must_be_positive(self):
        with pytest.raises(ValueError, match="check_failing_after"):
            CheckSettings.from_payload({"check_failing_after": 0})

    @pytest.mark.parametrize("payload", [
        {"daily_cap": 100},                              # unknown key
        {"daily_request_cap": -1},
        {"daily_request_cap": 2.5},
        {"daily_request_cap": True},
        {"max_delay_seconds": -5},
        {"active_from": "7am"},
        {"active_from": "21:00", "active_until": "07:00"},
    ])
    def test_bad_payload_is_refused(self, payload):
        with pytest.raises(ValueError):
            CheckSettings.from_payload(payload)


# ---------------------------------------------------------------------------
# Gates
# ---------------------------------------------------------------------------


class TestActiveHours:
    @pytest.mark.parametrize("when, active", [
        (london(2026, 11, 17, 6, 59), False),
        (london(2026, 11, 17, 7, 0), True),
        (london(2026, 11, 17, 20, 59), True),
        (london(2026, 11, 17, 21, 0), False),
        (london(2026, 11, 17, 23, 0), False),
        # Summer time: 06:30 UTC is 07:30 in London, 20:30 UTC is 21:30.
        (datetime(2026, 7, 1, 6, 30, tzinfo=timezone.utc), True),
        (datetime(2026, 7, 1, 20, 30, tzinfo=timezone.utc), False),
        # Winter: 06:30 UTC is 06:30 in London.
        (datetime(2026, 1, 15, 6, 30, tzinfo=timezone.utc), False),
    ])
    def test_hours_are_london_time(self, when, active):
        assert in_active_hours(when, CheckSettings()) is active

    def test_day_starts_at_london_midnight(self):
        assert london_day_start(datetime(2026, 7, 1, 10, tzinfo=timezone.utc)) == datetime(
            2026, 6, 30, 23, tzinfo=timezone.utc)
        assert london_day_start(datetime(2026, 1, 15, 10, tzinfo=timezone.utc)) == datetime(
            2026, 1, 15, 0, tzinfo=timezone.utc)


class TestQuietWindow:
    DAILY = london(2026, 11, 17, 14, 0)

    @pytest.mark.parametrize("minutes, quiet", [
        (-31, False), (-30, True), (-10, True), (0, True), (29, True), (30, False),
    ])
    def test_around_next_run(self, minutes, quiet):
        schedules = [{"next_run_at": self.DAILY, "last_run_at": self.DAILY - timedelta(days=1)}]
        now = self.DAILY + timedelta(minutes=minutes)
        assert in_quiet_window(now, schedules, CheckSettings()) is quiet

    @pytest.mark.parametrize("minutes, quiet", [(1, True), (29, True), (30, False)])
    def test_after_the_scheduler_started_the_scrape(self, minutes, quiet):
        fired = self.DAILY + timedelta(seconds=40)
        schedules = [{"next_run_at": self.DAILY + timedelta(days=1), "last_run_at": fired}]
        assert in_quiet_window(fired + timedelta(minutes=minutes), schedules, CheckSettings()) is quiet

    def test_stopped_scheduler_does_not_silence_the_watchlist(self):
        schedules = [{"next_run_at": self.DAILY - timedelta(days=2), "last_run_at": None}]
        assert in_quiet_window(self.DAILY, schedules, CheckSettings()) is False

    def test_margins_are_configurable(self):
        schedules = [{"next_run_at": self.DAILY, "last_run_at": None}]
        settings = CheckSettings(quiet_before=timedelta(minutes=60))
        assert in_quiet_window(self.DAILY - timedelta(minutes=50), schedules, settings) is True


# ---------------------------------------------------------------------------
# decide()
# ---------------------------------------------------------------------------


class TestDecide:
    async def test_ac6_same_price_and_status_only_refreshes_last_checked_at(self):
        db = FakeDB()

        outcome = await decide(db, _candidate(status="SOLD STC"),
                               _signal(current_status_text="SOLD_STC"))

        assert outcome == "unchanged"
        assert db.updates_for("L1") == ["UPDATE listing_state SET last_checked_at = now() WHERE listing_id = $1"]

    async def test_price_drift_marks_the_listing_idle(self):
        db = FakeDB()
        assert await decide(db, _candidate(), _signal(current_price=280000)) == "re_queued_drift"
        assert "scrape_status = 'idle'" in db.updates_for("L1")[0]

    async def test_removal_of_a_live_listing_marks_it_idle(self):
        db = FakeDB()
        assert await decide(db, _candidate(), _signal(removed=True, http_status=410)) == "re_queued_removed"
        assert "scrape_status = 'idle'" in db.updates_for("L1")[0]

    async def test_error_writes_nothing(self, caplog):
        db = FakeDB()
        with caplog.at_level(logging.WARNING, logger="workers.watchlist"):
            outcome = await decide(db, _candidate(), _signal(http_status=503, error="HTTP 503"))
        assert outcome == "errors"
        assert db.executed == []
        assert any("checked again on the next run" in r.getMessage() for r in caplog.records)

    async def test_fr216_unreadable_live_page_is_an_error_not_unchanged(self, caplog):
        db = FakeDB()
        signal = _signal(current_price=None, current_status_text=None, unreadable=True)
        with caplog.at_level(logging.WARNING, logger="workers.watchlist"):
            assert await decide(db, _candidate(), signal) == "errors"
        assert db.executed == []
        assert any("read no price or status" in r.getMessage() for r in caplog.records)

    async def test_unreadable_removed_page_is_still_a_removal(self):
        db = FakeDB()
        signal = _signal(removed=True, current_price=None, current_status_text=None, unreadable=True)
        assert await decide(db, _candidate(), signal) == "re_queued_removed"

    async def test_fr28_off_market_listing_still_removed_is_unchanged(self):
        db = FakeDB()
        outcome = await decide(db, _candidate(status="OFF THE MARKET", price=None),
                               _signal(removed=True, http_status=410, current_price=None))
        assert outcome == "unchanged"
        assert db.updates_for("L1") == ["UPDATE listing_state SET last_checked_at = now() WHERE listing_id = $1"]

    async def test_fr28_off_market_listing_live_again_is_revived(self):
        db = FakeDB()
        outcome = await decide(db, _candidate(status="OFF THE MARKET", price=None), _signal())
        assert outcome == "revived"
        assert "scrape_status = 'idle'" in db.updates_for("L1")[0]


# ---------------------------------------------------------------------------
# The run
# ---------------------------------------------------------------------------


class TestRunGates:
    async def test_ac8_nothing_at_23_00_then_checked_after_07_00(self, run):
        db = FakeDB(due=[_candidate()])
        fetch = _fetch({"L1": _signal()})

        stats, enqueue = await run(db, Clock(london(2026, 11, 17, 23, 0)), fetch)
        assert stats["skipped"] == OUTSIDE_ACTIVE_HOURS
        assert fetch.calls == [] and db.executed == []
        enqueue.assert_not_awaited()

        stats, _ = await run(db, Clock(london(2026, 11, 18, 7, 0)), fetch)
        assert stats["skipped"] is None
        assert (stats["checked"], fetch.calls) == (1, ["L1"])

    async def test_ac14_quiet_window_then_the_drift_is_found_after_it(self, run):
        daily = TUESDAY_10AM + timedelta(minutes=10)
        db = FakeDB(due=[_candidate()], schedules=[{"next_run_at": daily, "last_run_at": None}])
        fetch = _fetch({"L1": _signal(current_price=280000)})

        stats, enqueue = await run(db, Clock(TUESDAY_10AM), fetch)
        assert stats["skipped"] == QUIET_WINDOW
        assert fetch.calls == [] and db.executed == []
        enqueue.assert_not_awaited()

        # The scheduler started the daily scrape and moved next_run_at on.
        db.schedules = [{"next_run_at": daily + timedelta(days=1), "last_run_at": daily}]
        stats, enqueue = await run(db, Clock(daily + timedelta(minutes=31)), fetch)
        assert stats["re_queued_drift"] == 1
        enqueue.assert_awaited_once_with("scraper", {"listing_ids": ["L1"]}, priority=TARGETED_SCRAPE_PRIORITY)
        assert stats["scraper_task_id"] == 501 and stats["targeted"] == 1

    async def test_ac30_skipped_while_a_scraper_task_is_claimed(self, run):
        db = FakeDB(due=[_candidate()], scraper_in_flight=True)
        fetch = _fetch({"L1": _signal()})

        stats, enqueue = await run(db, Clock(TUESDAY_10AM), fetch)
        assert stats["skipped"] == SCRAPER_RUNNING
        assert fetch.calls == [] and db.executed == []
        enqueue.assert_not_awaited()

        db.scraper_in_flight = False
        stats, _ = await run(db, Clock(TUESDAY_10AM + timedelta(minutes=15)), fetch)
        assert stats["skipped"] is None and stats["checked"] == 1

    async def test_skipped_once_the_daily_cap_is_spent(self, run):
        db = FakeDB(due=[_candidate()], requests_today=300)
        fetch = _fetch({"L1": _signal()})

        stats, _ = await run(db, Clock(TUESDAY_10AM), fetch)

        assert stats["skipped"] == DAILY_CAP_REACHED and fetch.calls == []

    async def test_skip_is_logged_with_its_reason(self, run, caplog):
        with caplog.at_level(logging.INFO, logger="workers.watchlist"):
            await run(FakeDB(), Clock(london(2026, 11, 17, 5, 0)), _fetch({}))
        record = next(r for r in caplog.records if r.getMessage() == "Watchlist check skipped")
        assert record.reason == OUTSIDE_ACTIVE_HOURS


class TestRunLoop:
    async def test_one_at_a_time_with_a_random_pause_between_requests(self, run):
        db = FakeDB(due=[_candidate("L1"), _candidate("L2"), _candidate("L3")])
        fetch = _fetch({x: _signal(x) for x in ("L1", "L2", "L3")})
        clock = Clock(TUESDAY_10AM)

        stats, enqueue = await run(db, clock, fetch)

        assert fetch.calls == ["L1", "L2", "L3"]
        assert len(clock.sleeps) == 2 and all(0 <= s <= 120 for s in clock.sleeps)
        assert (stats["checked"], stats["unchanged"]) == (3, 3)
        enqueue.assert_not_awaited()

    async def test_one_targeted_scrape_for_everything_that_changed(self, run):
        db = FakeDB(
            due=[_candidate("L1"), _candidate("L2"), _candidate("L3", status="OFF THE MARKET", price=None),
                 _candidate("L4")],
            waiting=["L9", "L2"],
        )
        fetch = _fetch({
            "L1": _signal("L1", current_price=280000),
            "L2": _signal("L2", removed=True, http_status=410),
            "L3": _signal("L3"),
            "L4": _signal("L4"),
        })

        stats, enqueue = await run(db, Clock(TUESDAY_10AM), fetch)

        assert (stats["re_queued_drift"], stats["re_queued_removed"], stats["revived"], stats["unchanged"]) == (
            1, 1, 1, 1)
        # Waiting listings first, each listing once, one task at high priority.
        enqueue.assert_awaited_once_with(
            "scraper", {"listing_ids": ["L9", "L2", "L1", "L3"]}, priority=TARGETED_SCRAPE_PRIORITY)
        assert stats["targeted"] == 4

    async def test_waiting_listings_are_scraped_with_nothing_due(self, run):
        stats, enqueue = await run(FakeDB(waiting=["L9"]), Clock(TUESDAY_10AM), _fetch({}))
        enqueue.assert_awaited_once_with("scraper", {"listing_ids": ["L9"]}, priority=TARGETED_SCRAPE_PRIORITY)
        assert stats["checked"] == 0

    async def test_unreadable_page_counts_as_error_and_changes_nothing(self, run):
        db = FakeDB(due=[_candidate()])
        fetch = _fetch({"L1": _signal(current_price=None, current_status_text=None, unreadable=True)})

        stats, enqueue = await run(db, Clock(TUESDAY_10AM), fetch)

        assert (stats["errors"], stats["unreadable"], stats["unchanged"]) == (1, 1, 0)
        assert db.executed == []
        enqueue.assert_not_awaited()

    async def test_cap_reached_mid_run_stops_and_still_scrapes_what_changed(self, run, caplog):
        db = FakeDB(due=[_candidate("L1"), _candidate("L2")], requests_today=299)
        fetch = _fetch({"L1": _signal("L1", current_price=1), "L2": _signal("L2")})

        with caplog.at_level(logging.WARNING, logger="workers.watchlist"):
            stats, enqueue = await run(db, Clock(TUESDAY_10AM), fetch)

        assert fetch.calls == ["L1"]
        assert stats["stopped"] == DAILY_CAP_REACHED
        enqueue.assert_awaited_once()
        assert any(getattr(r, "reason", None) == DAILY_CAP_REACHED for r in caplog.records)

    async def test_scraper_started_mid_run_stops_the_run_and_the_targeted_scrape(self, run):
        state = {"in_flight": False}
        db = FakeDB(due=[_candidate("L1"), _candidate("L2")], scraper_in_flight=lambda: state["in_flight"])

        async def fetch(listing_id):
            state["in_flight"] = True       # the daily scrape starts after the first request
            return _signal(listing_id, current_price=1)

        stats, enqueue = await run(db, Clock(TUESDAY_10AM), fetch)

        assert (stats["checked"], stats["stopped"]) == (1, SCRAPER_RUNNING)
        # L1 stays idle; the scrape that is running, or the next check, takes it.
        assert "scrape_status = 'idle'" in db.updates_for("L1")[0]
        enqueue.assert_not_awaited()

    async def test_run_reaching_the_quiet_window_stops(self, run, monkeypatch):
        # The window opens a minute after the run starts; the pause after
        # the first request (120 s) crosses into it.
        daily = TUESDAY_10AM + timedelta(minutes=31)
        db = FakeDB(due=[_candidate("L1"), _candidate("L2")],
                    schedules=[{"next_run_at": daily, "last_run_at": None}])
        fetch = _fetch({"L1": _signal("L1", current_price=1), "L2": _signal("L2")})
        monkeypatch.setattr(watchlist.random, "uniform", lambda low, high: high)

        stats, enqueue = await run(db, Clock(TUESDAY_10AM), fetch)

        assert (fetch.calls, stats["stopped"]) == (["L1"], QUIET_WINDOW)
        enqueue.assert_not_awaited()     # L1 stays idle for the daily scrape

    async def test_403_stops_the_run(self, run, caplog):
        db = FakeDB(due=[_candidate("L1"), _candidate("L2")])
        fetch = _fetch({"L1": _signal("L1", http_status=403, error="HTTP 403"), "L2": _signal("L2")})

        with caplog.at_level(logging.WARNING, logger="workers.watchlist"):
            stats, _ = await run(db, Clock(TUESDAY_10AM), fetch)

        assert (fetch.calls, stats["stopped"], stats["errors"]) == (["L1"], BLOCKED, 1)
        assert db.executed == []

    async def test_long_run_stops_and_leaves_the_rest_due(self, run):
        db = FakeDB(due=[_candidate(f"L{i}") for i in range(5)])
        fetch = _fetch({f"L{i}": _signal(f"L{i}") for i in range(5)})

        stats, _ = await run(db, Clock(TUESDAY_10AM), fetch,
                             CheckSettings(max_delay_seconds=0, max_run=timedelta(0)))

        assert (stats["checked"], stats["stopped"]) == (1, MAX_RUN_REACHED)

    async def test_summary_is_logged(self, run, caplog):
        db = FakeDB(due=[_candidate()])
        with caplog.at_level(logging.INFO, logger="workers.watchlist"):
            await run(db, Clock(TUESDAY_10AM), _fetch({"L1": _signal()}))

        checked = next(r for r in caplog.records if r.getMessage() == "Watchlist listing checked")
        assert (checked.listing_id, checked.outcome, checked.dwelling_id) == ("L1", "unchanged", 7)
        assert isinstance(checked.duration_ms, int)
        summary = next(r for r in caplog.records if r.getMessage() == "Watchlist check complete")
        assert (summary.checked, summary.unchanged, summary.errors) == (1, 1, 0)

    async def test_agent_read_by_the_check_is_recorded(self, run, monkeypatch):
        recorded = AsyncMock(return_value=True)
        monkeypatch.setattr(watchlist, "record_agent", recorded)
        db = FakeDB(due=[_candidate()])
        signal = _signal(branch_id=6443, branch_name="Parkers, Woodley")

        stats, _ = await run(db, Clock(TUESDAY_10AM), _fetch({"L1": signal}))

        assert stats["agents_recorded"] == 1
        assert recorded.await_args.args[1] is signal


# ---------------------------------------------------------------------------
# Handler
# ---------------------------------------------------------------------------


class TestHandler:
    def test_registered(self):
        assert inspect.iscoroutinefunction(watchlist_check_handler)
        assert TASK_HANDLERS["watchlist_check"] is watchlist_check_handler

    async def test_passes_the_payload_settings_and_returns_the_counters(self, monkeypatch):
        fake = AsyncMock(return_value={"checked": 2, "skipped": None})
        monkeypatch.setattr(watchlist, "run_watchlist_check", fake)

        result = await watchlist_check_handler({"daily_request_cap": 100})

        assert result == {"status": "success", "checked": 2, "skipped": None}
        assert fake.await_args.args[0].daily_request_cap == 100

    async def test_bad_payload_fails_the_task(self, monkeypatch):
        monkeypatch.setattr(watchlist, "run_watchlist_check", AsyncMock())
        with pytest.raises(ValueError):
            await watchlist_check_handler({"no_such_setting": 1})


# ---------------------------------------------------------------------------
# Hardening: back-off, error counter, alerts, 24-hour full scrape
# (FR-2.13, FR-2.14, NFR-2; the run's side of AC-9, AC-10 and AC-34)
# ---------------------------------------------------------------------------


class TestBackoff:
    async def test_ac9_403_pauses_alerts_once_and_starts_no_scrape(self, run):
        db = FakeDB(due=[_candidate("L1"), _candidate("L2")], waiting=["L9"], full_scrape=["L2"])
        fetch = _fetch({"L1": _signal("L1", http_status=403, error="HTTP 403"), "L2": _signal("L2")})
        push = AsyncMock(return_value={"sent": 1})

        stats, enqueue = await run(db, Clock(TUESDAY_10AM), fetch, push=push)

        assert (fetch.calls, stats["stopped"], stats["backoff_alert"]) == (["L1"], BLOCKED, True)
        assert list(db.push_log) == ["backoff:20261117T1600Z:403"]
        assert db.check_errors == {}            # Rightmove refusing us is not the listing's fault
        enqueue.assert_not_awaited()            # L9 and L2 stay waiting
        push.assert_awaited_once()
        assert stats["push"] == {"sent": 1}

    async def test_ac9_no_run_for_six_hours(self, run):
        blocked_at = TUESDAY_10AM
        db = FakeDB(due=[_candidate()], blocked_at=blocked_at)
        fetch = _fetch({"L1": _signal()})

        stats, enqueue = await run(db, Clock(blocked_at + timedelta(hours=5, minutes=59)), fetch)

        assert stats["skipped"] == BACKED_OFF and fetch.calls == [] and db.executed == []
        enqueue.assert_not_awaited()

    async def test_the_pause_length_comes_from_the_settings(self, run):
        db = FakeDB(due=[_candidate()], blocked_at=TUESDAY_10AM)
        stats, _ = await run(db, Clock(TUESDAY_10AM + timedelta(hours=1)), _fetch({"L1": _signal()}),
                             CheckSettings(backoff=timedelta(0)))
        assert stats["skipped"] is None and stats["checked"] == 1


class TestErrorCounter:
    async def test_ac10_five_errors_in_a_row_raise_one_alert(self, run):
        db = FakeDB(due=[_candidate()])
        fetch = _fetch({"L1": _signal(http_status=500, error="HTTP 500", current_price=None)})
        push = AsyncMock(return_value={"sent": 1})
        clock = Clock(TUESDAY_10AM)

        for n in range(1, 7):
            stats, enqueue = await run(db, clock, fetch, push=push)
            assert (stats["errors"], db.check_errors["L1"]) == (1, n)
            assert stats["check_failing_alerts"] == (1 if n == 5 else 0)
            clock.now += timedelta(minutes=15)

        assert db.executed == []                        # no state change
        enqueue.assert_not_awaited()
        assert list(db.push_log) == ["check_failing:L1:2026-11-17"]
        assert push.await_count == 2                    # the pending alert goes out with each run

        # The next London day, still failing: one more alert.
        clock.now = london(2026, 11, 18, 9, 0)
        stats, _ = await run(db, clock, fetch, push=push)
        assert stats["check_failing_alerts"] == 1 and "check_failing:L1:2026-11-18" in db.push_log

    async def test_ac34_unreadable_page_counts_too(self, run):
        db = FakeDB(due=[_candidate()], check_errors={"L1": 4})
        fetch = _fetch({"L1": _signal(current_price=None, current_status_text=None, unreadable=True)})

        stats, _ = await run(db, Clock(TUESDAY_10AM), fetch)

        assert (stats["errors"], stats["unreadable"], stats["check_failing_alerts"]) == (1, 1, 1)
        assert db.executed == []

    async def test_a_check_that_works_ends_the_run_of_errors(self, run):
        db = FakeDB(due=[_candidate()], check_errors={"L1": 4})
        await run(db, Clock(TUESDAY_10AM), _fetch({"L1": _signal()}))
        assert db.check_errors == {}

    async def test_no_alert_no_push(self, run):
        push = AsyncMock()
        await run(FakeDB(due=[_candidate()]), Clock(TUESDAY_10AM), _fetch({"L1": _signal()}), push=push)
        push.assert_not_awaited()


class TestFullScrape:
    async def test_fr214_stale_live_listings_join_the_targeted_scrape(self, run):
        db = FakeDB(due=[_candidate("L1")], waiting=["L9"], full_scrape=["L1", "L5", "L9"])
        fetch = _fetch({"L1": _signal("L1", current_price=1)})

        stats, enqueue = await run(db, Clock(TUESDAY_10AM), fetch)

        enqueue.assert_awaited_once_with(
            "scraper", {"listing_ids": ["L9", "L1", "L5"]}, priority=TARGETED_SCRAPE_PRIORITY)
        assert (stats["full_scrapes"], stats["targeted"]) == (1, 3)

    async def test_ac12_nothing_stale_nothing_added(self, run):
        db = FakeDB(due=[_candidate("L1"), _candidate("L2")])
        fetch = _fetch({"L1": _signal("L1", current_price=1), "L2": _signal("L2")})

        stats, enqueue = await run(db, Clock(TUESDAY_10AM), fetch)

        enqueue.assert_awaited_once_with("scraper", {"listing_ids": ["L1"]}, priority=TARGETED_SCRAPE_PRIORITY)
        assert stats["full_scrapes"] == 0

    async def test_full_scrape_alone_starts_a_scrape(self, run):
        stats, enqueue = await run(FakeDB(full_scrape=["L5"]), Clock(TUESDAY_10AM), _fetch({}))
        enqueue.assert_awaited_once_with("scraper", {"listing_ids": ["L5"]}, priority=TARGETED_SCRAPE_PRIORITY)
