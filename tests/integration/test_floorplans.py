"""
Floorplans against the test database (FR-7.15, FR-7.16, FR-7.19, FR-7.21):
the floorplan task records each plan once with its wall map, floor area
and rooms, the backfill picks the listings photo matching compares,
manage_photos.py floorplans queues only plans not stored yet,
floorplan-walls maps the plans stored without one, floorplan-areas reads
their floor areas and floorplan-rooms their rooms, the matcher's features
carry the printed area, and compare shows the areas, the rooms and how
well two listings' plans overlay. MinIO and Rightmove are stood
in for: the download, the object reads and the page fetch are replaced.
"""
import shutil
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest
from PIL import Image

import manage_photos as cli
import workers.task_queue as task_queue
from db.repositories.floorplans import (
    areas_for, measured_grosses, measured_livings, measured_sizes, record, rooms_for, rooms_to_read, set_area,
    set_rooms, stored_urls, to_backfill, to_map, to_read, walls_for,
)
from db.repositories.matches import MatchRepository
from tests.fixtures.floorplans import HOUSE_B, ROOMS_SQFT, encoded, plan, printed_plan
from utils.floorplans import StoredPlan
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


async def _view(conn, listing_ids):
    """{listing_id: (size, living area)} as v_plan_sizes (Alembic 047) gives them to SQL."""
    rows = await conn.fetch("SELECT listing_id, size_sqft, living_sqft FROM v_plan_sizes "
                            "WHERE listing_id = ANY($1::text[])", list(listing_ids))
    return {r["listing_id"]: (r["size_sqft"], r["living_sqft"]) for r in rows}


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



# ---------------------------------------------------------------------------
# Floor areas (FR-7.19, FR-4.14)
# ---------------------------------------------------------------------------

needs_tesseract = pytest.mark.skipif(shutil.which("tesseract") is None, reason="Tesseract is not installed")


async def test_fr719_the_task_stores_each_plan_s_floor_area(db, monkeypatch):
    monkeypatch.setenv("MINIO_ACCESS_KEY", "test")
    monkeypatch.setenv("MINIO_SECRET_KEY", "test")
    from workers import floorplan_tasks
    key = f"floorplans/{IDS[0]}/aaaa.png"
    monkeypatch.setattr(floorplan_tasks, "download_floorplans",
                        lambda listing_id, urls: ([StoredPlan(key, PLAN_A, WALLS, 874, "TOTAL")], 0))

    result = await floorplans_handler({"listing_id": IDS[0], "floorplan_urls": [PLAN_A]})
    assert (result["floorplans_stored"], result["floor_areas_read"]) == (1, 1)
    async with db.acquire() as conn:
        assert await areas_for(conn, [IDS[0]]) == {IDS[0]: [(key, 874, "TOTAL")]}


@pytest.mark.parametrize("plans, measured", [
    ([(874, "TOTAL")], 874),                                    # one plan
    ([(874, "TOTAL"), (880, "TOTAL")], 880),                    # one total, printed twice
    ([(541, "TOTAL"), (385, "TOTAL")], None),                   # one floor each (GIRAFFE360)
    ([(481, "TOTAL"), (427, "TOTAL"), (908, "TOTAL")], 908),    # and one of the whole house besides
    ([(702, "TOTAL"), (334, "TOTAL"), (854, "TOTAL"), (152, "TOTAL")], None),   # a floor's plan missing
    # GIRAFFE360 (93596820, 93010014): the floors, the house, a garage and all the buildings
    ([(702, "TOTAL"), (334, "TOTAL"), (854, "TOTAL"), (152, "TOTAL"), (368, "TOTAL")], 702),
    ([(1056, "TOTAL"), (443, "TOTAL"), (841, "TOTAL"), (398, "TOTAL"), (215, "TOTAL")], 841),
    ([(702, "TOTAL"), (334, "TOTAL"), (854, "TOTAL"), (152, "TOTAL"), (368, "ROOMS")], None),
    ([(1128, "TOTAL"), (None, None), (1128, "TOTAL"), (1128, "TOTAL")], 1128),  # the house's plan thrice, and one
    ([(132, "TOTAL"), (857, "TOTAL"), (857, "TOTAL")], 857),    # twice, and an outbuilding
    ([(874, "TOTAL"), (874, "TOTAL"), (950, "ROOMS")], None),   # a plan without a total
    ([(874, "TOTAL"), (950, "ROOMS")], None),                   # a plan without a total
    ([(874, "TOTAL"), (None, None)], None),                     # a plan that gave nothing
    ([(950, "ROOMS")], None),
])
async def test_fr414_a_listing_s_plans_give_its_size_when_every_one_prints_the_same_total(db, plans, measured):
    await _scraped(db, IDS[0], "ITEST-M-ROMANS", size=1020)
    async with db.acquire() as conn:
        await record(conn, IDS[0], [(f"floorplans/{IDS[0]}/{n}.png", f"https://media/{n}", None, sqft, source)
                                    for n, (sqft, source) in enumerate(plans)])
        assert await measured_sizes(conn, [IDS[0]]) == {IDS[0]: measured}
        assert (await _view(conn, [IDS[0]]))[IDS[0]][0] == measured
    features = await MatchRepository(db).features(IDS[0])
    assert (features["measured_size"], features["size"]) == (measured, 1020)


