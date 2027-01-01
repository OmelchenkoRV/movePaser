"""
The push step and the marked daily email against the test database
(FR-5.1 to FR-5.13): AC-7, AC-11, AC-20, AC-24, AC-25, AC-33 and AC-36.

ntfy is replaced by a recording client; everything else is real:
watchlist, listings, snapshots, v_dwelling_latest, push_log and the
email repository.
"""
from datetime import timedelta

import asyncpg
import pytest

from db.config import DB_CONFIG
from db.repositories.search_areas import SearchAreaRepository
from workers.email.repositories import PropertyRepository
from workers.push.ntfy import PublishResult
from workers.push.step import PushSettings, run_push_step

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.asyncio]

IDS = [f"993000{n:02d}" for n in range(1, 13)]
BRANCHES = {"ITEST-PUSH-ROMANS": "Romans, Reading", "ITEST-PUSH-DAVIS": "Davis Tate, Reading"}
SETTINGS = PushSettings(url="http://ntfy", topic="itest-watchlist", token="tk_itest")
OK = PublishResult(ok=True, attempts=1, http_status=200)
UNREACHABLE = PublishResult(ok=False, attempts=4, error="ClientConnectorError: refused")
FORBIDDEN = PublishResult(ok=False, attempts=1, http_status=403, error="HTTP 403")
BAD_REQUEST = PublishResult(ok=False, attempts=1, http_status=400, error="HTTP 400")


class FakeNtfy:
    """Records every publish; answers with the given results, then OK."""

    def __init__(self, *results):
        self.results = list(results)
        self.calls = []

    async def publish(self, topic, title, message, priority=3, tags=(), click=None):
        result = self.results.pop(0) if self.results else OK
        self.calls.append(dict(topic=topic, title=title, message=message, priority=priority,
                               tags=list(tags), click=click, ok=result.ok))
        return result

    @property
    def delivered(self):
        return [c for c in self.calls if c["ok"]]


@pytest.fixture
async def pool():
    pool = await asyncpg.create_pool(**DB_CONFIG, min_size=1, max_size=3)
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM watchlist WHERE active") == 0, \
            "another watch is active in the test database; the push step would push it too"
    try:
        yield pool
    finally:
        async with pool.acquire() as conn:
            keys = [f"snapshot:{r['id']}" for r in await conn.fetch(
                "SELECT id::text AS id FROM listing_snapshots WHERE listing_id = ANY($1::text[])", IDS)]
            await conn.execute("DELETE FROM push_log WHERE event_key = ANY($1::text[])", keys)
            dwellings = [r["dwelling_id"] for r in await conn.fetch(
                "SELECT dwelling_id FROM listings WHERE listing_id = ANY($1::text[])", IDS)]
            await conn.execute("DELETE FROM watchlist WHERE dwelling_id = ANY($1::bigint[])", dwellings)
            await conn.execute("DELETE FROM listings WHERE listing_id = ANY($1::text[])", IDS)
            await conn.execute("DELETE FROM dwellings WHERE id = ANY($1::bigint[])", dwellings)
            await conn.execute("DELETE FROM listing_snapshots WHERE listing_id = ANY($1::text[])", IDS)
            await conn.execute("DELETE FROM agents WHERE rightmove_branch_id = ANY($1::text[])", list(BRANCHES))
        await pool.close()


async def _status_id(conn, status):
    if status is None:
        return None
    return await conn.fetchval(
        """INSERT INTO statuses (name) VALUES ($1)
           ON CONFLICT (name) DO UPDATE SET name = EXCLUDED.name RETURNING id""", status)


async def _snapshot(pool, listing_id, price, status=None, ago=timedelta(0)):
    async with pool.acquire() as conn:
        return await conn.fetchval(
            """INSERT INTO listing_snapshots (id, listing_id, price, status_id, created_at)
               VALUES (gen_random_uuid(), $1, $2, $3, (now() - $4::interval)::timestamp)
               RETURNING id::text""",
            listing_id, price, await _status_id(conn, status), ago)


