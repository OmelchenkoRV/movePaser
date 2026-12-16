"""
Photo matching, tier 1, against the test database (FR-7.1 to FR-7.7,
FR-7.13): AC-4, AC-15, AC-16, AC-19 and AC-29, and the coverage and
share changes after the first measurement (photos of an earlier gallery
kept, photos fetched again when the gallery grows, one agent's live
listings stored for review).

The photos are synthetic (tests/fixtures/photos.py) and fingerprinted
with the real hash, except where a test needs two hashes a set number of
bits apart.
"""
import random
from datetime import timedelta

import asyncpg
import pytest

from db.config import DB_CONFIG
from db.photo_matching import LOW_SHARE, PHOTO_HASH, compare_listings, match_photos
from db.repositories.app_settings import AppSettingsRepository
from db.repositories.dwellings import DwellingRepository
from db.repositories.listings import ListingRepository
from db.repositories.matches import MatchRepository
from db.repositories.photos import FREQUENT_HASH_DWELLINGS, last_gallery_size, store_hashes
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
        # One address row per listing, with its own display text: production
        # keeps display addresses unique (Alembic 027).
        address_id = await conn.fetchval(
            "INSERT INTO addresses (building, display_address) VALUES ($1, $1 || ', Reading, ' || $2) RETURNING id",
            building, listing_id)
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


async def _hashed(pool, listing_id):
    async with pool.acquire() as conn:
        return {r["image_key"].rsplit("/", 1)[1]: r["phash"] for r in await conn.fetch(
            "SELECT image_key, phash FROM listing_image_hashes WHERE listing_id = $1", listing_id)}


async def test_fr71_storing_replaces_its_keys_and_keeps_the_earlier_gallery(pool):
    assert await _photos(pool, IDS[0], [jpeg(photo(1)), jpeg(photo(2)), jpeg(photo(3))]) == (3, 0)
    assert await _photos(pool, IDS[0], [jpeg(photo(7)), jpeg(photo(2))]) == (2, 0)
    hashed = await _hashed(pool, IDS[0])
    assert sorted(hashed) == ["0.jpg", "1.jpg", "2.jpg"]          # 2.jpg is still in MinIO, from the larger gallery
    assert hashed["0.jpg"] == fingerprint(jpeg(photo(7))).phash
    assert hashed["2.jpg"] == fingerprint(jpeg(photo(3))).phash


async def test_fr71_the_image_task_keeps_earlier_photos_and_records_the_gallery_size(pool, monkeypatch):
    monkeypatch.setenv("MINIO_ACCESS_KEY", "test")
    monkeypatch.setenv("MINIO_SECRET_KEY", "test")
    from workers import image_tasks
    listing_id = IDS[0]
    await _scraped(pool, listing_id, "ITEST-P-ROMANS")
    await _photos(pool, listing_id, [jpeg(photo(s)) for s in (1, 2, 3, 4)])
    keys = [f"properties/{listing_id}/{i}.jpg" for i in range(2)]
    new = fingerprint(jpeg(photo(8)))

    # The gallery shrank to three photos: 0.jpg is a new picture, 1.jpg
    # could not be fingerprinted, 2.jpg failed to download.
    await image_tasks._save_images(listing_id, keys, [(keys[0], new.phash, new.white_ratio)], attempted=3)

    hashed = await _hashed(pool, listing_id)
    assert sorted(hashed) == ["0.jpg", "2.jpg", "3.jpg"]          # 1.jpg holds another picture now, unhashed
    assert hashed["0.jpg"] == new.phash
    async with pool.acquire() as conn:
        assert await last_gallery_size(conn, listing_id) == 3     # the photos tried, not the two stored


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
    assert (found[0].compared, found[0].share) == (4, 0.75)
    row = await MatchRepository(pool).get(a, b)
    assert (row["confidence"], row["match_basis"], row["photo_matches"], row["photos_compared"]) == \
        ("MATCH", PHOTO_HASH, 3, 4)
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


async def test_a_bedroom_count_one_apart_is_compared_and_kept_for_review(pool, capsys):
    """Agents disagree about a box room: the same photos under a count one
    apart are stored for review, and never merged; two apart are not
    compared."""
    a, b, c = IDS[0], IDS[1], IDS[2]
    await _scraped(pool, a, "ITEST-P-ROMANS", bedrooms="4")
    await _scraped(pool, b, "ITEST-P-DAVIS", metres_north=8)
    await _scraped(pool, c, "ITEST-P-DAVIS", metres_north=16, bedrooms="5")
    for listing_id in (a, b, c):
        await _photos(pool, listing_id, [jpeg(photo(s)) for s in (1, 2, 3)])

    found = await match_photos(pool, b)

    assert [(m.other_listing_id, m.confidence, m.reason, m.dwelling_id) for m in found] == \
        [(a, "POSSIBLE", "bedrooms_differ", None)]
    assert await MatchRepository(pool).get(b, c) is None
    assert await _dwelling(pool, a) != await _dwelling(pool, b)
    assert (await compare_listings(pool, a, b)).would_store == "POSSIBLE"
    assert not (await compare_listings(pool, b, c)).candidate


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


