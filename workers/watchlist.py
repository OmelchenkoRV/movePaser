"""
Watchlist check (FR-2): the 15-minute task that checks every listing of
each watched house with a light HTTP request, and starts one targeted
scrape when something changed.

A run, in order:

1. Gates. Nothing is requested and no state changes while any of these
   holds (FR-2.4, FR-2.11, FR-2.15, NFR-1, NFR-2):
     - the time is outside the active hours, 07:00 to 21:00 London time;
     - a run was stopped by HTTP 403 or 429 in the last 6 hours;
     - today's request cap is spent;
     - the daily scrape's quiet window is open: from 30 minutes before
       the next_run_at of an enabled scraper schedule to 30 minutes
       after it, and for 30 minutes after its last_run_at;
     - a scraper task is pending or claimed.
   The gates are checked again before every request and before the
   targeted scrape is enqueued, because with its pauses a run can last
   most of an hour.
2. The due listings of the watched houses (FR-2.2, FR-2.3), from
   WatchlistRepository.due_listings().
3. One listing at a time (FR-2.5): check_property(), then decide(), then
   a random pause of up to 120 seconds before the next request.
4. One targeted scrape at high priority (FR-2.7, FR-2.9) for the
   listings that drifted, were removed or came back, together with any
   listing of a watched house already waiting idle, and each live listing
   not fully scraped in the last 24 hours (FR-2.14): the light check sees
   only price and status, so a new phrase in the description needs the
   full scrape. A run stopped by a gate leaves its listings idle, so the
   next run (or the daily scrape) still scrapes them.
5. The alerts recorded by the run, sent through the push step (FR-5.9).

Errors are counted per listing in listings.check_errors (FR-2.13): an
error adds one and changes nothing else, any other result sets it back
to zero. From the fifth error in a row, one "check failing" alert is
recorded per listing and London day. A 403 or 429 is not the listing's
fault and is not counted: it stops the run, pauses every run for 6 hours
and records one back-off alert (NFR-2). No targeted scrape starts after
it.

decide() adds two rules to decide_and_apply() of the freshness audit: a
live page that gives neither price nor status is an error, not unchanged
(FR-2.16), and a listing stored as OFF THE MARKET is unchanged while its
page says it was removed and revived when its page is live (FR-2.8).

Each check also stores the listing's agent from the page it read
(FR-9.6), so no request is added for it.

Today's requests are counted from the results of this task's earlier
runs, which the worker keeps in processed_events.
"""
import asyncio
import logging
import random
import time
from dataclasses import dataclass
from datetime import datetime, time as dtime, timedelta, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional

import aiohttp
import asyncpg
from zoneinfo import ZoneInfo

from db.config import DB_CONFIG
from db.repositories.push_log import ALERT_PREFIXES, PushLogRepository, backoff_key, check_failing_key
from db.repositories.watchlist import CHECK_FAILING_AFTER, FULL_SCRAPE_EVERY, WatchlistRepository
from workers.freshness_audit import (
    BROWSER_UA,
    FreshnessSignal,
    _bump_check_timestamp,
    _mark_idle,
    _normalise,
    check_property,
    decide_and_apply,
    fetch_known_statuses,
    record_agent,
)


logger = logging.getLogger(__name__)

LONDON = ZoneInfo("Europe/London")
TASK_TYPE = "watchlist_check"

# Higher than the daily scrape (5), so a targeted scrape is claimed first.
TARGETED_SCRAPE_PRIORITY = 10

# Rightmove refusing us (NFR-2). The run stops at once, every run is
# skipped for the back-off period, and one alert is sent.
BLOCKED_HTTP_STATUSES = frozenset({403, 429})

# Why a run was skipped, or stopped part-way.
OUTSIDE_ACTIVE_HOURS = "outside_active_hours"
DAILY_CAP_REACHED = "daily_cap_reached"
QUIET_WINDOW = "quiet_window"
SCRAPER_RUNNING = "scraper_running"
MAX_RUN_REACHED = "max_run_reached"
BLOCKED = "blocked"
BACKED_OFF = "backed_off"

# Outcomes of decide(): those of decide_and_apply(), plus REVIVED.
RE_QUEUED_REMOVED = "re_queued_removed"
RE_QUEUED_DRIFT = "re_queued_drift"
REVIVED = "revived"
UNCHANGED = "unchanged"
ERRORS = "errors"
OUTCOMES = (RE_QUEUED_REMOVED, RE_QUEUED_DRIFT, REVIVED, UNCHANGED, ERRORS)
# Outcomes that leave the listing idle for the targeted scrape.
SCRAPE_OUTCOMES = frozenset({RE_QUEUED_REMOVED, RE_QUEUED_DRIFT, REVIVED})

