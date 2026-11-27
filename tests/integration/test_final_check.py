"""
The final check before a merge against the test database (FR-7.20,
db/merge_check.py): photo matching and floorplan matching ask the plans'
rooms and tier 2 before they merge. AC-44, AC-48 and AC-49 end to end.

Photos are synthetic and hashed for real; their tier 2 vectors are set by
hand, as in test_embedding_matching.py; plans carry the rooms the room
reader stores (tests/fixtures/rooms.py).
"""
import pytest

from db.floorplan_matching import FLOORPLAN, match_floorplans
from db.merge_check import LOW_SHARE, MIRRORED_PLANS, ROOMS_DIFFER
from db.photo_matching import PHOTO_HASH, match_photos
from db.repositories.app_settings import AppSettingsRepository
from db.repositories.floorplans import record as record_plans
from db.repositories.matches import MatchRepository
from tests.fixtures.floorplans import HOUSE_B, encoded, plan
from tests.fixtures.rooms import HOUSE, mirrored, redrawn
from tests.integration.test_embedding_matching import _vectors, mix, photos, unit
from tests.integration.test_photo_matching import (  # noqa: F401  (pool is a fixture)
    IDS, _dwelling, _photos, _scraped, pool,
)
from tests.fixtures.photos import jpeg
from utils.floorplan_walls import wall_map
from utils.floorplans import StoredPlan

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.asyncio]

FIRST = encoded(plan())
OTHER = encoded(plan(HOUSE_B))          # lines that do not overlay: a plan drawn again


@pytest.fixture
async def db(pool):  # noqa: F811
    yield pool
    await pool.execute("DELETE FROM listing_floorplans WHERE listing_id = ANY($1::text[])", IDS)
    await pool.execute("DELETE FROM listing_image_embeddings WHERE listing_id = ANY($1::text[])", IDS)
    await pool.execute("DELETE FROM app_settings WHERE key = 'embedding.min_similarity'")


async def _house(pool, listing_id, branch, seeds, vectors=None, plan_image=None, rooms=None, **where):
    """A listing scraped live, its photos hashed, embedded when vectors are
    given, and its plan stored with its rooms."""
    await _scraped(pool, listing_id, branch, **where)
    await _photos(pool, listing_id, [jpeg(image) for image in photos(*seeds)])
    if vectors:
        await _vectors(pool, listing_id, vectors)
    if plan_image is not None:
        async with pool.acquire() as conn:
            await record_plans(conn, listing_id, [StoredPlan(
                f"floorplans/{listing_id}/0.png", f"https://media.rightmove.co.uk/floorplan/{listing_id}/0.png",
                wall_map(plan_image), None, None, rooms)])


OTHER_HOUSE = [{**r, "size_m": [round(r["size_m"][0] + 0.7, 2), r["size_m"][1]] if r["size_m"] else None}
               for r in HOUSE]


async def test_ac49_the_same_rooms_and_the_photos_of_the_rooms_merge(db):
    """One house relisted by another agent: no photo within 8 bits, its
    plan drawn again, the rooms the same, the rooms' photos taken again."""
    first, again = IDS[0], IDS[1]
    await _house(db, first, "ITEST-P-ROMANS", (1, 2, 3), [unit(0), unit(1), unit(2)], FIRST, HOUSE)
    await _house(db, again, "ITEST-P-DAVIS", (11, 12, 13), [mix(0, 100, 0.93), mix(1, 101, 0.90), unit(60)],
                 OTHER, redrawn(HOUSE, drop=("Bathroom",)), metres_north=40)

    [m] = await match_floorplans(db, again)
    assert (m.merge, m.reason, m.photo_matches) == (True, None, 0)
    assert m.room_photos == pytest.approx(0.90, abs=1e-4)
    row = await MatchRepository(db).get(first, again)
    assert (row["confidence"], row["match_basis"], row["floorplan_rooms_verdict"]) == ("MATCH", FLOORPLAN, "same")
    assert await _dwelling(db, first) == await _dwelling(db, again) == m.dwelling_id


async def test_the_tier_2_setting_holds_a_pair_back(db):
    first, again = IDS[0], IDS[1]
    await _house(db, first, "ITEST-P-ROMANS", (1, 2, 3), [unit(0), unit(1), unit(2)], FIRST, HOUSE)
    await _house(db, again, "ITEST-P-DAVIS", (11, 12, 13), [mix(0, 100, 0.93), mix(1, 101, 0.90), unit(60)],
                 OTHER, HOUSE, metres_north=40)
    await AppSettingsRepository(db).set("embedding.min_similarity", 0.95)
    [m] = await match_floorplans(db, again)
    assert (m.merge, m.confidence) == (False, "POSSIBLE")
    assert await _dwelling(db, first) != await _dwelling(db, again)