async def test_one_agent_two_live_listings_are_kept_for_review_not_merged(pool):
    # FR-4.4 for photos: an agent's two live listings never merge, but
    # shared photos point to a relist left up, so the pair is stored.
    a, b = IDS[0], IDS[1]
    await _scraped(pool, a, "ITEST-P-ROMANS")
    await _scraped(pool, b, "ITEST-P-ROMANS", metres_north=30)
    for listing_id in (a, b):
        await _photos(pool, listing_id, [jpeg(photo(1)), jpeg(photo(2))])

    found = await match_photos(pool, b)

    assert [(m.confidence, m.reason, m.stored, m.dwelling_id) for m in found] == \
        [("POSSIBLE", "same_agent", True, None)]
    row = await MatchRepository(pool).get(a, b)
    assert (row["confidence"], row["match_basis"], row["photos_compared"]) == ("POSSIBLE", PHOTO_HASH, 2)
    assert await _dwelling(pool, a) != await _dwelling(pool, b)
    assert (await compare_listings(pool, a, b)).would_store == "POSSIBLE"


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
    assert ntfy.calls[0]["message"].startswith("Matched: 2 of 3 photos match (67%)")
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


class _Listed:
    def __init__(self, name, modified):
        self.object_name, self.last_modified, self.is_dir = name, modified, False


class _MinIO:
    """objects: {key: (bytes, last modified)}."""

    def __init__(self, objects):
        self.objects = objects

    def list_objects(self, bucket, prefix="", recursive=False):
        return [_Listed(k, modified) for k, (_, modified) in sorted(self.objects.items()) if k.startswith(prefix)]

    def get_object(self, bucket, key):
        if key not in self.objects:
            raise KeyError(key)
        return _Object(self.objects[key][0])


async def test_backfill_whitest_compare_report_and_match(pool, monkeypatch, capsys, tmp_path):
    from datetime import datetime, timezone

    import manage_photos as cli
    a, b, unknown = IDS[0], IDS[1], IDS[19]
    await _scraped(pool, a, "ITEST-P-ROMANS")
    await _scraped(pool, b, "ITEST-P-DAVIS", metres_north=30)
    written = datetime.now(timezone.utc) - timedelta(days=1)
    images = {
        # 3.jpg is from an earlier, larger gallery: no snapshot names it any more.
        a: [jpeg(photo(1)), jpeg(photo(2)), jpeg(floorplan(1)), jpeg(photo(5))],
        b: [jpeg(photo(1, (400, 300))), jpeg(photo(2, (400, 300))), b"not an image", jpeg(photo(9))],
        unknown: [jpeg(photo(3))],                  # a folder of a listing with no snapshot
    }
    objects = {f"properties/{x}/{i}.jpg": (data, written) for x, files in images.items() for i, data in enumerate(files)}
    monkeypatch.setattr(cli, "_minio", lambda: (_MinIO(objects), "bucket"))

    assert await cli.backfill(pool, [a, b, unknown], False, None) == 0
    out = capsys.readouterr().out
    assert ("8 image(s) in MinIO for 2 listing(s) (and 1 folder(s) of listings with no snapshot, skipped); "
            "8 to hash and 0 row(s) to remove, in 2 listing(s).") in out
    assert "7 image(s) hashed, 1 could not be read" in out
    await cli.backfill(pool, [a, b], False, None)
    assert "; 1 to hash and 0 row(s) to remove, in 1 listing(s)." in capsys.readouterr().out   # the broken one again

    # A later image task wrote another picture to a's 1.jpg, and 3.jpg was deleted.
    objects[f"properties/{a}/1.jpg"] = (jpeg(photo(2, (640, 480))), datetime.now(timezone.utc) + timedelta(hours=1))
    del objects[f"properties/{a}/3.jpg"]
    await cli.backfill(pool, [a, b], False, None)
    out = capsys.readouterr().out
    assert "; 2 to hash and 1 row(s) to remove, in 2 listing(s)." in out
    assert "1 row(s) of removed objects deleted" in out
    hashed = await _hashed(pool, a)
    assert sorted(hashed) == ["0.jpg", "1.jpg", "2.jpg"]
    assert hashed["1.jpg"] == fingerprint(jpeg(photo(2, (640, 480)))).phash

    await cli.whitest(pool, 5, str(tmp_path))
    out = capsys.readouterr().out
    assert f"{a:<11} properties/{a}/2.jpg" in out.split("whitest:")[1].splitlines()[1]
    assert any(p.name.endswith(f"_{a}_2.jpg") for p in tmp_path.iterdir())

    await cli.compare(pool, a, b)
    out = capsys.readouterr().out
    assert "a photo candidate" in out
    assert "Matching pairs (at most 8 bits apart): 2; 2 of 2 photos match (100%) on the smaller side" in out
    assert "would store a MATCH" in out and "1 white canvas" in out
    assert f"for the other photos of {b}:\n    3.jpg " in out

    await cli.match(pool, [a, b], False)
    out = capsys.readouterr().out
    assert f"{a} ~ {b}: 2 of 2 photos match (100%) -> MATCH" in out
    assert "Photo matches: 1 MATCH, 0 POSSIBLE, 0 POSSIBLE by tier 2 (at 0.85 or more, for review). Dry run" in out
    near = next(line for line in out.splitlines() if "same address or ~35 m" in line)
    assert near.split()[-5:] == ["1", "1", "1", "0", "0"]
    assert await MatchRepository(pool).get(a, b) is None
    await cli.match(pool, [a, b], True)
    assert "stored, house" in capsys.readouterr().out
    assert await _dwelling(pool, a) == await _dwelling(pool, b)

    await cli.report(pool)
    out = capsys.readouterr().out
    assert "MATCH by PHOTO_HASH" in out


