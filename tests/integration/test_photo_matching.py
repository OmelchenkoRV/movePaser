"""
Photo matching, tier 1, against the test database (FR-7.1 to FR-7.7,
FR-7.13): AC-4, AC-15, AC-16, AC-19 and AC-29.

The photos are synthetic (tests/fixtures/photos.py) and fingerprinted
with the real hash, except where a test needs two hashes a set number of
bits apart.
"""
from datetime import timedelta

import asyncpg
import pytest

from db.config import DB_CONFIG
from db.photo_matching import PHOTO_HASH, compare_listings, match_photos
from db.repositories.dwellings import DwellingRepository
from db.repositories.listings import ListingRepository
from db.repositories.matches import MatchRepository
from db.repositories.photos import FREQUENT_HASH_DWELLINGS, store_hashes
from db.repositories.watchlist import WatchlistRepository
from tests.fixtures.photos import floorplan, jpeg, photo
from utils.photo_fingerprint import fingerprint
from workers.push.ntfy import PublishResult
from workers.push.step import PushSettings, run_push_step

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.asyncio]

IDS = [f"995000{n:02d}" for n in range(1, 21)]
BRANCHES = {"ITEST-P-ROMANS": "Romans, Reading", "ITEST-P-DAVIS": "Davis Tate, Reading"}
TERRACED = 1
LAT, LON = 51.4500, -1.0200
METRE = 1 / 111_320          # one metre of latitude, in degrees


@pytest.fixture
async def pool():
    pool = await asyncpg.create_pool(**DB_CONFIG, min_size=1, max_size=3)
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM watchlist WHERE active") == 0, \
            "another watch is active in the test database"
        start = await conn.fetchval("SELECT COALESCE(max(id), 0) FROM dwellings")
        address_start = await conn.fetchval("SELECT COALESCE(max(id), 0) FROM addresses")
    try:
        yield pool
    finally:
        async with pool.acquire() as conn:
            await conn.execute("DELETE FROM push_log WHERE event_key LIKE 'match:99500%'")
            await conn.execute(
                """DELETE FROM push_log WHERE event_key IN (
                       SELECT 'snapshot:' || id::text FROM listing_snapshots WHERE listing_id = ANY($1::text[]))""",
                IDS)
            await conn.execute("DELETE FROM listing_image_hashes WHERE listing_id = ANY($1::text[])", IDS)
            await conn.execute("DELETE FROM listing_matches WHERE listing_id_a = ANY($1::text[]) "
                               "OR listing_id_b = ANY($1::text[])", IDS)
            await conn.execute("DELETE FROM watchlist WHERE dwelling_id > $1", start)
            await conn.execute("DELETE FROM dwelling_verdicts WHERE dwelling_id > $1", start)
            await conn.execute("DELETE FROM listings WHERE listing_id = ANY($1::text[])", IDS)
            await conn.execute("UPDATE dwellings SET merged_into = NULL WHERE id > $1", start)
            await conn.execute("DELETE FROM dwellings WHERE id > $1", start)
            await conn.execute("DELETE FROM listing_snapshots WHERE listing_id = ANY($1::text[])", IDS)
            await conn.execute("DELETE FROM listing_state WHERE listing_id = ANY($1::text[])", IDS)
            await conn.execute("DELETE FROM addresses WHERE id > $1", address_start)
            await conn.execute("DELETE FROM agents WHERE rightmove_branch_id = ANY($1::text[])", list(BRANCHES))
        await pool.close()


