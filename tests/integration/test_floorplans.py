"""
Floorplans against the test database (FR-7.15): the floorplan task records
each plan once, the backfill picks the listings photo matching compares,
and manage_photos.py floorplans queues only plans not stored yet. MinIO and
Rightmove are stood in for: the download and the page fetch are replaced.
"""
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest

import manage_photos as cli
import workers.task_queue as task_queue
from db.repositories.floorplans import record, stored_urls, to_backfill
from tests.integration.test_matching import IDS, _scraped, _watch, pool  # noqa: F401  (pool is a fixture)
from workers.task_handlers import floorplans_handler

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.asyncio]

PLAN_A = "https://media.rightmove.co.uk/property-floorplan/1/99400001/aaaa.png"
PLAN_B = "https://media.rightmove.co.uk/property-floorplan/1/99400001/bbbb.jpeg"


@pytest.fixture
async def db(pool):  # noqa: F811
    yield pool
    await pool.execute("DELETE FROM listing_floorplans WHERE listing_id = ANY($1::text[])", IDS)


@pytest.fixture
def downloads(monkeypatch):
    """The download, without MinIO or the network: every URL is stored
    under its key, except those in `fail`."""
    monkeypatch.setenv("MINIO_ACCESS_KEY", "test")
    monkeypatch.setenv("MINIO_SECRET_KEY", "test")
    from workers import floorplan_tasks
    calls, fail = [], set()

    def download(listing_id, urls):
        calls.append(list(urls))
        stored = [(f"floorplans/{listing_id}/{u.rsplit('/', 1)[-1]}", u) for u in urls if u not in fail]
        return stored, len(urls) - len(stored)

    monkeypatch.setattr(floorplan_tasks, "download_floorplans", download)
    return calls, fail


async def test_the_task_stores_each_plan_once(db, downloads):
    calls, _ = downloads
    result = await floorplans_handler({"listing_id": IDS[0], "floorplan_urls": [PLAN_A]})
    assert (result["floorplans_stored"], result["already_stored"]) == (1, 0)

    # Queued again with a second plan: only that one is fetched.
    result = await floorplans_handler({"listing_id": IDS[0], "floorplan_urls": [PLAN_A, PLAN_B]})
    assert (result["floorplans_stored"], result["already_stored"]) == (1, 1)
    assert calls == [[PLAN_A], [PLAN_B]]
    async with db.acquire() as conn:
        assert await stored_urls(conn, IDS[0]) == {PLAN_A, PLAN_B}
        keys = [r["image_key"] for r in await conn.fetch(
            "SELECT image_key FROM listing_floorplans WHERE listing_id = $1 ORDER BY image_key", IDS[0])]
    assert keys == [f"floorplans/{IDS[0]}/aaaa.png", f"floorplans/{IDS[0]}/bbbb.jpeg"]

    # Everything stored: nothing is fetched.
    result = await floorplans_handler({"listing_id": IDS[0], "floorplan_urls": [PLAN_B]})
    assert result["already_stored"] == 1 and len(calls) == 2


async def test_a_task_that_stores_nothing_fails_so_it_is_retried(db, downloads):
    downloads[1].add(PLAN_A)
    with pytest.raises(RuntimeError, match="Could not store any of the 1 floorplans"):
        await floorplans_handler({"listing_id": IDS[0], "floorplan_urls": [PLAN_A]})
    async with db.acquire() as conn:
        assert await stored_urls(conn, IDS[0]) == set()


async def test_backfill_takes_the_listings_photo_matching_compares(db):
    await _scraped(db, IDS[0], "ITEST-M-ROMANS")                                        # live
    await _scraped(db, IDS[1], "ITEST-M-DAVIS", status="OFF THE MARKET", ago=timedelta(days=30))
    await _scraped(db, IDS[2], "ITEST-M-ROMANS", status="OFF THE MARKET", ago=timedelta(days=120))
    await _scraped(db, IDS[3], "ITEST-M-DAVIS", status="OFF THE MARKET", ago=timedelta(days=120))
    await _watch(db, IDS[3])                                                             # watched
    await _scraped(db, IDS[4], "ITEST-M-ROMANS")                                        # has its plan
    async with db.acquire() as conn:
        await record(conn, IDS[4], [(f"floorplans/{IDS[4]}/x.png", PLAN_A)])
        mine = [x for x in await to_backfill(conn) if x in IDS]
        assert len([x for x in await to_backfill(conn, 1)]) == 1
    assert mine == [IDS[0], IDS[1], IDS[3]]


async def test_cli_queues_only_new_plans(db, monkeypatch, capsys):
    await _scraped(db, IDS[0], "ITEST-M-ROMANS")
    await _scraped(db, IDS[1], "ITEST-M-DAVIS")
    async with db.acquire() as conn:
        await record(conn, IDS[1], [(f"floorplans/{IDS[1]}/aaaa.png", PLAN_A)])
    trigger = AsyncMock(return_value=5)
    monkeypatch.setattr(task_queue, "trigger_floorplan_download", trigger)
    pages = {IDS[0]: ("read", [PLAN_A, PLAN_B]), IDS[1]: ("read", [PLAN_A]), IDS[2]: ("read", []),
             IDS[3]: ("HTTP 403", None)}

    async def fetch(listing_id):
        return pages[listing_id]

    assert await cli.floorplans(db, IDS[:4], None, dry_run=False, fetch=fetch, pause=(0, 0)) == 0

    trigger.assert_awaited_once_with(IDS[0], [PLAN_A, PLAN_B])
    out = capsys.readouterr().out
    assert f"  {IDS[0]}    2 floorplan(s) queued" in out
    assert f"  {IDS[1]}    1 floorplan(s), stored already" in out
    assert f"  {IDS[2]}    no floorplan" in out
    assert f"  {IDS[3]}    not read: HTTP 403" in out
    assert "Listings: 1 queued, 1 stored already, 1 with no floorplan, 1 not read." in out


async def test_cli_dry_run_queues_nothing(db, monkeypatch, capsys):
    trigger = AsyncMock()
    monkeypatch.setattr(task_queue, "trigger_floorplan_download", trigger)

    async def fetch(listing_id):
        return "read", [PLAN_A]

    await cli.floorplans(db, [IDS[0]], None, dry_run=True, fetch=fetch, pause=(0, 0))
    trigger.assert_not_awaited()
    assert "1 floorplan(s) to queue" in capsys.readouterr().out