async def test_ac44_shared_aerial_shots_and_rooms_built_alike_never_merge(db):
    """Two terraced neighbours: two identical aerial shots, plans with the
    same rooms, and photos of rooms that only look alike."""
    left, right = IDS[0], IDS[1]
    aerial = [(1, (480, 360)), (2, (480, 360))]
    await _house(db, left, "ITEST-P-ROMANS", (1, 2, 21, 22, 23, 24, 25),
                 [unit(0), unit(1), unit(10), unit(11), unit(12), unit(13), unit(14)], FIRST, HOUSE)
    await _house(db, right, "ITEST-P-DAVIS", (*aerial, 31, 32, 33, 34, 35),
                 [unit(0), unit(1), mix(10, 110, 0.72), mix(11, 111, 0.70), unit(70), unit(71), unit(72)],
                 FIRST, HOUSE, metres_north=8)

    [p] = await match_photos(db, right)
    assert (p.confidence, p.reason, len(p.pairs)) == ("POSSIBLE", LOW_SHARE, 2)
    assert p.room_photos == pytest.approx(0.70, abs=1e-4)
    [f] = await match_floorplans(db, right)
    assert (f.merge, f.reason) == (False, LOW_SHARE)
    assert await _dwelling(db, left) != await _dwelling(db, right)


async def test_plans_whose_rooms_differ_hold_back_every_photo_matching(db):
    """Two plots of one development: the developer's marketing photos on
    both, but plans of different houses."""
    plot_a, plot_b = IDS[0], IDS[1]
    await _house(db, plot_a, "ITEST-P-ROMANS", (1, 2, 3, 4), plan_image=FIRST, rooms=HOUSE)
    await _house(db, plot_b, "ITEST-P-DAVIS", (1, 2, 3, 4), plan_image=OTHER, rooms=OTHER_HOUSE, metres_north=20)

    [p] = await match_photos(db, plot_b)
    assert (p.confidence, p.reason, len(p.pairs)) == ("POSSIBLE", ROOMS_DIFFER, 4)
    row = await MatchRepository(db).get(plot_a, plot_b)
    assert (row["confidence"], row["match_basis"]) == ("POSSIBLE", PHOTO_HASH)
    assert await _dwelling(db, plot_a) != await _dwelling(db, plot_b)


async def test_a_plan_drawn_mirrored_does_not_hold_back_half_the_photos(db):
    """One house whose plan one firm drew as a mirror image: the photos are
    the same, so it merges."""
    first, again = IDS[0], IDS[1]
    await _house(db, first, "ITEST-P-ROMANS", (1, 2, 3, 4), plan_image=FIRST, rooms=HOUSE)
    await _house(db, again, "ITEST-P-DAVIS", (1, 2, 3, 4), plan_image=OTHER, rooms=mirrored(HOUSE), metres_north=5)

    [p] = await match_photos(db, again)
    assert (p.confidence, p.reason, p.rooms.verdict) == ("MATCH", None, "mirrored")
    assert await _dwelling(db, first) == await _dwelling(db, again)


async def test_ac48_mirror_image_neighbours_whose_rooms_look_alike_stay_apart(db):
    left, right = IDS[0], IDS[1]
    await _house(db, left, "ITEST-P-ROMANS", (1, 2, 3), [unit(0), unit(1), unit(2)], FIRST, HOUSE)
    await _house(db, right, "ITEST-P-DAVIS", (11, 12, 13), [mix(0, 100, 0.94), mix(1, 101, 0.90), unit(60)],
                 OTHER, mirrored(HOUSE), metres_north=8)
    [m] = await match_floorplans(db, right)
    assert (m.merge, m.reason) == (False, MIRRORED_PLANS)
    assert (await MatchRepository(db).get(left, right))["confidence"] == "POSSIBLE"
    assert await _dwelling(db, left) != await _dwelling(db, right)


async def test_a_floorplan_possible_becomes_a_match_and_is_pushed_again(db):
    """Stored for review before tier 2 had the photos; once they have their
    vectors, the final check merges it, and updated_at moves so the merge
    is pushed."""
    first, again = IDS[0], IDS[1]
    await _house(db, first, "ITEST-P-ROMANS", (1, 2, 3), [unit(0), unit(1), unit(2)], FIRST, HOUSE)
    await _house(db, again, "ITEST-P-DAVIS", (11, 12, 13), None, OTHER, HOUSE, metres_north=40)
    [m] = await match_floorplans(db, again)
    assert not m.merge
    before = await MatchRepository(db).get(first, again)
    assert before["confidence"] == "POSSIBLE"

    await _vectors(db, again, [mix(0, 100, 0.93), mix(1, 101, 0.90), unit(60)])
    [m] = await match_floorplans(db, again)
    after = await MatchRepository(db).get(first, again)
    assert m.merge and (after["confidence"], after["match_basis"]) == ("MATCH", FLOORPLAN)
    assert after["updated_at"] > before["updated_at"]
