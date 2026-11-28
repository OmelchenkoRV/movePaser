"""
Tier 2 matches stored for review against the test database (FR-7.10,
FR-7.11): a candidate within the location rule's reach that tier 1 does
not match is stored as POSSIBLE by PHOTO_EMBEDDING when the photos tier 1
did not pair reach embedding.min_similarity. It merges nothing on its own.

Photos are synthetic and hashed for real; their tier 2 vectors are set by
hand, as in test_embedding_matching.py: mix(i, j, c) lies at c to unit(i).
"""
import pytest

import manage_photos as cli
from db.floorplan_matching import FLOORPLAN, match_floorplans
from db.photo_matching import PHOTO_EMBEDDING, match_photos
from db.repositories.app_settings import AppSettingsRepository
from db.repositories.matches import MatchRepository, evidence_text
from tests.fixtures.rooms import HOUSE, redrawn
from tests.integration.test_embedding_matching import mix, unit
from tests.integration.test_final_check import FIRST, OTHER, _house, db  # noqa: F401  (db is a fixture)
from tests.integration.test_photo_matching import IDS, _dwelling, pool  # noqa: F401  (pool is a fixture)

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.asyncio]

MINE = [unit(0), unit(1), unit(2)]
# One photo comes back as it was; two were taken again, at 0.93 and 0.90.
TAKEN_AGAIN = [unit(0), mix(1, 101, 0.93), mix(2, 102, 0.90)]


async def _relisted(conn_pool, metres_north=8, vectors=TAKEN_AGAIN, first_building="Itest Heron Way",
                    again_building="Itest Heron Way", again_branch="ITEST-P-DAVIS"):
    """One house relisted by another agent: tier 1 pairs one photo, short of
    the two it matches on."""
    first, again = IDS[0], IDS[1]
    await _house(conn_pool, first, "ITEST-P-ROMANS", (1, 2, 3), MINE, building=first_building)
    await _house(conn_pool, again, again_branch, (1, 12, 13), vectors, metres_north=metres_north,
                 building=again_building)
    return first, again


async def test_fr711_a_relisted_house_is_stored_for_review_and_not_merged(db):  # noqa: F811
    first, again = await _relisted(db)

    [dry] = await match_photos(db, again, apply=False)
    assert (dry.confidence, dry.basis, len(dry.pairs), dry.stored) == ("POSSIBLE", PHOTO_EMBEDDING, 1, False)
    assert dry.room_photos == pytest.approx(0.90, abs=1e-4)
    assert await MatchRepository(db).get(first, again) is None

    [m] = await match_photos(db, again)
    assert m.stored
    row = await MatchRepository(db).get(first, again)
    assert (row["confidence"], row["match_basis"], row["photos_compared"]) == ("POSSIBLE", PHOTO_EMBEDDING, 3)
    assert row["embedding_score"] == pytest.approx(0.90, abs=1e-4)
    assert row["photo_matches"] is None
    assert evidence_text(row) == "other photos alike at 0.90 by tier 2"
    assert await _dwelling(db, first) != await _dwelling(db, again)


async def test_fr711_under_the_setting_nothing_is_stored(db):  # noqa: F811
    first, again = await _relisted(db)
    await AppSettingsRepository(db).set("embedding.min_similarity", 0.91)
    assert await match_photos(db, again) == []
    assert await MatchRepository(db).get(first, again) is None


@pytest.mark.parametrize("where", [
    dict(metres_north=40),                                                      # the wide band
    dict(first_building="14 Itest Tyle Road", again_building="16 Itest Tyle Road"),  # the house numbers differ
    dict(again_branch="ITEST-P-ROMANS"),                                        # one agent has both live
])
async def test_fr711_outside_the_location_rules_reach_nothing_is_stored(db, where):  # noqa: F811
    first, again = await _relisted(db, **where)
    assert await match_photos(db, again) == []
    assert await MatchRepository(db).get(first, again) is None


async def test_without_vectors_tier_2_stores_nothing_yet(db):  # noqa: F811
    first, again = await _relisted(db, vectors=None)
    assert await match_photos(db, again) == []