_OFF_THE_MARKET = _normalise("OFF THE MARKET")

Fetch = Callable[[str], Awaitable[FreshnessSignal]]
Push = Callable[[], Awaitable[Dict[str, Any]]]


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class CheckSettings:
    """The run's tunables (NFR-8). Each can be set in the schedule row's
    task_payload, under its key in PAYLOAD_KEYS, and the settings routes
    show and change them (api/app_settings.py, FR-10.6). The scheduler
    copies the payload into each task it enqueues, so a change applies
    from the next run."""
    active_from: dtime = dtime(7, 0)
    active_until: dtime = dtime(21, 0)
    quiet_before: timedelta = timedelta(minutes=30)
    quiet_after: timedelta = timedelta(minutes=30)
    max_delay_seconds: float = 120.0
    daily_request_cap: int = 300
    # Stop well before the worker resets a task claimed for 120 minutes;
    # listings not reached stay due for the next run.
    max_run: timedelta = timedelta(minutes=60)
    backoff: timedelta = timedelta(hours=6)                 # NFR-2
    check_failing_after: int = CHECK_FAILING_AFTER          # FR-2.13
    full_scrape_every: timedelta = FULL_SCRAPE_EVERY        # FR-2.14

    @classmethod
    def from_payload(cls, payload: Optional[Dict[str, Any]]) -> "CheckSettings":
        """Settings from a task payload such as
        {"active_from": "07:00", "active_until": "21:00",
         "quiet_before_minutes": 30, "quiet_after_minutes": 30,
         "max_delay_seconds": 120, "daily_request_cap": 300,
         "max_run_minutes": 60, "backoff_hours": 6,
         "check_failing_after": 5, "full_scrape_hours": 24}. Missing
        keys keep their defaults; an unknown key or a bad value raises
        ValueError. The keys are PAYLOAD_KEYS."""
        payload = dict(payload or {})
        unknown = sorted(set(payload) - set(PAYLOAD_KEYS))
        if unknown:
            raise ValueError(f"Unknown watchlist_check settings: {', '.join(unknown)}")
        values = {}
        for key, value in payload.items():
            entry = PAYLOAD_KEYS[key]
            try:
                values[entry.field] = entry.parse(value)
            except (TypeError, ValueError) as e:
                raise ValueError(f"Bad watchlist_check setting {key}={value!r}: {e}") from None
        settings = cls(**values)
        if settings.active_from >= settings.active_until:
            raise ValueError("active_from must be earlier than active_until")
        return settings


def _parse_clock(value: Any) -> dtime:
    return dtime.fromisoformat(str(value))


def _parse_non_negative(value: Any) -> float:
    if isinstance(value, bool):
        raise ValueError("not a number")
    number = float(value)
    if number < 0:
        raise ValueError("must not be negative")
    return number


def _parse_minutes(value: Any) -> timedelta:
    return timedelta(minutes=_parse_non_negative(value))


def _parse_hours(value: Any) -> timedelta:
    return timedelta(hours=_parse_non_negative(value))


def _parse_positive_count(value: Any) -> int:
    count = _parse_count(value)
    if count < 1:
        raise ValueError("must be at least 1")
    return count


def _parse_count(value: Any) -> int:
    if isinstance(value, bool) or int(value) != value:
        raise ValueError("not a whole number")
    if value < 0:
        raise ValueError("must not be negative")
    return int(value)


def _dump_number(value: float) -> Any:
    return int(value) if float(value).is_integer() else value


def _dump_clock(value: dtime) -> str:
    return value.isoformat(timespec="minutes" if not value.second else "seconds")


def _dump_minutes(value: timedelta) -> Any:
    return _dump_number(value.total_seconds() / 60)


def _dump_hours(value: timedelta) -> Any:
    return _dump_number(value.total_seconds() / 3600)


@dataclass(frozen=True)
class PayloadKey:
    """One key of the schedule's task_payload: the CheckSettings field it
    sets, how it is read and written, and what it does (FR-10.5, FR-10.6)."""
    field: str
    parse: Callable[[Any], Any]
    dump: Callable[[Any], Any]
    description: str

    @property
    def default(self) -> Any:
        return self.dump(getattr(CheckSettings(), self.field))


