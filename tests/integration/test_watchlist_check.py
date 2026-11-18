"""
The watchlist check against the test database and the real task queue
(FR-2, FR-9.6, NFR-1, NFR-11): the due query, a run that enqueues its
targeted scrape, the gates that read scheduled_tasks, task_queue and
processed_events, the house limits, the agent read and the scheduler's
interval deduplication.

HTTP is stubbed. The run's clock is set in 2030, so the real schedules in
the test database (whose times are near today) open no quiet window and
today's real processed_events rows do not count against the cap.
"""
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import asyncpg
import pytest

from db.config import DB_CONFIG
from db.repositories.listings import AGENT_SET, NO_ROW, UNCHANGED, ListingRepository
from db.repositories.watchlist import (
    HOT_CLEARED, HOT_SET, LIMIT_REACHED, NOT_WATCHED, WatchlistRepository,
)
from workers.freshness_audit import FreshnessSignal
from workers.scheduler import TaskScheduler
from workers.watchlist import (
    DAILY_CAP_REACHED, QUIET_WINDOW, SCRAPER_RUNNING, TARGETED_SCRAPE_PRIORITY,
    CheckSettings, run_watchlist_check,
)

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.asyncio]

IDS = [f"992000{n:02d}" for n in range(1, 21)]
BRANCH = "ITEST-WC-BRANCH"
OTHER_BRANCH = "ITEST-WC-BRANCH-2"
SCHEDULE = "itest_watchlist_scraper"
INTERVAL_SCHEDULE = "itest_interval_schedule"
CLOCK = datetime(2030, 6, 4, 10, 0, tzinfo=ZoneInfo("Europe/London")).astimezone(timezone.utc)
FAST = CheckSettings(max_delay_seconds=0)


@pytest.fixture
async def pool():
    pool = await asyncpg.create_pool(**DB_CONFIG, min_size=1, max_size=3)
    async with pool.acquire() as conn:
        in_flight = await conn.fetchval(
            "SELECT count(*) FROM task_queue WHERE task_type = 'scraper' AND status IN ('pending', 'claimed')")
        assert in_flight == 0, "a scraper task is in flight in the test database; the gates would skip every run"
    try:
        yield pool
    finally:
        async with pool.acquire() as conn:
            dwellings = [r["dwelling_id"] for r in await conn.fetch(
                "SELECT dwelling_id FROM listings WHERE listing_id = ANY($1::text[])", IDS)]
            await conn.execute("DELETE FROM watchlist WHERE dwelling_id = ANY($1::bigint[])", dwellings)
            await conn.execute("DELETE FROM listings WHERE listing_id = ANY($1::text[])", IDS)
            await conn.execute("DELETE FROM dwellings WHERE id = ANY($1::bigint[])", dwellings)
            await conn.execute("DELETE FROM listing_snapshots WHERE listing_id = ANY($1::text[])", IDS)
            await conn.execute("DELETE FROM listing_state WHERE listing_id = ANY($1::text[])", IDS)
            await conn.execute("DELETE FROM agents WHERE rightmove_branch_id = ANY($1::text[])",
                               [BRANCH, OTHER_BRANCH])
            await conn.execute(
                """DELETE FROM task_queue
                   WHERE (task_type = 'scraper' AND task_payload ? 'listing_ids'
                          AND task_payload -> 'listing_ids' ?| $1::text[])
                      OR task_type = 'itest_interval'""", IDS)
            await conn.execute("DELETE FROM scheduled_tasks WHERE name = ANY($1::text[])",
                               [SCHEDULE, INTERVAL_SCHEDULE])
            await conn.execute("DELETE FROM processed_events WHERE worker_name = 'itest-watchlist'")
        await pool.close()


async def _listing(conn, dwelling_id, listing_id, *, status=None, price=300000, snapshot=True,
                   scrape_status="completed", checked_ago=None):
    await conn.execute(
        "INSERT INTO listings (listing_id, dwelling_id, pre_agent_capture) VALUES ($1, $2, true)",
        listing_id, dwelling_id)
    await conn.execute(
        """INSERT INTO listing_state (listing_id, url, scrape_status, last_checked_at)
           VALUES ($1, $2, $3, $4)""",
        listing_id, f"https://www.rightmove.co.uk/properties/{listing_id}", scrape_status,
        None if checked_ago is None else CLOCK - checked_ago)
    if snapshot:
        status_id = None
        if status:
            status_id = await conn.fetchval(
                """INSERT INTO statuses (name) VALUES ($1)
                   ON CONFLICT (name) DO UPDATE SET name = EXCLUDED.name RETURNING id""", status)
        await conn.execute(
            """INSERT INTO listing_snapshots (id, listing_id, price, status_id, created_at)
               VALUES (gen_random_uuid(), $1, $2, $3, now() - interval '1 day')""",
            listing_id, price, status_id)