@needs_tesseract
async def test_floorplan_areas_reads_the_plans_without_one(db, monkeypatch, capsys):
    await _scraped(db, IDS[0], "ITEST-M-ROMANS", size=1020)
    images = {f"floorplans/{IDS[0]}/total.jpeg": encoded(printed_plan(), "JPEG"),
              f"floorplans/{IDS[1]}/rooms.jpeg": encoded(printed_plan(None), "JPEG"),
              f"floorplans/{IDS[2]}/neither.png": encoded(printed_plan(None, sizes=False)),
              f"floorplans/{IDS[3]}/broken.png": b"not a picture",
              # a house drawn one floor per image, each with its own total
              f"floorplans/{IDS[5]}/floor0.jpeg": encoded(printed_plan(
                  "TOTAL FLOOR AREA : 541 sq.ft. (50.3 sq.m.) approx."), "JPEG"),
              f"floorplans/{IDS[5]}/floor1.jpeg": encoded(printed_plan(
                  "TOTAL FLOOR AREA : 385 sq.ft. (35.8 sq.m.) approx."), "JPEG")}
    async with db.acquire() as conn:
        for key in images:
            await record(conn, key.split("/")[1], [(key, f"https://media/{key}", None)])
        await record(conn, IDS[4], [(f"floorplans/{IDS[4]}/read.png", "https://media/e", None, 900, "TOTAL")])
    monkeypatch.setattr(cli, "_minio", lambda: (None, "bucket"))
    monkeypatch.setattr(cli, "_read_object", lambda client, bucket, key: images[key])

    assert await cli.floorplan_areas(db, everything=False, limit=None, dry_run=True) == 0
    assert "Dry run: nothing stored." in capsys.readouterr().out
    async with db.acquire() as conn:
        assert len([x for x in await to_read(conn) if x[0] in IDS]) == 6

    assert await cli.floorplan_areas(db, everything=False, limit=None, dry_run=False) == 0
    out = capsys.readouterr().out
    assert f"floorplans/{IDS[2]}/neither.png: no total printed, and 0 room size(s) read. OCR read:" in out
    assert f"floorplans/{IDS[3]}/broken.png: could not be read" in out
    assert ("Read 6 floorplan(s): 3 printed a total, 1 gave their rooms' sum, 1 gave no floor area, "
            "1 could not be read.") in out
    assert ("Listings with a printed total: 2. Their plans give the size of 1, their totals agreeing, repeating the "
            "house's or adding up to it; 1 give none") in out
    assert ("Of the 1, with an agent's size too: 1, of which 0 within 5% (0 by the living area or the parts printed "
            "apart only) and "
            "1 further apart; "
            "0 with no agent's size") in out
    assert f"  {IDS[0]}: plan 874 sq ft, agent 1,020 sq ft (14% apart)" in out
    assert f"  {IDS[5]}: no size from its plans: 541 sq ft printed; 385 sq ft printed" in out
    async with db.acquire() as conn:
        areas = await areas_for(conn, IDS[:5])
        assert [x for x in await to_read(conn) if x[0] in IDS] == [
            (IDS[2], f"floorplans/{IDS[2]}/neither.png"), (IDS[3], f"floorplans/{IDS[3]}/broken.png")]
    assert areas[IDS[0]][0][1:] == (874, "TOTAL")
    assert areas[IDS[1]][0][1:] == (ROOMS_SQFT, "ROOMS")
    assert areas[IDS[4]][0][1:] == (900, "TOTAL")                       # read before: not read again
    async with db.acquire() as conn:
        again = [x[0] for x in await to_read(conn, without_total=True) if x[0] in IDS]
    assert again == [IDS[1], IDS[2], IDS[3]]                           # the rooms' sum, and the two without any