PAYLOAD_KEYS: Dict[str, PayloadKey] = {
    "active_from": PayloadKey(
        "active_from", _parse_clock, _dump_clock,
        "London time from which the check runs, as HH:MM."),
    "active_until": PayloadKey(
        "active_until", _parse_clock, _dump_clock,
        "London time until which the check runs, as HH:MM; later than active_from."),
    "quiet_before_minutes": PayloadKey(
        "quiet_before", _parse_minutes, _dump_minutes,
        "Minutes before the daily scrape is due in which the check does nothing."),
    "quiet_after_minutes": PayloadKey(
        "quiet_after", _parse_minutes, _dump_minutes,
        "Minutes after the daily scrape is due, and after it started, in which the check does nothing."),
    "max_delay_seconds": PayloadKey(
        "max_delay_seconds", _parse_non_negative, _dump_number,
        "Longest random pause between two requests, in seconds."),
    "daily_request_cap": PayloadKey(
        "daily_request_cap", _parse_count, int,
        "Requests the check may make to Rightmove in a London day."),
    "max_run_minutes": PayloadKey(
        "max_run", _parse_minutes, _dump_minutes,
        "Minutes after which a run stops; the listings it did not reach stay due."),
    "backoff_hours": PayloadKey(
        "backoff", _parse_hours, _dump_hours,
        "Hours every run is skipped after Rightmove refused a check with 403 or 429 (NFR-2)."),
    "check_failing_after": PayloadKey(
        "check_failing_after", _parse_positive_count, int,
        "Errors in a row after which a listing's check is failing and one alert a day is sent (FR-2.13)."),
    "full_scrape_hours": PayloadKey(
        "full_scrape_every", _parse_hours, _dump_hours,
        "Hours after which a live listing gets a full scrape, so a new phrase in its description is "
        "seen (FR-2.14)."),
}


# ---------------------------------------------------------------------------
# Gates
# ---------------------------------------------------------------------------


def in_active_hours(now: datetime, settings: CheckSettings) -> bool:
    """FR-2.4, NFR-7: the hours are London wall-clock time, so they move
    with the clocks."""
    local = now.astimezone(LONDON).time()
    return settings.active_from <= local < settings.active_until


def in_quiet_window(
    now: datetime,
    schedules: List[Dict[str, Any]],
    settings: CheckSettings,
) -> bool:
    """FR-2.11: around each enabled scraper schedule's run.

    The window opens quiet_before ahead of next_run_at. When the scheduler
    starts the scrape it sets last_run_at and moves next_run_at to the
    next day, so the window then lasts until quiet_after past last_run_at.
    It also closes quiet_after past next_run_at, so a scheduler that is
    stopped (next_run_at stuck in the past) cannot silence the watchlist
    for good. A scrape that runs longer is covered by the scraper-task
    gate (FR-2.15).
    """
    for schedule in schedules:
        next_run = schedule.get("next_run_at")
        last_run = schedule.get("last_run_at")
        if next_run is not None and next_run - settings.quiet_before <= now < next_run + settings.quiet_after:
            return True
        if last_run is not None and last_run <= now < last_run + settings.quiet_after:
            return True
    return False


def london_day_start(now: datetime) -> datetime:
    """Midnight London time at the start of `now`'s day, in UTC."""
    local = now.astimezone(LONDON)
    midnight = datetime(local.year, local.month, local.day, tzinfo=LONDON)
    return midnight.astimezone(timezone.utc)


async def fetch_scraper_schedules(conn: asyncpg.Connection) -> List[Dict[str, Any]]:
    rows = await conn.fetch(
        """SELECT name, next_run_at, last_run_at
           FROM scheduled_tasks
           WHERE task_type = 'scraper' AND enabled"""
    )
    return [dict(r) for r in rows]


async def scraper_task_in_flight(conn: asyncpg.Connection) -> bool:
    """FR-2.15: the daily scrape running long, a manual run, or the
    targeted scrape of an earlier check."""
    return await conn.fetchval(
        """SELECT EXISTS (
               SELECT 1 FROM task_queue
               WHERE task_type = 'scraper' AND status IN ('pending', 'claimed')
           )"""
    )