async def _scraped(pool, listing_id, branch, *, building="Itest Heron Way", metres_north=0, bedrooms="3",
                   status=None, history=(), days_ago=1):
    """A listing scraped live, with its listings row and dwelling as the
    scraper creates them. history: earlier (status, days ago) snapshots;
    the latest snapshot is days_ago old."""
    async with pool.acquire() as conn:
        address_id = await conn.fetchval(
            "INSERT INTO addresses (building, display_address) VALUES ($1, $1 || ', Reading') RETURNING id", building)
        status_ids = {}
        for name in {s for s, _ in history} | {status}:
            if name:
                status_ids[name] = await conn.fetchval(
                    """INSERT INTO statuses (name) VALUES ($1)
                       ON CONFLICT (name) DO UPDATE SET name = EXCLUDED.name RETURNING id""", name)
        for name, days in [*history, (status, days_ago)]:
            await conn.execute(
                """INSERT INTO listing_snapshots (id, listing_id, price, bedrooms, property_type_id, latitude,
                                                  longitude, address_id, status_id, created_at)
                   VALUES (gen_random_uuid(), $1, 350000, $2, $3, $4, $5, $6, $7,
                           (now() - make_interval(days => $8))::timestamp)""",
                listing_id, bedrooms, TERRACED, LAT + metres_north * METRE, LON, address_id,
                status_ids.get(name), days)
        await conn.execute(
            "INSERT INTO listing_state (listing_id, url, scrape_status) VALUES ($1, $2, 'completed')",
            listing_id, f"https://www.rightmove.co.uk/properties/{listing_id}")
        agent_id = await conn.fetchval(
            """INSERT INTO agents (rightmove_branch_id, name) VALUES ($1, $2)
               ON CONFLICT (rightmove_branch_id) DO UPDATE SET name = EXCLUDED.name RETURNING id""",
            branch, BRANCHES[branch])
    return await ListingRepository(pool).record_live_scrape(listing_id, agent_id)


async def _photos(pool, listing_id, images):
    """Store the fingerprints of `images` (bytes) as the image task does."""
    rows = []
    for index, data in enumerate(images):
        result = fingerprint(data)
        rows.append((f"properties/{listing_id}/{index}.jpg", result.phash, result.white_ratio))
    async with pool.acquire() as conn:
        return await store_hashes(conn, listing_id, rows)


async def _rows(pool, listing_id, rows):
    """Store hash rows given as (phash, white_ratio)."""
    async with pool.acquire() as conn:
        await store_hashes(conn, listing_id, [
            (f"properties/{listing_id}/{i}.jpg", phash, white) for i, (phash, white) in enumerate(rows)])


async def _dwelling(pool, listing_id):
    return (await DwellingRepository(pool).for_listing(listing_id))["id"]


# ---------------------------------------------------------------------------
# Storing fingerprints (FR-7.1)
# ---------------------------------------------------------------------------


async def test_fr71_storing_replaces_positional_keys_and_removes_the_rest(pool):
    assert await _photos(pool, IDS[0], [jpeg(photo(1)), jpeg(photo(2)), jpeg(photo(3))]) == (3, 0)
    assert await _photos(pool, IDS[0], [jpeg(photo(7)), jpeg(photo(2))]) == (2, 1)
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT image_key, phash FROM listing_image_hashes WHERE listing_id = $1 ORDER BY image_key", IDS[0])
    assert [r["image_key"] for r in rows] == [f"properties/{IDS[0]}/0.jpg", f"properties/{IDS[0]}/1.jpg"]
    assert rows[0]["phash"] == fingerprint(jpeg(photo(7))).phash


# ---------------------------------------------------------------------------
# Matching (FR-7.3 to FR-7.7, FR-7.13)
# ---------------------------------------------------------------------------


async def test_ac15_reused_photos_60_m_apart_merge_the_houses(pool):
    a, b = IDS[0], IDS[1]
    await _scraped(pool, a, "ITEST-P-ROMANS")
    await _scraped(pool, b, "ITEST-P-DAVIS", metres_north=60)
    await _photos(pool, a, [jpeg(photo(s)) for s in (1, 2, 3, 4)])
    await _photos(pool, b, [jpeg(photo(1, (320, 240)), 60), jpeg(photo(9)),
                            jpeg(photo(2, (1024, 768)), 95), jpeg(photo(3, (800, 600)))])

    found = await match_photos(pool, b)

    assert [(m.other_listing_id, m.confidence, len(m.pairs), m.stored) for m in found] == [(a, "MATCH", 3, True)]
    row = await MatchRepository(pool).get(a, b)
    assert (row["confidence"], row["match_basis"], row["photo_matches"]) == ("MATCH", PHOTO_HASH, 3)
    assert await _dwelling(pool, a) == await _dwelling(pool, b) == found[0].dwelling_id