async def test_alembic043_the_living_area_leaves_the_garage_and_porch_out(db):
    rooms = [{"name": "Reception Room", "kind": "living", "number": None, "size_m": [6.84, 4.03], "x": 0.3,
              "y": 0.3, "floor": "ground"},
             {"name": "Garage", "kind": "garage", "number": None, "size_m": [4.82, 2.59], "x": 0.1, "y": 0.8,
              "floor": "ground"},
             {"name": "Porch", "kind": "porch", "number": None, "size_m": None, "x": 0.2, "y": 0.9,
              "floor": "ground"}]
    porch = {**rooms[2], "size_m": [1.5, 1.2]}

    def key(name):
        return f"floorplans/{IDS[0]}/{name}.png"

    async def living(conn):
        rows = await conn.fetch("""SELECT image_key, living_area_sqft, living_area_exact FROM listing_floorplans
                                   WHERE listing_id = $1""", IDS[0])
        return {r["image_key"].rsplit("/", 1)[1][:-4]: (r["living_area_sqft"], r["living_area_exact"]) for r in rows}

    async with db.acquire() as conn:
        await record(conn, IDS[0], [
            StoredPlan(key("counts"), "https://media/1", None, 1179, "TOTAL", rooms, False),
            StoredPlan(key("apart"), "https://media/2", None, 1018, "TOTAL", rooms, True),
            StoredPlan(key("unknown"), "https://media/3", None, 1179, "TOTAL", rooms),     # read before 043
            StoredPlan(key("no_garage"), "https://media/4", None, 800, "TOTAL", [porch]),
            StoredPlan(key("unread"), "https://media/5", None, 800, "TOTAL")])
        assert await living(conn) == {
            "counts": (1045, False),        # 1,179 less the 12.5 m² garage; the porch has no dimensions
            "apart": (1018, False),         # the total leaves the garage out already
            "unknown": (None, None),        # a garage, and not known whether the total counts it
            "no_garage": (781, True),       # less the 1.8 m² porch
            "unread": (None, None)}         # rooms not read
        assert [x for x in await to_read(conn, garage_unknown=True) if x[0] == IDS[0]] == [(IDS[0], key("unknown"))]

        await set_area(conn, IDS[0], key("unknown"), 1179, "TOTAL", False)            # read again
        await set_rooms(conn, IDS[0], key("counts"), rooms[:2] + [porch])             # the porch measured
        found = await living(conn)
        assert (found["unknown"], found["counts"]) == ((1045, False), (1025, True))
        assert [x for x in await to_read(conn, garage_unknown=True) if x[0] == IDS[0]] == []
        await set_area(conn, IDS[0], key("apart"), None, None, True, 152)              # no area, no flag
        assert (await living(conn))["apart"] == (None, None)
        assert await conn.fetchval("SELECT area_garage_sqft FROM listing_floorplans WHERE image_key = $1",
                                   key("apart")) is None

        # Alembic 044: the garage's printed area, walls and store included, before its dimensions.
        await set_area(conn, IDS[0], key("unknown"), 1179, "TOTAL", False, 201)
        assert (await living(conn))["unknown"] == (978, False)         # 1,179 less 201; the porch unmeasured
        await record(conn, IDS[0], [StoredPlan(key("printed"), "https://media/6", None, 1018, "TOTAL", rooms, True,
                                               152)])
        assert (await living(conn))["printed"] == (1018, False)        # left out already; the porch unmeasured
        with pytest.raises(Exception):                                                 # a flag needs an area
            await conn.execute("UPDATE listing_floorplans SET area_excludes_garage = true WHERE image_key = $1",
                               key("apart"))