async def requests_today(conn: asyncpg.Connection, now: datetime) -> int:
    """NFR-1: light requests made by this task's runs since midnight
    London time, from the results the worker stores in processed_events."""
    return await conn.fetchval(
        """SELECT COALESCE(SUM((event_payload -> 'result' ->> 'checked')::int), 0)
           FROM processed_events
           WHERE event_type = $1
             AND processing_status = 'success'
             AND processed_at >= $2""",
        TASK_TYPE,
        london_day_start(now),
    )


async def last_block(conn: asyncpg.Connection, now: datetime, within: timedelta) -> Optional[datetime]:
    """NFR-2: when the latest run that Rightmove refused (403 or 429)
    ended, if within `within` before `now`. Read from the results the
    worker stores in processed_events."""
    return await conn.fetchval(
        """SELECT max(processed_at)
           FROM processed_events
           WHERE event_type = $1
             AND processing_status = 'success'
             AND event_payload -> 'result' ->> 'stopped' = $2
             AND processed_at >  $3::timestamptz - $4::interval
             AND processed_at <= $3::timestamptz""",
        TASK_TYPE,
        BLOCKED,
        now,
        within,
    )


async def closed_gate(
    conn: asyncpg.Connection,
    now: datetime,
    settings: CheckSettings,
    requests_used: int,
) -> Optional[str]:
    """The first gate that stops a check at `now`, or None when all are
    open. requests_used is today's count including the current run."""
    if not in_active_hours(now, settings):
        return OUTSIDE_ACTIVE_HOURS
    if settings.backoff and await last_block(conn, now, settings.backoff) is not None:
        return BACKED_OFF
    if requests_used >= settings.daily_request_cap:
        return DAILY_CAP_REACHED
    if in_quiet_window(now, await fetch_scraper_schedules(conn), settings):
        return QUIET_WINDOW
    if await scraper_task_in_flight(conn):
        return SCRAPER_RUNNING
    return None


# ---------------------------------------------------------------------------
# Decision
# ---------------------------------------------------------------------------


async def decide(
    conn: asyncpg.Connection,
    candidate: Dict[str, Any],
    signal: FreshnessSignal,
) -> str:
    """Apply one light check of a watched listing; returns an OUTCOMES value.

    An error, or a live page with neither price nor status (FR-2.16),
    writes nothing, so the listing stays due and is checked on the next
    run. A listing stored as OFF THE MARKET is unchanged while its page
    says removed and revived when the page is live (FR-2.8): it is marked
    idle for the targeted scrape. Everything else is decide_and_apply().
    """
    listing_id = candidate["listing_id"]

    if signal.error is not None:
        logger.warning(
            "Watchlist check failed; the listing is checked again on the next run",
            extra={"listing_id": listing_id, "http_status": signal.http_status, "error": signal.error},
        )
        return ERRORS

    if not signal.removed and signal.unreadable:
        logger.warning(
            "Watchlist check read no price or status; counted as an error",
            extra={"listing_id": listing_id, "http_status": signal.http_status},
        )
        return ERRORS

    if _normalise(candidate.get("latest_status_name")) == _OFF_THE_MARKET:
        if signal.removed:
            await _bump_check_timestamp(conn, listing_id)
            return UNCHANGED
        await _mark_idle(conn, listing_id)
        logger.info(
            "Off-market listing is live again, re-queued for a scrape",
            extra={
                "listing_id": listing_id,
                "new_price": signal.current_price,
                "new_status": signal.current_status_text,
            },
        )
        return REVIVED

    return await decide_and_apply(conn, candidate, signal)


# ---------------------------------------------------------------------------
# Run
# ---------------------------------------------------------------------------


def _new_stats() -> Dict[str, Any]:
    stats: Dict[str, Any] = {"due": 0, "checked": 0}
    stats.update({outcome: 0 for outcome in OUTCOMES})
    stats.update({
        "unreadable": 0,
        "agents_recorded": 0,
        "check_failing_alerts": 0,
        "backoff_alert": False,
        "full_scrapes": 0,
        "targeted": 0,
        "scraper_task_id": None,
        "skipped": None,
        "stopped": None,
        "push": None,
    })
    return stats