async def _watched_house(pool, *listings, active=True, hot=False, check_every=timedelta(hours=8)):
    """A watched dwelling; each listing is (listing_id, keyword arguments)."""
    async with pool.acquire() as conn:
        dwelling_id = await conn.fetchval("INSERT INTO dwellings (street) VALUES ('Test Road') RETURNING id")
        for listing_id, kwargs in listings:
            await _listing(conn, dwelling_id, listing_id, **kwargs)
        await conn.execute(
            """INSERT INTO watchlist (dwelling_id, added_via_listing_id, check_every, hot_until, active)
               VALUES ($1, $2, $3, $4, $5)""",
            dwelling_id, listings[0][0], check_every, CLOCK + timedelta(days=1) if hot else None, active)
    return dwelling_id


def _signal(listing_id, **kwargs):
    defaults = dict(listing_id=listing_id, http_status=200, removed=False,
                    current_price=300000, current_status_text="", error=None)
    defaults.update(kwargs)
    return FreshnessSignal(**defaults)


def _fetch(signals):
    calls = []

    async def fetch(listing_id):
        calls.append(listing_id)
        return signals.get(listing_id) or _signal(listing_id)

    fetch.calls = calls
    return fetch


async def _run(fetch, settings=FAST, clock=CLOCK):
    return await run_watchlist_check(settings, fetch=fetch, clock=lambda: clock, sleep=_no_sleep)


async def _no_sleep(seconds):
    return None