async def test_a_location_match_becomes_one_by_tier_2_and_stays_one(db):  # noqa: F811
    first, again = await _relisted(db)
    matches = MatchRepository(db)
    await matches.record(first, again, "POSSIBLE", "LOCATION")
    before = await matches.get(first, again)

    [m] = await match_photos(db, again)
    assert m.stored
    after = await matches.get(first, again)
    assert (after["confidence"], after["match_basis"]) == ("POSSIBLE", PHOTO_EMBEDDING)
    assert after["updated_at"] == before["updated_at"]          # one event per pair and confidence: no push again

    await matches.record(first, again, "POSSIBLE", "LOCATION")  # the location rule finds the pair again
    assert (await matches.get(first, again))["match_basis"] == PHOTO_EMBEDDING


async def test_a_pair_rejected_by_hand_is_left_alone(db):  # noqa: F811
    first, again = await _relisted(db)
    matches = MatchRepository(db)
    await matches.record(first, again, "POSSIBLE", "LOCATION")
    await db.execute("UPDATE listing_matches SET status = 'rejected' WHERE listing_id_a = $1 AND listing_id_b = $2",
                     first, again)
    [m] = await match_photos(db, again)
    assert not m.stored
    row = await matches.get(first, again)
    assert (row["match_basis"], row["embedding_score"]) == ("LOCATION", None)


async def test_tier_1_finds_the_photos_later_and_takes_the_pair_over(db):  # noqa: F811
    """The gallery grows: tier 1 now pairs half the photos and merges."""
    first, again = await _relisted(db)
    await match_photos(db, again)
    from tests.fixtures.photos import jpeg
    from tests.integration.test_embedding_matching import photos
    from tests.integration.test_photo_matching import _photos
    await _photos(db, again, [jpeg(image) for image in photos(1, 2, 13)])
    [m] = await match_photos(db, again)
    assert (m.confidence, m.basis) == ("MATCH", "PHOTO_HASH")
    row = await MatchRepository(db).get(first, again)
    assert (row["confidence"], row["match_basis"], row["photo_matches"]) == ("MATCH", "PHOTO_HASH", 2)
    assert await _dwelling(db, first) == await _dwelling(db, again)


async def test_with_plans_whose_rooms_agree_the_final_check_merges_it(db):  # noqa: F811
    """FR-7.20: tier 2 stores the pair for review; the plans' rooms then
    agree, so floorplan matching merges it as a MATCH by FLOORPLAN."""
    first, again = IDS[0], IDS[1]
    await _house(db, first, "ITEST-P-ROMANS", (1, 2, 3), MINE, FIRST, HOUSE)
    await _house(db, again, "ITEST-P-DAVIS", (1, 12, 13), TAKEN_AGAIN, OTHER, redrawn(HOUSE, drop=("Bathroom",)),
                 metres_north=8)
    [p] = await match_photos(db, again)
    assert (p.confidence, p.basis) == ("POSSIBLE", PHOTO_EMBEDDING)

    [f] = await match_floorplans(db, again)
    assert f.merge
    row = await MatchRepository(db).get(first, again)
    assert (row["confidence"], row["match_basis"]) == ("MATCH", FLOORPLAN)
    assert row["embedding_score"] == pytest.approx(0.90, abs=1e-4)
    assert await _dwelling(db, first) == await _dwelling(db, again)


async def test_the_cli_names_tier_2_matches(db, capsys):  # noqa: F811
    first, again = await _relisted(db)
    assert await cli.match(db, [again], apply=False) == 0
    out = capsys.readouterr().out
    assert (f"{first} ~ {again}: 1 of 3 photos match (33%) by tier 1; tier 2 0.90 on the photos tier 1 did not "
            "pair -> POSSIBLE by PHOTO_EMBEDDING") in out
    assert "Photo matches: 0 MATCH, 0 POSSIBLE, 1 POSSIBLE by tier 2 (at 0.85 or more, for review)." in out

    assert await cli.compare(db, first, again) == 0
    out = capsys.readouterr().out
    assert ("Second pair: 0.93 of all photos, 0.90 of the photos tier 1 did not pair. It reaches "
            "embedding.min_similarity (0.85): tier 2 would store a POSSIBLE by PHOTO_EMBEDDING for review.") in out


async def test_the_cli_says_why_tier_2_stores_nothing(db, capsys):  # noqa: F811
    first, again = await _relisted(db, metres_north=40)
    assert await cli.compare(db, first, again) == 0
    assert "Tier 2 stores nothing: the location rule does not propose this pair (FR-7.11)." in capsys.readouterr().out