class _Run:
    """One watchlist check run. See the module docstring."""

    def __init__(
        self,
        pool: asyncpg.Pool,
        settings: CheckSettings,
        fetch: Optional[Fetch],
        clock: Callable[[], datetime],
        sleep: Callable[[float], Awaitable[Any]],
        enqueue: Callable[..., Awaitable[Optional[int]]],
        push: Push,
    ):
        self.pool = pool
        self.watchlist = WatchlistRepository(pool)
        self.push = push
        self.settings = settings
        self.fetch = fetch
        self.clock = clock
        self.sleep = sleep
        self.enqueue = enqueue
        self.stats = _new_stats()
        self.requests_before = 0

    async def gate(self, now: datetime, requests_used: int) -> Optional[str]:
        async with self.pool.acquire() as conn:
            return await closed_gate(conn, now, self.settings, requests_used)

    async def run(self) -> Dict[str, Any]:
        started = self.clock()
        async with self.pool.acquire() as conn:
            self.requests_before = await requests_today(conn, started)
        reason = await self.gate(started, self.requests_before)
        if reason is not None:
            self.stats["skipped"] = reason
            logger.info(
                "Watchlist check skipped",
                extra={"reason": reason, "requests_today": self.requests_before},
            )
            return self.stats

        due = await self.watchlist.due_listings(started)
        to_scrape = await self.watchlist.waiting_listings()
        full_scrape = await self.watchlist.full_scrape_due(started, self.settings.full_scrape_every)
        self.stats["due"] = len(due)

        if due:
            if self.fetch is not None:
                await self.check_all(due, self.fetch, started, to_scrape)
            else:
                async with self.pool.acquire() as conn:
                    known_statuses = await fetch_known_statuses(conn)
                headers = {"User-Agent": BROWSER_UA, "Accept": "text/html,application/xhtml+xml"}
                async with aiohttp.ClientSession(headers=headers) as session:
                    one_at_a_time = asyncio.Semaphore(1)

                    async def fetch(listing_id: str) -> FreshnessSignal:
                        return await check_property(
                            session, listing_id, one_at_a_time, known_statuses=known_statuses,
                        )

                    await self.check_all(due, fetch, started, to_scrape)

        # FR-2.14, after the listings that changed.
        listing_ids = list(dict.fromkeys(to_scrape))
        self.stats["full_scrapes"] = len([x for x in full_scrape if x not in listing_ids])
        await self.start_targeted_scrape(list(dict.fromkeys(listing_ids + full_scrape)))
        await self.send_alerts()

        logger.info(
            "Watchlist check complete",
            extra={k: v for k, v in self.stats.items() if v is not None},
        )
        return self.stats

    async def check_all(
        self,
        due: List[Dict[str, Any]],
        fetch: Fetch,
        started: datetime,
        to_scrape: List[str],
    ) -> None:
        for index, candidate in enumerate(due):
            if index:
                await self.sleep(random.uniform(0, self.settings.max_delay_seconds))
                now = self.clock()
                if now - started >= self.settings.max_run:
                    self.stop(MAX_RUN_REACHED, len(due) - index)
                    return
                reason = await self.gate(now, self.requests_before + self.stats["checked"])
                if reason is not None:
                    self.stop(reason, len(due) - index)
                    return

            listing_id = candidate["listing_id"]
            began = time.monotonic()
            signal = await fetch(listing_id)
            async with self.pool.acquire() as conn:
                outcome = await decide(conn, candidate, signal)
            blocked = signal.http_status in BLOCKED_HTTP_STATUSES
            if outcome == ERRORS and not blocked:
                await self.count_error(listing_id)
            elif outcome != ERRORS:
                await self.watchlist.clear_check_errors(listing_id)
            if await record_agent(self.pool, signal):
                self.stats["agents_recorded"] += 1

            self.stats["checked"] += 1
            self.stats[outcome] += 1
            if signal.error is None and not signal.removed and signal.unreadable:
                self.stats["unreadable"] += 1
            if outcome in SCRAPE_OUTCOMES:
                to_scrape.append(listing_id)
            logger.info(
                "Watchlist listing checked",
                extra={
                    "listing_id": listing_id,
                    "dwelling_id": candidate.get("dwelling_id"),
                    "outcome": outcome,
                    "http_status": signal.http_status,
                    "duration_ms": int((time.monotonic() - began) * 1000),
                },
            )

            if blocked:
                self.stop(BLOCKED, len(due) - index - 1, http_status=signal.http_status)
                await self.record_backoff(signal.http_status)
                return

    async def record_alert(self, event_key: str, title: str) -> bool:
        """Record an alert as a pending push_log row; False when the same
        key was recorded before (one alert per key)."""
        async with self.pool.acquire() as conn:
            return bool(await PushLogRepository(conn).record([(event_key, title)]))

    async def count_error(self, listing_id: str) -> None:
        """FR-2.13: one more error in a row; from the threshold on, one
        "check failing" alert per London day."""
        errors = await self.watchlist.record_check_error(listing_id)
        if errors < self.settings.check_failing_after:
            return
        day = self.clock().astimezone(LONDON).date()
        if await self.record_alert(check_failing_key(listing_id, day), f"Watchlist: checks failing, listing {listing_id}"):
            self.stats["check_failing_alerts"] += 1
            logger.warning(
                "Watchlist checks of a listing keep failing; alert recorded",
                extra={"listing_id": listing_id, "check_errors": errors},
            )

    async def record_backoff(self, http_status: int) -> None:
        """NFR-2: one alert for the pause that starts now."""
        until = self.clock() + self.settings.backoff
        if await self.record_alert(backoff_key(until, http_status),
                                   f"Watchlist paused: Rightmove returned HTTP {http_status}"):
            self.stats["backoff_alert"] = True
        logger.warning(
            "Watchlist checks paused after Rightmove refused a request",
            extra={"http_status": http_status, "until": until.isoformat()},
        )

    async def send_alerts(self) -> None:
        """Run the push step when an alert waits, this run's or one an
        earlier push step could not send. The push step sends any other
        pending push with it."""
        async with self.pool.acquire() as conn:
            if not await PushLogRepository(conn).has_pending(ALERT_PREFIXES):
                return
        self.stats["push"] = await self.push()

    def stop(self, reason: str, not_checked: int, **extra: Any) -> None:
        self.stats["stopped"] = reason
        level = logging.WARNING if reason in (BLOCKED, DAILY_CAP_REACHED, MAX_RUN_REACHED) else logging.INFO
        logger.log(
            level,
            "Watchlist check stopped early; the listings not checked stay due",
            extra={"reason": reason, "not_checked": not_checked, **extra},
        )

    async def start_targeted_scrape(self, listing_ids: List[str]) -> None:
        """FR-2.7: one scraper task for all of the run's listings. Not
        enqueued while a gate other than the request cap is closed; the
        listings then stay idle and are picked up later."""
        if not listing_ids:
            return
        if self.stats["stopped"] == BLOCKED:
            logger.info(
                "Targeted scrape not started after Rightmove refused a check; the listings stay idle",
                extra={"listing_ids": ",".join(listing_ids)},
            )
            return
        reason = await self.gate(self.clock(), 0)
        if reason is not None:
            logger.info(
                "Targeted scrape not started; the listings stay idle until a later run or the daily scrape",
                extra={"reason": reason, "listing_ids": ",".join(listing_ids)},
            )
            return
        task_id = await self.enqueue(
            "scraper", {"listing_ids": listing_ids}, priority=TARGETED_SCRAPE_PRIORITY,
        )
        self.stats["scraper_task_id"] = task_id
        self.stats["targeted"] = len(listing_ids) if task_id is not None else 0
        logger.info(
            "Targeted scrape enqueued",
            extra={"scraper_task_id": task_id, "listing_ids": ",".join(listing_ids)},
        )