async def test_beyond_200_m_or_on_another_street_no_comparison(pool):
    await _scraped(pool, IDS[0], "ITEST-P-ROMANS")
    await _scraped(pool, IDS[1], "ITEST-P-DAVIS", metres_north=250)
    await _scraped(pool, IDS[2], "ITEST-P-DAVIS", building="Itest Kestrel Way", metres_north=10)
    for listing_id in IDS[:3]:
        await _photos(pool, listing_id, [jpeg(photo(1)), jpeg(photo(2))])

    assert await match_photos(pool, IDS[0]) == []


async def test_ac16_images_in_more_than_5_houses_are_ignored(pool):
    a, b = IDS[0], IDS[1]
    await _scraped(pool, a, "ITEST-P-ROMANS")
    await _scraped(pool, b, "ITEST-P-DAVIS", metres_north=20)
    epc, logo = 0x0F0F_0F0F_0F0F_0F0F, 0x3333_5555_7777_1111
    others = IDS[10:10 + FREQUENT_HASH_DWELLINGS]
    for n, listing_id in enumerate(others):          # five more houses elsewhere with the same chart and logo
        await _scraped(pool, listing_id, "ITEST-P-ROMANS", building=f"Itest Road {n}")
        await _rows(pool, listing_id, [(epc, 0.20), (logo, 0.10)])
    await _rows(pool, a, [(epc, 0.20), (logo, 0.10), (fingerprint(jpeg(photo(1))).phash, 0.0)])
    await _rows(pool, b, [(epc, 0.20), (logo, 0.10), (fingerprint(jpeg(photo(5))).phash, 0.0)])

    assert await match_photos(pool, b) == []
    comparison = await compare_listings(pool, a, b)
    assert (comparison.frequent, comparison.pairs, comparison.would_store) == ((2, 2), [], None)
    assert await MatchRepository(pool).get(a, b) is None


async def test_ac19_different_house_numbers_are_kept_for_review(pool):
    a, b = IDS[0], IDS[1]
    await _scraped(pool, a, "ITEST-P-ROMANS", building="14 Itest Tyle Road")
    await _scraped(pool, b, "ITEST-P-DAVIS", building="16 Itest Tyle Road", metres_north=8)
    await _photos(pool, a, [jpeg(photo(s)) for s in (1, 2, 3)])
    await _photos(pool, b, [jpeg(photo(s)) for s in (1, 2, 3)])

    found = await match_photos(pool, b)

    assert [(m.confidence, m.reason, m.dwelling_id) for m in found] == [("POSSIBLE", "different_house_numbers", None)]
    row = await MatchRepository(pool).get(a, b)
    assert (row["confidence"], row["match_basis"], row["photo_matches"]) == ("POSSIBLE", PHOTO_HASH, 3)
    assert await _dwelling(pool, a) != await _dwelling(pool, b)