async def test_fr414_a_listing_s_plans_give_its_living_area_too(db, capsys):
    await _scraped(db, IDS[0], "ITEST-M-ROMANS", size=893)
    garage = [{"name": "Garage", "kind": "garage", "number": None, "size_m": [5.0, 5.0], "x": 0.1, "y": 0.8,
               "floor": "ground"}]
    async with db.acquire() as conn:
        await record(conn, IDS[0], [StoredPlan(f"floorplans/{IDS[0]}/a.png", "https://media/1", None, 1181, "TOTAL",
                                               garage, False)])
        await record(conn, IDS[1], [StoredPlan(f"floorplans/{IDS[1]}/b.png", "https://media/2", None, 874, "TOTAL"),
                                    StoredPlan(f"floorplans/{IDS[1]}/c.png", "https://media/3", None, 874, "TOTAL",
                                               [], False)])
        assert await measured_livings(conn, IDS[:2]) == {IDS[0]: 912, IDS[1]: None}    # one plan's rooms not read
        assert await _view(conn, IDS[:2]) == {IDS[0]: (1181, 912), IDS[1]: (874, None)}
    features = await MatchRepository(db).features(IDS[0])
    assert (features["measured_size"], features["measured_living"], features["size"]) == (1181, 912, 893)

    await cli._totals_against_agents(db, [IDS[0]])
    assert ("of which 1 within 5% (1 by the living area or the parts printed apart only) and 0 further apart"
            in capsys.readouterr().out)


async def test_fr414_the_plan_of_the_whole_house_gives_its_living_area_and_size_with_the_garage(db):
    # One floor per plan, and the whole house besides with its garage apart.
    async with db.acquire() as conn:
        await record(conn, IDS[0], [
            StoredPlan(f"floorplans/{IDS[0]}/floor0.png", "https://media/1", None, 481, "TOTAL", [], True, 150),
            StoredPlan(f"floorplans/{IDS[0]}/floor1.png", "https://media/2", None, 427, "TOTAL", [], False),
            StoredPlan(f"floorplans/{IDS[0]}/house.png", "https://media/3", None, 908, "TOTAL", [], True, 152)])
        assert await measured_sizes(conn, [IDS[0]]) == {IDS[0]: 908}
        assert await measured_livings(conn, [IDS[0]]) == {IDS[0]: 908}
        assert await measured_grosses(conn, [IDS[0]]) == {IDS[0]: 1060}
        assert await _view(conn, [IDS[0]]) == {IDS[0]: (908, 908)}


async def test_fr414_a_plan_printing_its_garage_apart_gives_its_size_with_the_garage_too(db, capsys):
    # "Approximate Area = 935 sq ft / Garage = 268 sq ft / Total = 1203 sq ft"; the agent quotes 1,203.
    await _scraped(db, IDS[0], "ITEST-M-ROMANS", size=1203)
    async with db.acquire() as conn:
        await record(conn, IDS[0], [StoredPlan(f"floorplans/{IDS[0]}/a.png", "https://media/1", None, 935, "TOTAL",
                                               [], True, 268)])
        await record(conn, IDS[1], [StoredPlan(f"floorplans/{IDS[1]}/b.png", "https://media/2", None, 1181, "TOTAL",
                                               [], False, 201)])
        assert await measured_grosses(conn, IDS[:2]) == {IDS[0]: 1203, IDS[1]: None}   # counted in the total already
    features = await MatchRepository(db).features(IDS[0])
    assert (features["measured_size"], features["measured_living"], features["measured_gross"]) == (935, 935, 1203)

    await cli._totals_against_agents(db, [IDS[0]])
    assert "of which 1 within 5% (1 by the living area or the parts printed apart only)" in capsys.readouterr().out


async def test_fr414_a_plan_printing_its_parts_apart_gives_its_size_with_them(db, capsys):
    # "Approximate Area = 814 sq ft / Outbuilding = 357 sq ft / Total = 1171 sq ft"; the agent quotes 1,163.
    await _scraped(db, IDS[0], "ITEST-M-ROMANS", size=1163)
    async with db.acquire() as conn:
        await record(conn, IDS[0], [StoredPlan(f"floorplans/{IDS[0]}/a.png", "https://media/1", None, 814, "TOTAL",
                                               [], False, None, 1171)])
        # the parts' total first, else the garage added to the total
        await record(conn, IDS[1], [StoredPlan(f"floorplans/{IDS[1]}/b.png", "https://media/2", None, 874, "TOTAL",
                                               [], True, 151, 1025)])
        assert await measured_grosses(conn, IDS[:2]) == {IDS[0]: 1171, IDS[1]: 1025}
        await set_area(conn, IDS[1], f"floorplans/{IDS[1]}/b.png", None, None, True, 151, 1025)   # no area, no total
        assert await measured_grosses(conn, [IDS[1]]) == {IDS[1]: None}
    features = await MatchRepository(db).features(IDS[0])
    assert (features["measured_size"], features["measured_gross"], features["size"]) == (814, 1171, 1163)

    await cli._totals_against_agents(db, [IDS[0]])
    assert "of which 1 within 5% (1 by the living area or the parts printed apart only)" in capsys.readouterr().out