async def run_watchlist_check(
    settings: Optional[CheckSettings] = None,
    *,
    fetch: Optional[Fetch] = None,
    clock: Callable[[], datetime] = _utcnow,
    sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    enqueue: Optional[Callable[..., Awaitable[Optional[int]]]] = None,
    push: Optional[Push] = None,
) -> Dict[str, Any]:
    """Run one watchlist check and return its summary counters.

    fetch, clock, sleep, enqueue and push default to the real HTTP check,
    the UTC clock, asyncio.sleep, enqueue_task() and the push step; tests
    replace them.
    """
    if enqueue is None:
        from workers.task_queue import enqueue_task as enqueue
    pool = await asyncpg.create_pool(**DB_CONFIG, min_size=1, max_size=2)
    try:
        run = _Run(pool, settings or CheckSettings(), fetch, clock, sleep, enqueue, push or _push_alerts)
        return await run.run()
    finally:
        await pool.close()


async def _push_alerts() -> Dict[str, Any]:
    """The push step, never raising into the check (NFR-4): an alert
    left unsent waits in push_log for the next push step."""
    try:
        from workers.push import run_push_step
        return await run_push_step()
    except Exception as e:
        logger.warning(
            "Push step after the watchlist check failed; unsent alerts wait for the next push step",
            extra={"error": f"{type(e).__name__}: {e}"},
            exc_info=True,
        )
        return {"error": f"{type(e).__name__}: {e}"}