async def _house(pool, *listings, reason=None, hot=False, added_ago=timedelta(days=1)):
    """A watched house; each listing is (listing_id, branch or None).
    Returns the dwelling ID."""
    async with pool.acquire() as conn:
        dwelling_id = await conn.fetchval(
            "INSERT INTO dwellings (street) VALUES ('14 Tyle Road') RETURNING id")
        for listing_id, branch in listings:
            agent_id = None
            if branch:
                agent_id = await conn.fetchval(
                    """INSERT INTO agents (rightmove_branch_id, name) VALUES ($1, $2)
                       ON CONFLICT (rightmove_branch_id) DO UPDATE SET name = EXCLUDED.name
                       RETURNING id""", branch, BRANCHES[branch])
            await conn.execute(
                "INSERT INTO listings (listing_id, dwelling_id, agent_id, pre_agent_capture) VALUES ($1, $2, $3, true)",
                listing_id, dwelling_id, agent_id)
        await conn.execute(
            """INSERT INTO watchlist (dwelling_id, added_via_listing_id, reason, hot_until, added_at)
               VALUES ($1, $2, $3, CASE WHEN $4 THEN now() + interval '1 day' END, now() - $5::interval)""",
            dwelling_id, listings[0][0], reason, hot, added_ago)
    return dwelling_id


async def _log(pool, snapshot_id):
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT status, attempts, title, sent_at FROM push_log WHERE event_key = $1", f"snapshot:{snapshot_id}")
    return dict(row) if row else None


# ---------------------------------------------------------------------------
# Once, and only what is new (FR-5.7)
# ---------------------------------------------------------------------------


async def test_ac36_history_is_not_pushed_and_the_next_change_is_pushed_once(pool):
    await _house(pool, (IDS[0], "ITEST-PUSH-ROMANS"), added_ago=timedelta(days=1))
    for days, price in ((21, 300000), (14, 290000), (3, 280000)):
        await _snapshot(pool, IDS[0], price, ago=timedelta(days=days))
    ntfy = FakeNtfy()

    stats = await run_push_step(SETTINGS, ntfy)
    assert (stats["new"], stats["sent"], ntfy.calls) == (0, 0, [])

    snapshot_id = await _snapshot(pool, IDS[0], 270000)
    stats = await run_push_step(SETTINGS, ntfy)

    assert (stats["new"], stats["sent"]) == (1, 1)
    assert ntfy.calls[0]["title"] == "Watchlist: Tyle Road, £280,000 → £270,000 (-3.6%)"
    assert ntfy.calls[0]["topic"] == "itest-watchlist"
    assert ntfy.calls[0]["click"] == f"https://www.rightmove.co.uk/properties/{IDS[0]}"
    log = await _log(pool, snapshot_id)
    assert (log["status"], log["attempts"]) == ("sent", 1) and log["sent_at"] is not None

    # AC-24: a second scraper task finishing sends nothing more.
    stats = await run_push_step(SETTINGS, ntfy)
    assert (stats["new"], stats["sent"], len(ntfy.calls)) == (0, 0, 1)


async def test_snapshots_older_than_seven_days_are_never_pushed(pool):
    await _house(pool, (IDS[0], None), added_ago=timedelta(days=20))
    await _snapshot(pool, IDS[0], 300000, ago=timedelta(days=10))
    await _snapshot(pool, IDS[0], 290000, ago=timedelta(days=8))

    stats = await run_push_step(SETTINGS, FakeNtfy())

    assert stats["new"] == 0


# ---------------------------------------------------------------------------
# Failures (FR-5.9)
# ---------------------------------------------------------------------------


async def test_ac11_unreachable_server_leaves_the_event_for_the_next_step(pool):
    await _house(pool, (IDS[0], None))
    await _snapshot(pool, IDS[0], 300000, ago=timedelta(days=3))
    snapshot_id = await _snapshot(pool, IDS[0], 310000)

    stats = await run_push_step(SETTINGS, FakeNtfy(UNREACHABLE))
    assert (stats["sent"], stats["pending"]) == (0, 1)
    log = await _log(pool, snapshot_id)
    assert (log["status"], log["attempts"]) == ("pending", 4)

    ntfy = FakeNtfy()
    stats = await run_push_step(SETTINGS, ntfy)
    assert (stats["new"], stats["sent"]) == (0, 1)
    assert ntfy.calls[0]["title"] == "Watchlist: Tyle Road, £300,000 → £310,000 (+3.3%)"
    assert (await _log(pool, snapshot_id))["status"] == "sent"

    stats = await run_push_step(SETTINGS, ntfy)
    assert (stats["sent"], len(ntfy.delivered)) == (0, 1)