async def test_fr414_a_house_drawn_with_its_garage_apart_gives_its_living_area_and_size_with_the_garage(db):
    # 93596820: Building 1 floor by floor and whole, Building 2 the garage, and all the buildings.
    plans = {"ALL_BUILD": 854, "BUILD01": 702, "BUILD01-FLOOR00": 368, "BUILD01-FLOOR01": 334, "BUILD02-FLOOR00": 152}
    await _scraped(db, IDS[0], "ITEST-M-ROMANS")
    async with db.acquire() as conn:
        await record(conn, IDS[0], [StoredPlan(f"floorplans/{IDS[0]}/{name}.png", f"https://media/{name}", None, sqft,
                                               "TOTAL", []) for name, sqft in plans.items()])
        assert await measured_sizes(conn, [IDS[0]]) == {IDS[0]: 702}
        assert await measured_livings(conn, [IDS[0]]) == {IDS[0]: 702}
        assert await measured_grosses(conn, [IDS[0]]) == {IDS[0]: 854}
        assert await _view(conn, [IDS[0]]) == {IDS[0]: (702, 702)}
    features = await MatchRepository(db).features(IDS[0])
    assert (features["measured_size"], features["measured_living"], features["measured_gross"]) == (702, 702, 854)


async def test_fr414_a_house_s_plan_printed_twice_gives_its_living_area_and_size_with_the_garage(db):
    async with db.acquire() as conn:
        await record(conn, IDS[0], [
            StoredPlan(f"floorplans/{IDS[0]}/a.png", "https://media/1", None, 857, "TOTAL", [], True, 150),
            StoredPlan(f"floorplans/{IDS[0]}/b.png", "https://media/2", None, 132, "TOTAL", [], False),
            StoredPlan(f"floorplans/{IDS[0]}/c.png", "https://media/3"),
            StoredPlan(f"floorplans/{IDS[0]}/d.png", "https://media/4", None, 857, "TOTAL", [], True, 150)])
        assert await measured_sizes(conn, [IDS[0]]) == {IDS[0]: 857}
        assert await measured_livings(conn, [IDS[0]]) == {IDS[0]: 857}
        assert await measured_grosses(conn, [IDS[0]]) == {IDS[0]: 1007}
        assert await _view(conn, [IDS[0]]) == {IDS[0]: (857, 857)}


async def test_compare_shows_each_listing_s_floor_area(db, capsys):
    await _scraped(db, IDS[0], "ITEST-M-ROMANS")
    await _scraped(db, IDS[1], "ITEST-M-DAVIS", lat=51.45010)
    async with db.acquire() as conn:
        await record(conn, IDS[0], [(f"floorplans/{IDS[0]}/a.png", "https://media/1", WALLS, 874, "TOTAL"),
                                    (f"floorplans/{IDS[0]}/b.png", "https://media/2", None, 512, "ROOMS")])

    await cli.compare(db, IDS[0], IDS[1])

    assert (f"  Floor area read from the floorplans: {IDS[0]}: 874 sq ft printed, 512 sq ft from its rooms; "
            f"{IDS[1]}: no floorplan stored") in capsys.readouterr().out


# ---------------------------------------------------------------------------
# Rooms (FR-7.21)
# ---------------------------------------------------------------------------

KITCHEN = {"name": "Kitchen", "kind": "kitchen", "x": 0.25, "y": 0.22, "number": None, "size_m": [4.27, 3.66],
           "floor": "ground"}


async def test_fr721_a_plan_s_rooms_are_stored_as_json(db):
    async with db.acquire() as conn:
        await record(conn, IDS[0], [StoredPlan(f"floorplans/{IDS[0]}/a.png", "https://media/1", WALLS, 874, "TOTAL",
                                               [KITCHEN]),
                                    StoredPlan(f"floorplans/{IDS[0]}/b.png", "https://media/2", WALLS, None, None, []),
                                    StoredPlan(f"floorplans/{IDS[0]}/c.png", "https://media/3", WALLS)])
        assert (await rooms_for(conn, [IDS[0]]))[IDS[0]] == [
            (f"floorplans/{IDS[0]}/a.png", [KITCHEN]), (f"floorplans/{IDS[0]}/b.png", []),
            (f"floorplans/{IDS[0]}/c.png", None)]
        assert [x for x in await rooms_to_read(conn) if x[0] == IDS[0]] == [(IDS[0], f"floorplans/{IDS[0]}/c.png")]
        await set_rooms(conn, IDS[0], f"floorplans/{IDS[0]}/c.png", [])
        assert [x for x in await rooms_to_read(conn) if x[0] == IDS[0]] == []
        assert len([x for x in await rooms_to_read(conn, everything=True) if x[0] == IDS[0]]) == 3
        with pytest.raises(Exception):                                  # an array, or nothing
            await conn.execute("UPDATE listing_floorplans SET rooms = '{}'::jsonb WHERE listing_id = $1", IDS[0])