# ---------------------------------------------------------------------------
# A low share goes to review (FR-7.6, AC-44)
# ---------------------------------------------------------------------------

AERIAL_1, AERIAL_2 = 0x0F0F_3C3C_5A5A_6969, 0x3333_5555_0F0F_7777


def _gallery(seed, count):
    """Photos of a house: hashes far from any other house's."""
    rng = random.Random(seed)
    return [rng.getrandbits(62) for _ in range(count)]


async def _neighbours(pool):
    """Two terraced houses 8 m apart whose adverts share two identical
    aerial shots and nothing else: 2 of 19 photos (11%)."""
    a, b = IDS[0], IDS[1]
    await _scraped(pool, a, "ITEST-P-ROMANS")
    await _scraped(pool, b, "ITEST-P-DAVIS", metres_north=8)
    await _rows(pool, a, [(h, 0.1) for h in _gallery(1, 34) + [AERIAL_1, AERIAL_2]])
    rooms = _gallery(2, 17)
    await _rows(pool, b, [(h, 0.1) for h in [rooms[0], AERIAL_1, *rooms[1:], AERIAL_2]])
    return a, b


async def test_ac44_neighbours_sharing_two_aerial_shots_go_to_review(pool):
    a, b = await _neighbours(pool)
    [found] = await match_photos(pool, b)
    assert (found.other_listing_id, len(found.pairs), found.compared) == (a, 2, 19)
    assert (found.confidence, found.reason, found.dwelling_id) == ("POSSIBLE", LOW_SHARE, None)
    assert await _dwelling(pool, a) != await _dwelling(pool, b)
    stored = await MatchRepository(pool).get(a, b)
    assert (stored["confidence"], stored["match_basis"], stored["photo_matches"], stored["photos_compared"]) == (
        "POSSIBLE", PHOTO_HASH, 2, 19)

    compared = await compare_listings(pool, a, b)
    assert (compared.would_store, compared.reason, compared.blocked) == ("POSSIBLE", LOW_SHARE, None)


async def test_the_share_is_a_setting(pool):
    a, b = await _neighbours(pool)
    await AppSettingsRepository(pool).set("photo.merge_min_share", 0.1)
    try:
        [found] = await match_photos(pool, b)
    finally:
        await AppSettingsRepository(pool).reset("photo.merge_min_share")
    assert (found.confidence, found.reason) == ("MATCH", None)
    assert await _dwelling(pool, a) == await _dwelling(pool, b)


async def test_a_relist_that_reuses_its_gallery_still_merges(pool):
    a, b = IDS[0], IDS[1]
    await _scraped(pool, a, "ITEST-P-ROMANS")
    await _scraped(pool, b, "ITEST-P-DAVIS", metres_north=8)
    photos = _gallery(4, 12)
    await _rows(pool, a, [(h, 0.1) for h in photos])
    await _rows(pool, b, [(h, 0.1) for h in photos[:10] + _gallery(5, 2)])
    [found] = await match_photos(pool, b)
    assert (len(found.pairs), found.compared, found.confidence) == (10, 12, "MATCH")
    assert await _dwelling(pool, a) == await _dwelling(pool, b)


async def test_merges_below_the_share_are_listed_until_confirmed(pool, capsys):
    import manage_photos as cli
    a, b = await _neighbours(pool)
    c = IDS[2]
    await _scraped(pool, c, "ITEST-P-ROMANS", building="Itest Other Road")
    matches = MatchRepository(pool)
    # Merged before the share held such matches back.
    await matches.record(a, b, "MATCH", PHOTO_HASH, 2, 19)
    await DwellingRepository(pool).merge_listings(a, b)
    await matches.record(a, c, "MATCH", PHOTO_HASH, 10, 12)

    assert [(r["listing_id_a"], r["listing_id_b"]) for r in await matches.low_share_merges(0.5)] == [(a, b)]
    await cli.low_share(pool)
    out = capsys.readouterr().out
    assert f"{a} ~ {b}   2 of 19 photos match (11%)" in out and "Total: 1." in out

    await DwellingRepository(pool).confirm(a, b)
    assert (await matches.get(a, b))["match_basis"] == "MANUAL"
    assert await matches.low_share_merges(0.5) == []
    await cli.low_share(pool)
    assert "No photo merge below 50%" in capsys.readouterr().out