async def test_refused_token_stops_and_a_refused_message_is_dropped(pool):
    await _house(pool, (IDS[0], None), (IDS[1], None))
    first = await _snapshot(pool, IDS[0], 300000, ago=timedelta(minutes=2))
    second = await _snapshot(pool, IDS[1], 250000, ago=timedelta(minutes=1))

    stats = await run_push_step(SETTINGS, FakeNtfy(FORBIDDEN))
    assert (stats["sent"], stats["pending"]) == (0, 2)
    assert (await _log(pool, second))["attempts"] == 0     # never tried

    stats = await run_push_step(SETTINGS, FakeNtfy(BAD_REQUEST))
    assert (stats["sent"], stats["failed"]) == (1, 1)
    assert (await _log(pool, first))["status"] == "failed"
    assert (await _log(pool, second))["status"] == "sent"


async def test_pending_push_for_a_house_no_longer_watched_is_dropped(pool):
    dwelling_id = await _house(pool, (IDS[0], None))
    snapshot_id = await _snapshot(pool, IDS[0], 300000)
    await run_push_step(SETTINGS, FakeNtfy(UNREACHABLE))
    async with pool.acquire() as conn:
        await conn.execute("UPDATE watchlist SET active = false WHERE dwelling_id = $1", dwelling_id)

    ntfy = FakeNtfy()
    stats = await run_push_step(SETTINGS, ntfy)

    assert (stats["failed"], ntfy.calls) == (1, [])
    assert (await _log(pool, snapshot_id))["status"] == "failed"


async def test_pending_push_older_than_the_window_expires(pool):
    await _house(pool, (IDS[0], None))
    snapshot_id = await _snapshot(pool, IDS[0], 300000)
    await run_push_step(SETTINGS, FakeNtfy(UNREACHABLE))
    async with pool.acquire() as conn:
        await conn.execute("UPDATE push_log SET created_at = now() - interval '8 days' WHERE event_key = $1",
                           f"snapshot:{snapshot_id}")

    ntfy = FakeNtfy()
    stats = await run_push_step(SETTINGS, ntfy)

    assert (stats["expired"], ntfy.calls) == (1, [])
    assert (await _log(pool, snapshot_id))["status"] == "failed"


# ---------------------------------------------------------------------------
# Content from the database, and the daily email (AC-7, AC-20, AC-25, AC-33)
# ---------------------------------------------------------------------------


async def test_content_and_the_marked_email(pool):
    # A house with two live listings by different agents, both £360,000.
    await _house(pool, (IDS[0], "ITEST-PUSH-ROMANS"), (IDS[1], "ITEST-PUSH-DAVIS"),
                 reason="Waiting for a price cut", hot=True)
    await _snapshot(pool, IDS[0], 360000, ago=timedelta(days=3))
    await _snapshot(pool, IDS[1], 360000, ago=timedelta(days=3))
    # A second house whose only listing was Sold STC.
    await _house(pool, (IDS[2], "ITEST-PUSH-DAVIS"))
    await _snapshot(pool, IDS[2], 400000, "SOLD STC", ago=timedelta(days=3))

    cut = await _snapshot(pool, IDS[0], 345000, ago=timedelta(minutes=5))         # AC-20
    removed = await _snapshot(pool, IDS[2], None, "OFF THE MARKET")               # AC-33
    ntfy = FakeNtfy()

    stats = await run_push_step(SETTINGS, ntfy)

    assert stats["sent"] == 2
    price_cut, off_market = ntfy.calls
    assert price_cut["title"] == "Watchlist: Tyle Road, £360,000 → £345,000 (-4.2%)"
    assert price_cut["priority"] == 4
    assert price_cut["message"].splitlines() == [
        "Agent: Romans, Reading",
        "Status: available",
        "Reason: Waiting for a price cut",
        "Other listings:",
        "- Davis Tate, Reading: £360,000, available",
        "Lowest live price: £345,000 (Romans, Reading)",
    ]
    assert off_market["title"] == "Watchlist: Tyle Road, off the market (was Sold STC)"
    assert "Status: off the market (before removal: Sold STC)" in off_market["message"]
    assert off_market["priority"] == 3

    # AC-7, AC-25: the daily email still carries the pushed change, once,
    # on a marked card. AC-33: it still leaves the removal after Sold STC out.
    async with pool.acquire() as conn:
        user_id = await conn.fetchval("SELECT id FROM users WHERE send_notification AND is_active ORDER BY id LIMIT 1")
        assert user_id is not None, "the test database has no notification user"
        snapshots = await PropertyRepository(conn).get_unsent_snapshots_for_user(user_id, lookback_hours=1)
    ours = [s for s in snapshots if s.listing_id in IDS]

    assert [str(s.snapshot_id) for s in ours] == [cut]
    card = ours[0]
    assert (card.watched, card.agent, card.watch_reason) == (True, "Romans, Reading", "Waiting for a price cut")
    assert [(x["listing_id"], x["agent"], x["price"]) for x in card.other_listings] == [
        (IDS[1], "Davis Tate, Reading", 360000)]
    assert snapshots.index(card) == 0          # watched cards come first
    assert removed not in [str(s.snapshot_id) for s in snapshots]