async def _targeted_tasks(pool):
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT id, status, priority, task_payload FROM task_queue
               WHERE task_type = 'scraper' AND task_payload -> 'listing_ids' ?| $1::text[]
               ORDER BY id""", IDS)
    return [dict(r, task_payload=json.loads(r["task_payload"])) for r in rows]


# ---------------------------------------------------------------------------
# Due query (FR-2.2, FR-2.3)
# ---------------------------------------------------------------------------


async def test_due_rules(pool):
    await _watched_house(
        pool,
        (IDS[0], dict()),                                                    # never checked: due
        (IDS[1], dict(checked_ago=timedelta(hours=9))),                      # past 8 h: due
        (IDS[2], dict(checked_ago=timedelta(hours=7))),                      # within 8 h
        (IDS[3], dict(status="OFF THE MARKET", price=None, checked_ago=timedelta(hours=23))),
        (IDS[4], dict(status="OFF THE MARKET", price=None, checked_ago=timedelta(hours=25))),  # due
        (IDS[5], dict(snapshot=False, scrape_status="idle")),                # waiting, not due
        (IDS[6], dict(scrape_status="pending")),                             # being scraped
    )
    await _watched_house(pool, (IDS[7], dict(checked_ago=timedelta(minutes=61))), hot=True)   # hot: due
    await _watched_house(pool, (IDS[8], dict(checked_ago=timedelta(minutes=59))), hot=True)
    await _watched_house(pool, (IDS[9], dict()), active=False)

    repo = WatchlistRepository(pool)
    due = [row for row in await repo.due_listings(CLOCK) if row["listing_id"] in IDS]

    assert [row["listing_id"] for row in due] == [IDS[0], IDS[4], IDS[1], IDS[7]]
    assert set(due[0]) == {"listing_id", "latest_price", "latest_status_name", "last_checked_at", "dwelling_id"}
    assert due[1]["latest_status_name"] == "OFF THE MARKET"
    assert [x for x in await repo.waiting_listings() if x in IDS] == [IDS[5]]


# ---------------------------------------------------------------------------
# The run against the queue (FR-2.5 to FR-2.8, FR-2.15, AC-6, AC-30)
# ---------------------------------------------------------------------------


async def test_run_checks_due_listings_and_enqueues_one_targeted_scrape(pool):
    await _watched_house(
        pool,
        (IDS[0], dict()),                                                    # unchanged (AC-6)
        (IDS[1], dict(checked_ago=timedelta(hours=9))),                      # price drift
        (IDS[2], dict(status="OFF THE MARKET", price=None)),                 # still removed
        (IDS[3], dict(status="OFF THE MARKET", price=None)),                 # live again
        (IDS[4], dict(snapshot=False, scrape_status="idle")),                # waiting
    )
    fetch = _fetch({
        IDS[1]: _signal(IDS[1], current_price=280000),
        IDS[2]: _signal(IDS[2], removed=True, http_status=410, current_price=None),
    })

    stats = await _run(fetch)

    assert sorted(fetch.calls) == sorted(IDS[:4])
    assert (stats["checked"], stats["unchanged"], stats["re_queued_drift"], stats["revived"]) == (4, 2, 1, 1)
    async with pool.acquire() as conn:
        states = {r["listing_id"]: r for r in await conn.fetch(
            "SELECT listing_id, scrape_status, last_checked_at FROM listing_state WHERE listing_id = ANY($1::text[])",
            IDS[:5])}
    assert states[IDS[0]]["scrape_status"] == "completed" and states[IDS[0]]["last_checked_at"] is not None
    assert states[IDS[1]]["scrape_status"] == "idle"
    assert states[IDS[2]]["scrape_status"] == "completed"
    assert states[IDS[3]]["scrape_status"] == "idle"
    async with pool.acquire() as conn:
        snapshots = await conn.fetchval(
            "SELECT count(*) FROM listing_snapshots WHERE listing_id = ANY($1::text[])", IDS[:4])
    assert snapshots == 4      # a light check never writes a snapshot

    tasks = await _targeted_tasks(pool)
    assert len(tasks) == 1
    assert tasks[0]["status"] == "pending" and tasks[0]["priority"] == TARGETED_SCRAPE_PRIORITY
    assert sorted(tasks[0]["task_payload"]["listing_ids"]) == sorted([IDS[1], IDS[3], IDS[4]])
    assert stats["scraper_task_id"] == tasks[0]["id"]

    # AC-30: the next run is skipped while that scrape is pending or claimed...
    async with pool.acquire() as conn:
        await conn.execute("UPDATE task_queue SET status = 'claimed' WHERE id = $1", tasks[0]["id"])
    stats = await _run(_fetch({}), clock=CLOCK + timedelta(minutes=15))
    assert stats["skipped"] == SCRAPER_RUNNING

    # ...and proceeds once it has finished.
    async with pool.acquire() as conn:
        await conn.execute("UPDATE task_queue SET status = 'completed' WHERE id = $1", tasks[0]["id"])
    stats = await _run(_fetch({}), clock=CLOCK + timedelta(minutes=30))
    assert stats["skipped"] is None


async def test_ac14_quiet_window_from_the_scraper_schedule(pool):
    await _watched_house(pool, (IDS[0], dict()))
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO scheduled_tasks (name, task_type, task_payload, schedule_type,
                                            cron_minute, cron_hour, cron_day, cron_month, cron_weekday,
                                            enabled, next_run_at)
               VALUES ($1, 'scraper', '{}', 'cron', '10', '10', '*', '*', '*', true, $2)""",
            SCHEDULE, CLOCK + timedelta(minutes=10))
    fetch = _fetch({IDS[0]: _signal(IDS[0], current_price=1)})

    stats = await _run(fetch)

    assert stats["skipped"] == QUIET_WINDOW
    assert fetch.calls == [] and await _targeted_tasks(pool) == []
    async with pool.acquire() as conn:
        assert await conn.fetchval(
            "SELECT scrape_status FROM listing_state WHERE listing_id = $1", IDS[0]) == "completed"


