"""
Floorplans against the test database (FR-7.15, FR-7.16): the floorplan
task records each plan once with its wall map, the backfill picks the
listings photo matching compares, manage_photos.py floorplans queues only
plans not stored yet, floorplan-walls maps the plans stored without one,
and compare shows how well two listings' plans overlay. MinIO and
Rightmove are stood in for: the download, the object reads and the page
fetch are replaced.
"""
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest

import manage_photos as cli
import workers.task_queue as task_queue
from db.repositories.floorplans import record, stored_urls, to_backfill, to_map, walls_for
from tests.fixtures.floorplans import HOUSE_B, encoded, plan
from tests.integration.test_matching import IDS, _scraped, _watch, pool  # noqa: F401  (pool is a fixture)
from utils.floorplan_walls import wall_map
from workers.task_handlers import floorplans_handler

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.asyncio]

PLAN_A = "https://media.rightmove.co.uk/property-floorplan/1/99400001/aaaa.png"
PLAN_B = "https://media.rightmove.co.uk/property-floorplan/1/99400001/bbbb.jpeg"
WALLS = wall_map(encoded(plan()))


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
        stored = [(f"floorplans/{listing_id}/{u.rsplit('/', 1)[-1]}", u, WALLS) for u in urls if u not in fail]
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
        mapped = (await walls_for(conn, [IDS[0]]))[IDS[0]]
    assert keys == [f"floorplans/{IDS[0]}/aaaa.png", f"floorplans/{IDS[0]}/bbbb.jpeg"]
    assert [walls for _, walls in mapped] == [WALLS, WALLS]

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
        await record(conn, IDS[4], [(f"floorplans/{IDS[4]}/x.png", PLAN_A, None)])
        mine = [x for x in await to_backfill(conn) if x in IDS]
        assert len([x for x in await to_backfill(conn, 1)]) == 1
    assert mine == [IDS[0], IDS[1], IDS[3]]


async def test_cli_queues_only_new_plans(db, monkeypatch, capsys):
    await _scraped(db, IDS[0], "ITEST-M-ROMANS")
    await _scraped(db, IDS[1], "ITEST-M-DAVIS")
    async with db.acquire() as conn:
        await record(conn, IDS[1], [(f"floorplans/{IDS[1]}/aaaa.png", PLAN_A, None)])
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


async def test_floorplan_walls_maps_the_plans_stored_without_one(db, monkeypatch, capsys):
    images = {f"floorplans/{IDS[0]}/a.png": encoded(plan(colour=False)),
              f"floorplans/{IDS[1]}/b.png": encoded(plan(wall=(128, 128, 128))),
              f"floorplans/{IDS[2]}/c.png": b"not a picture"}
    async with db.acquire() as conn:
        for key in images:
            listing_id = key.split("/")[1]
            await record(conn, listing_id, [(key, f"https://media/{key}", None)])
        await record(conn, IDS[3], [(f"floorplans/{IDS[3]}/d.png", "https://media/d", WALLS)])
    monkeypatch.setattr(cli, "_minio", lambda: (None, "bucket"))
    monkeypatch.setattr(cli, "_read_object", lambda client, bucket, key: images[key])

    assert await cli.floorplan_walls(db, everything=False, limit=None) == 0

    out = capsys.readouterr().out
    assert f"floorplans/{IDS[2]}/c.png: could not be read" in out
    assert "Mapped 2 of 3 floorplans; 1 could not be read. 1 have no line dark enough" in out
    async with db.acquire() as conn:
        mapped = await walls_for(conn, IDS[:4])
        assert mapped[IDS[0]][0][1] == wall_map(images[f"floorplans/{IDS[0]}/a.png"])
        assert IDS[2] not in mapped
        assert [x for x in await to_map(conn) if x[0] in IDS] == [(IDS[2], f"floorplans/{IDS[2]}/c.png")]


async def test_compare_shows_how_well_the_plans_overlay(db, capsys):
    await _scraped(db, IDS[0], "ITEST-M-ROMANS")
    await _scraped(db, IDS[1], "ITEST-M-DAVIS", lat=51.45010)
    async with db.acquire() as conn:
        await record(conn, IDS[0], [(f"floorplans/{IDS[0]}/colour.png", "https://media/1", WALLS)])
        await record(conn, IDS[1], [
            (f"floorplans/{IDS[1]}/bw.jpeg", "https://media/2", wall_map(encoded(plan(colour=False), "JPEG"))),
            (f"floorplans/{IDS[1]}/other.png", "https://media/3", wall_map(encoded(plan(HOUSE_B)))),
        ])

    assert await cli.compare(db, IDS[0], IDS[1]) == 0

    lines = capsys.readouterr().out.splitlines()
    at = lines.index("  Floorplans, by how well their wall lines overlay (1.00 is the same drawing):")
    assert lines[at + 1] == "    colour.png (10% walls) ~ bw.jpeg (9% walls): 0.99"
    pair, score = lines[at + 2].rsplit(": ", 1)
    assert pair.startswith("    colour.png (10% walls) ~ other.png (") and float(score) < 0.5


async def test_compare_without_maps_says_so(db, capsys):
    await _scraped(db, IDS[0], "ITEST-M-ROMANS")
    await _scraped(db, IDS[1], "ITEST-M-DAVIS", lat=51.45010)
    async with db.acquire() as conn:
        await record(conn, IDS[0], [(f"floorplans/{IDS[0]}/colour.png", "https://media/1", WALLS)])

    await cli.compare(db, IDS[0], IDS[1])

    assert f"  Floorplans: none with a wall map for {IDS[1]}." in capsys.readouterr().out