async def test_a_quiet_search_s_listings_are_stored_and_left_out_of_the_daily_email(pool):
    quiet, watched, other = IDS[8], IDS[9], IDS[10]
    searches = SearchAreaRepository(pool)
    async with pool.acquire() as conn:
        user_id = await conn.fetchval("SELECT id FROM users WHERE send_notification AND is_active ORDER BY id LIMIT 1")

    async def emailed(hours=1):
        async with pool.acquire() as conn:
            cards = await PropertyRepository(conn).get_unsent_snapshots_for_user(user_id, lookback_hours=hours)
        return {c.listing_id for c in cards if c.listing_id in IDS}

    try:
        await searches.found("Reading-2-bed-semis", [quiet, watched])
        await searches.found("Reading", [other])
        await _house(pool, (watched, "ITEST-PUSH-DAVIS"))
        await _snapshot(pool, quiet, 300000, ago=timedelta(hours=30))
        for listing_id in (quiet, watched, other):
            await _snapshot(pool, listing_id, 290000, ago=timedelta(minutes=5))
        assert await emailed() == {watched, other}          # a watched house is in it whatever found it

        # Switched on, the changes of the last day come in, and no older ones.
        await searches.update("Reading-2-bed-semis", notify=True)
        assert await emailed() == {quiet, watched, other}
    finally:
        await searches.update("Reading-2-bed-semis", notify=False)
        async with pool.acquire() as conn:
            await conn.execute("DELETE FROM search_listings WHERE listing_id = ANY($1::text[])", IDS)


# ---------------------------------------------------------------------------
# NFR-6: the nightly cleanup purges push_log after 90 days
# ---------------------------------------------------------------------------


async def test_nfr6_cleanup_purges_push_log_rows_older_than_90_days(pool):
    from workers.task_handlers import _CLEANUP_STEPS
    _, _, sql, args = next(step for step in _CLEANUP_STEPS if step[0] == "push_log")
    async with pool.acquire() as conn:
        tx = conn.transaction()
        await tx.start()
        try:
            await conn.execute(
                """INSERT INTO push_log (event_key, title, status, created_at) VALUES
                   ('snapshot:itest-old', 't', 'sent', now() - interval '91 days'),
                   ('snapshot:itest-new', 't', 'sent', now() - interval '89 days')""")
            await conn.execute(sql, *args)
            kept = [r["event_key"] for r in await conn.fetch(
                "SELECT event_key FROM push_log WHERE event_key LIKE 'snapshot:itest-%'")]
            assert kept == ["snapshot:itest-new"]
        finally:
            await tx.rollback()


async def test_the_look_back_is_a_setting(pool):
    """FR-10.4: push.look_back_days, read when the step starts."""
    await _house(pool, (IDS[0], None), added_ago=timedelta(days=20))
    await _snapshot(pool, IDS[0], 290000, ago=timedelta(days=8))
    async with pool.acquire() as conn:
        await conn.execute("INSERT INTO app_settings (key, value, description) VALUES ('push.look_back_days', '9', '')")
    try:
        stats = await run_push_step(SETTINGS, FakeNtfy())
    finally:
        async with pool.acquire() as conn:
            await conn.execute("DELETE FROM app_settings WHERE key = 'push.look_back_days'")
    assert stats["new"] == 1