@pytest.mark.skipif(shutil.which("tesseract") is None, reason="Tesseract is not installed")
async def test_floorplan_rooms_reads_the_plans_whose_rooms_are_not_read(db, monkeypatch, capsys):
    images = {f"floorplans/{IDS[0]}/rooms.jpeg": encoded(printed_plan(heading="GROUND FLOOR"), "JPEG"),
              f"floorplans/{IDS[1]}/blank.png": encoded(Image.new("RGB", (800, 600), "white")),
              f"floorplans/{IDS[2]}/broken.png": b"not a picture"}
    async with db.acquire() as conn:
        for key in images:
            await record(conn, key.split("/")[1], [(key, f"https://media/{key}", None)])
        await record(conn, IDS[3], [StoredPlan(f"floorplans/{IDS[3]}/read.png", "https://media/d", None, None, None,
                                               [KITCHEN])])
    monkeypatch.setattr(cli, "_minio", lambda: (None, "bucket"))
    monkeypatch.setattr(cli, "_read_object", lambda client, bucket, key: images[key])

    assert await cli.floorplan_rooms(db, everything=False, limit=None, dry_run=True) == 0
    assert "Dry run: nothing stored." in capsys.readouterr().out
    async with db.acquire() as conn:
        assert len([x for x in await rooms_to_read(conn) if x[0] in IDS]) == 3

    assert await cli.floorplan_rooms(db, everything=False, limit=None, dry_run=False) == 0
    out = capsys.readouterr().out
    assert f"floorplans/{IDS[1]}/blank.png: OCR read no text" in out
    assert f"floorplans/{IDS[2]}/broken.png: could not be read" in out
    assert "Read 2 floorplan(s): 1 named two rooms or more, 0 one, 1 none; 1 could not be read." in out
    assert "Rooms: 4, 4 of them with their dimensions; floor headings on 1 plan(s)." in out
    assert "By kind: bedroom 2, kitchen 1, living 1" in out
    async with db.acquire() as conn:
        rooms = await rooms_for(conn, IDS[:4])
    assert sorted((r["name"], tuple(r["size_m"]), r["floor"]) for r in rooms[IDS[0]][0][1]) == [
        ("Bedroom", (3.2, 2.9), "ground"), ("Bedroom 2", (3.05, 2.74), "ground"),
        ("Kitchen", (4.27, 3.66), "ground"), ("Living Room", (5.18, 3.66), "ground")]
    assert rooms[IDS[1]][0][1] == [] and rooms[IDS[2]][0][1] is None
    assert rooms[IDS[3]][0][1] == [KITCHEN]                         # read before: not read again


async def test_compare_shows_the_rooms_of_each_plan(db, capsys):
    await _scraped(db, IDS[0], "ITEST-M-ROMANS")
    await _scraped(db, IDS[1], "ITEST-M-DAVIS", lat=51.45010)
    bedroom = {**KITCHEN, "name": "Bedroom 2", "kind": "bedroom", "number": 2, "size_m": None, "floor": "first"}
    async with db.acquire() as conn:
        await record(conn, IDS[0], [StoredPlan(f"floorplans/{IDS[0]}/a.png", "https://media/1", WALLS, None, None,
                                               [KITCHEN, bedroom])])
        await record(conn, IDS[1], [StoredPlan(f"floorplans/{IDS[1]}/b.png", "https://media/2", WALLS)])

    await cli.compare(db, IDS[0], IDS[1])

    out = capsys.readouterr().out
    assert f"  Rooms on {IDS[0]}'s a.png: ground: Kitchen 4.27 x 3.66; first: Bedroom 2" in out
    assert f"  Rooms on {IDS[1]}'s b.png: not read yet (floorplan-rooms)" in out