async def test_ac29_floorplans_are_not_compared_but_a_bright_room_is(pool):
    a, b = IDS[0], IDS[1]
    await _scraped(pool, a, "ITEST-P-ROMANS")
    await _scraped(pool, b, "ITEST-P-DAVIS", metres_north=15)
    white = fingerprint(jpeg(floorplan(1))).white_ratio
    assert white >= 0.5
    plan_1, plan_2 = 0x1234_5678_9ABC_DEF0, 0x0FED_CBA9_8765_4321
    bright = fingerprint(jpeg(photo(4, bright=True))).phash
    # Two plans each, their hashes 2 and 3 bits apart; one shared bright room at a white share of 0.45.
    await _rows(pool, a, [(plan_1, white), (plan_2, white), (bright, 0.45)])
    await _rows(pool, b, [(plan_1 ^ 0b11, white), (plan_2 ^ 0b111, white), (bright, 0.45)])

    assert await match_photos(pool, b) == []
    comparison = await compare_listings(pool, a, b)
    assert comparison.white_canvas == (2, 2)
    assert [bits for _, _, bits in comparison.pairs] == [0]            # the bright room was compared

    # A second shared room makes two pairs: a match.
    room = fingerprint(jpeg(photo(6))).phash
    await _rows(pool, a, [(plan_1, white), (plan_2, white), (bright, 0.45), (room, 0.02)])
    await _rows(pool, b, [(plan_1 ^ 0b11, white), (plan_2 ^ 0b111, white), (bright, 0.45), (room, 0.02)])
    assert [len(m.pairs) for m in await match_photos(pool, b)] == [2]


async def test_one_agent_two_live_listings_never_match(pool):
    await _scraped(pool, IDS[0], "ITEST-P-ROMANS")
    await _scraped(pool, IDS[1], "ITEST-P-ROMANS", metres_north=30)
    for listing_id in IDS[:2]:
        await _photos(pool, listing_id, [jpeg(photo(1)), jpeg(photo(2))])

    assert await match_photos(pool, IDS[1]) == []


async def test_dry_run_and_rejected_pairs_store_nothing(pool):
    a, b = IDS[0], IDS[1]
    await _scraped(pool, a, "ITEST-P-ROMANS")
    await _scraped(pool, b, "ITEST-P-DAVIS", metres_north=20)
    await _photos(pool, a, [jpeg(photo(1)), jpeg(photo(2))])
    await _photos(pool, b, [jpeg(photo(1)), jpeg(photo(2))])

    found = await match_photos(pool, b, apply=False)
    assert [(m.confidence, m.stored) for m in found] == [("MATCH", False)]
    assert await MatchRepository(pool).get(a, b) is None

    await DwellingRepository(pool).reject(a, b)
    found = await match_photos(pool, b)
    assert [m.stored for m in found] == [False]
    assert (await MatchRepository(pool).get(a, b))["status"] == "rejected"
    assert await _dwelling(pool, a) != await _dwelling(pool, b)


class _Ntfy:
    def __init__(self):
        self.calls = []

    async def publish(self, topic, title, message, priority=3, tags=(), click=None):
        self.calls.append(dict(title=title, message=message, click=click))
        return PublishResult(ok=True, attempts=1, http_status=200)