async def test_daily_cap_counts_earlier_runs_of_the_day(pool):
    await _watched_house(pool, (IDS[0], dict()))
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO processed_events (event_id, event_type, worker_name, processed_at, event_payload)
               VALUES (gen_random_uuid(), 'watchlist_check', 'itest-watchlist', $1, $2)""",
            CLOCK - timedelta(hours=1), json.dumps({"task_id": 1, "result": {"status": "success", "checked": 300}}))

    stats = await _run(_fetch({}))
    assert stats["skipped"] == DAILY_CAP_REACHED

    # The cap is per London day.
    stats = await _run(_fetch({}), clock=CLOCK + timedelta(days=1))
    assert stats["skipped"] is None and stats["checked"] == 1


# ---------------------------------------------------------------------------
# FR-9.6: agent from the light check
# ---------------------------------------------------------------------------


async def test_record_checked_agent(pool):
    await _watched_house(pool, (IDS[0], dict()))
    repo = ListingRepository(pool)

    assert await repo.record_checked_agent(IDS[19], BRANCH, "Nowhere") == NO_ROW
    assert await repo.record_checked_agent(IDS[0], BRANCH, "Parkers, Woodley") == AGENT_SET
    assert await repo.record_checked_agent(IDS[0], BRANCH, "Parkers, Woodley") == UNCHANGED
    assert await repo.record_checked_agent(IDS[0], OTHER_BRANCH, "Romans, Reading") == AGENT_SET
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """SELECT a.rightmove_branch_id, a.name, l.pre_agent_capture FROM listings l
               JOIN agents a ON a.id = l.agent_id WHERE l.listing_id = $1""", IDS[0])
        assert await conn.fetchval("SELECT count(*) FROM agents WHERE rightmove_branch_id = $1", BRANCH) == 1
    assert tuple(row) == (OTHER_BRANCH, "Romans, Reading", True)


async def test_run_records_the_agent_from_the_page(pool):
    await _watched_house(pool, (IDS[0], dict()))
    fetch = _fetch({IDS[0]: _signal(IDS[0], branch_id=BRANCH, branch_name="Parkers, Woodley")})

    stats = await _run(fetch)

    assert stats["agents_recorded"] == 1
    async with pool.acquire() as conn:
        assert await conn.fetchval(
            """SELECT a.name FROM listings l JOIN agents a ON a.id = l.agent_id
               WHERE l.listing_id = $1""", IDS[0]) == "Parkers, Woodley"


# ---------------------------------------------------------------------------
# NFR-1: house limits
# ---------------------------------------------------------------------------


async def test_house_and_hot_limits(pool):
    repo = WatchlistRepository(pool)
    first = await _watched_house(pool, (IDS[0], dict()))
    async with pool.acquire() as conn:
        second = await conn.fetchval("INSERT INTO dwellings (street) VALUES ('Test Road') RETURNING id")
        await _listing(conn, second, IDS[1])
    active = await repo.active_count()

    assert await repo.add(second, IDS[1], max_houses=active) == LIMIT_REACHED
    assert (await repo.get(second)) is None
    assert await repo.add(first, IDS[0], reason="kept", max_houses=active) == "updated"   # already watched
    assert await repo.add(second, IDS[1], max_houses=active + 1) == "added"

    async with pool.acquire() as conn:
        hot_now = await conn.fetchval("SELECT count(*) FROM watchlist WHERE active AND hot_until > now()")
    until = datetime.now(timezone.utc) + timedelta(days=2)
    assert await repo.set_hot_until(first, until, max_hot=hot_now + 1) == HOT_SET
    assert await repo.set_hot_until(second, until, max_hot=hot_now + 1) == LIMIT_REACHED
    assert await repo.set_hot_until(first, until + timedelta(days=1), max_hot=hot_now + 1) == HOT_SET
    assert await repo.set_hot_until(first, None) == HOT_CLEARED
    assert await repo.set_hot_until(second, until, max_hot=hot_now + 1) == HOT_SET
    await repo.deactivate(second)
    assert await repo.set_hot_until(second, None) == NOT_WATCHED


# ---------------------------------------------------------------------------
# FR-2.12: the scheduler does not stack interval runs
# ---------------------------------------------------------------------------


async def test_interval_schedule_waits_for_its_previous_task(pool):
    async with pool.acquire() as conn:
        schedule_id = await conn.fetchval(
            """INSERT INTO scheduled_tasks (name, task_type, task_payload, schedule_type, interval_seconds,
                                            enabled, next_run_at)
               VALUES ($1, 'itest_interval', '{"a": 1}', 'interval', 900, true, now())
               RETURNING id""", INTERVAL_SCHEDULE)
        schedule = dict(await conn.fetchrow(
            """SELECT id, name, task_type, task_payload, next_task_type, next_task_payload,
                      priority, max_retries, next_run_at, schedule_type
               FROM scheduled_tasks WHERE id = $1""", schedule_id))
        scheduler = TaskScheduler()

        await scheduler._enqueue_scheduled_task(conn, schedule)
        await scheduler._enqueue_scheduled_task(conn, schedule)
        assert await conn.fetchval("SELECT count(*) FROM task_queue WHERE task_type = 'itest_interval'") == 1
        row = await conn.fetchrow("SELECT run_count, next_run_at FROM scheduled_tasks WHERE id = $1", schedule_id)
        assert row["run_count"] == 1
        assert row["next_run_at"] > datetime.now(timezone.utc) + timedelta(minutes=14)

        await conn.execute("UPDATE task_queue SET status = 'completed' WHERE task_type = 'itest_interval'")
        await scheduler._enqueue_scheduled_task(conn, schedule)
        assert await conn.fetchval("SELECT count(*) FROM task_queue WHERE task_type = 'itest_interval'") == 2


async def test_schedule_row_from_revision_022(pool):
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """SELECT task_type, task_payload, schedule_type, interval_seconds, max_retries, enabled
               FROM scheduled_tasks WHERE name = 'watchlist_check_15m'""")
    assert row is not None, "run alembic upgrade head"
    assert SimpleNamespace(**dict(row)) == SimpleNamespace(
        task_type="watchlist_check", task_payload="{}", schedule_type="interval",
        interval_seconds=900, max_retries=1, enabled=True)