async def test_ac4_a_new_listing_of_a_watched_house_found_by_photos(pool):
    old, new = IDS[0], IDS[1]
    await _scraped(pool, old, "ITEST-P-ROMANS", status="OFF THE MARKET", history=[(None, 60)], days_ago=20)
    house = await _dwelling(pool, old)
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO watchlist (dwelling_id, added_via_listing_id, reason, added_at)
               VALUES ($1, $2, 'Waiting for it to come back', now() - interval '30 days')""", house, old)
    watch_before = await WatchlistRepository(pool).get(house)
    await _photos(pool, old, [jpeg(photo(s)) for s in (1, 2, 3)])

    await _scraped(pool, new, "ITEST-P-DAVIS", metres_north=40, days_ago=0)
    await _photos(pool, new, [jpeg(photo(2, (480, 360))), jpeg(photo(3, (480, 360))), jpeg(photo(8))])
    found = await match_photos(pool, new)

    assert [(m.confidence, m.dwelling_id) for m in found] == [("MATCH", house)]
    assert await _dwelling(pool, new) == house                        # the new listing joins the house
    ntfy = _Ntfy()
    settings = PushSettings(url="http://ntfy", topic="itest", token="tk")
    stats = await run_push_step(settings, ntfy)
    await run_push_step(settings, ntfy)
    assert len(ntfy.calls) == 1 and stats["folded"] == 1               # one push: the new listing's own is folded in
    assert ntfy.calls[0]["message"].startswith("Matched: 2 matching photos")
    assert ntfy.calls[0]["click"] == f"https://www.rightmove.co.uk/properties/{new}"
    assert await WatchlistRepository(pool).get(house) == watch_before   # the watch is unchanged...
    async with pool.acquire() as conn:
        due = await WatchlistRepository(pool).due_listings(await conn.fetchval("SELECT now()"))
    assert new in [row["listing_id"] for row in due]                  # ...and the next run checks the new listing


# ---------------------------------------------------------------------------
# manage_photos.py (FR-7.2, FR-7.13, the phase 7 measurement)
# ---------------------------------------------------------------------------


class _Object:
    def __init__(self, data):
        self.data = data

    def read(self):
        return self.data

    def close(self):
        pass

    def release_conn(self):
        pass


class _MinIO:
    def __init__(self, objects):
        self.objects = objects

    def get_object(self, bucket, key):
        if key not in self.objects:
            raise KeyError(key)
        return _Object(self.objects[key])


async def test_backfill_whitest_compare_report_and_match(pool, monkeypatch, capsys, tmp_path):
    import json

    import manage_photos as cli
    a, b = IDS[0], IDS[1]
    await _scraped(pool, a, "ITEST-P-ROMANS")
    await _scraped(pool, b, "ITEST-P-DAVIS", metres_north=30)
    images = {
        a: [jpeg(photo(1)), jpeg(photo(2)), jpeg(floorplan(1))],
        b: [jpeg(photo(1, (400, 300))), jpeg(photo(2, (400, 300))), None],      # the third is missing from MinIO
    }
    objects = {}
    async with pool.acquire() as conn:
        for listing_id, files in images.items():
            keys = [f"properties/{listing_id}/{i}.jpg" for i in range(len(files))]
            objects.update({k: f for k, f in zip(keys, files) if f is not None})
            await conn.execute(
                """UPDATE listing_snapshots SET minio_images = $2
                   WHERE id = (SELECT id FROM v_listing_latest WHERE listing_id = $1)""",
                listing_id, json.dumps({"keys": keys, "count": len(keys)}))
    monkeypatch.setattr(cli, "_minio", lambda: (_MinIO(objects), "bucket"))

    assert await cli.backfill(pool, [a, b], False, None) == 0
    out = capsys.readouterr().out
    assert "2 listing(s) with stored images; 2 to hash." in out
    assert "5 image(s) hashed, 1 could not be read" in out
    await cli.backfill(pool, [a, b], False, None)
    assert "; 1 to hash." in capsys.readouterr().out      # b is still missing a key, so it is tried again

    await cli.whitest(pool, 5, str(tmp_path))
    out = capsys.readouterr().out
    assert f"{a:<11} properties/{a}/2.jpg" in out.split("whitest:")[1].splitlines()[1]
    assert any(p.name.endswith(f"_{a}_2.jpg") for p in tmp_path.iterdir())

    await cli.compare(pool, a, b)
    out = capsys.readouterr().out
    assert "a photo candidate" in out and "Matching pairs (at most 8 bits apart): 2" in out
    assert "would store a MATCH" in out and "1 white canvas" in out

    await cli.match(pool, [a, b], False)
    assert "Photo matches: 1 MATCH, 0 POSSIBLE. Dry run" in capsys.readouterr().out
    assert await MatchRepository(pool).get(a, b) is None
    await cli.match(pool, [a, b], True)
    assert "stored, house" in capsys.readouterr().out
    assert await _dwelling(pool, a) == await _dwelling(pool, b)

    await cli.report(pool)
    out = capsys.readouterr().out
    assert "MATCH by PHOTO_HASH" in out
