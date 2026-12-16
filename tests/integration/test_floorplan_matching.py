"""
Floorplan matching against the test database (FR-7.17, FR-7.18, FR-7.22):
AC-41 to AC-43, AC-48 and AC-49, how a floorplan match updates a pair
stored before, the threshold setting, the push, the floorplan task's hook,
and manage_photos.py floorplan-match, floorplan-report and compare.

The plans are synthetic (tests/fixtures/floorplans.py) and mapped with the
real wall map: one plan exported again overlays its first export at about
0.99, the other house's layout at about 0.42.
"""
from unittest.mock import AsyncMock

import pytest

import manage_dwellings
import manage_photos as cli
from db.floorplan_matching import FLOORPLAN, MIRRORED_PLANS, match_floorplans
from db.repositories.app_settings import AppSettingsRepository
from db.repositories.dwellings import DwellingRepository
from db.repositories.floorplans import record
from db.repositories.matches import MatchRepository
from tests.fixtures.floorplans import HOUSE_B, encoded, plan
from tests.fixtures.photos import jpeg, photo
from tests.fixtures.rooms import HOUSE, another_house, mirrored, redrawn
from tests.integration.test_photo_matching import (  # noqa: F401  (pool is a fixture)
    IDS, _dwelling, _Ntfy, _photos, _scraped, pool,
)
from utils.floorplan_walls import wall_map
from utils.floorplans import StoredPlan
from workers.push.step import PushSettings, run_push_step

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.asyncio]

FIRST = encoded(plan())                                                     # the agent's coloured plan
AGAIN = encoded(plan(scale=0.7, logo=True, margin=40), "JPEG", 60)          # exported again, AC-41
BLACK_AND_WHITE = encoded(plan(colour=False), "JPEG")                       # AC-42
OTHER = encoded(plan(HOUSE_B))                                              # another layout
OBJECTS = {}                                                                # MinIO, for the report


@pytest.fixture
async def db(pool):  # noqa: F811
    yield pool
    await pool.execute("DELETE FROM listing_floorplans WHERE listing_id = ANY($1::text[])", IDS)
    await pool.execute("DELETE FROM app_settings WHERE key = 'floorplan.min_overlay'")
    OBJECTS.clear()


async def _plans(pool, listing_id, *images):
    """Store plans as the floorplan task does, each with its wall map."""
    rows = []
    for index, data in enumerate(images):
        key = f"floorplans/{listing_id}/{index}.png"
        OBJECTS[key] = data
        rows.append((key, f"https://media.rightmove.co.uk/floorplan/{listing_id}/{index}.png", wall_map(data)))
    async with pool.acquire() as conn:
        await record(conn, listing_id, rows)


async def _relisted(pool, *, photos_shared=0):
    """AC-41: one house, relisted 40 m up the street by another agent with
    its photos taken again and its plan exported again. photos_shared of
    the first listing's photos come back, at another size."""
    first, again = IDS[0], IDS[1]
    await _scraped(pool, first, "ITEST-P-ROMANS")
    await _scraped(pool, again, "ITEST-P-DAVIS", metres_north=40)
    await _photos(pool, first, [jpeg(photo(s)) for s in (1, 2, 3)])
    await _photos(pool, again, [jpeg(photo(s, (480, 360))) for s in (1, 2, 3)[:photos_shared]]
                  + [jpeg(photo(s)) for s in (11, 12, 13)[photos_shared:]])
    await _plans(pool, first, FIRST)
    await _plans(pool, again, AGAIN)
    return first, again


# ---------------------------------------------------------------------------
# AC-41 to AC-43
# ---------------------------------------------------------------------------


async def test_ac41_the_plan_alone_stores_a_possible_with_its_score(db, capsys):
    first, again = await _relisted(db)
    [found] = await match_floorplans(db, again)

    assert (found.other_listing_id, found.photo_matches, found.photos_compared, found.reason) == (first, 0, 3, None)
    assert found.score > 0.95 and found.plans == (f"floorplans/{again}/0.png", f"floorplans/{first}/0.png")
    assert (found.stored, found.confidence, found.basis) == (True, "POSSIBLE", FLOORPLAN)
    row = await MatchRepository(db).get(first, again)
    assert (row["confidence"], row["match_basis"], row["status"], row["photo_matches"]) == (
        "POSSIBLE", FLOORPLAN, "active", None)
    assert row["floorplan_score"] == pytest.approx(found.score, abs=1e-4)
    assert await _dwelling(db, first) != await _dwelling(db, again)            # nothing merges

    await manage_dwellings.possible(db)
    await manage_dwellings.show(db, first)
    out = capsys.readouterr().out
    score = f"{found.score:.2f}"
    assert f"{first} ~ {again}   by floorplan: floorplans overlay at {score} of 1.00, found" in out
    assert f"{first} ~ {again}   POSSIBLE by FLOORPLAN (floorplans overlay at {score} of 1.00), active" in out


async def test_ac41_with_a_matching_photo_pair_it_stays_possible_until_tier_2_checks_the_rooms(db):
    first, again = await _relisted(db, photos_shared=1)
    [found] = await match_floorplans(db, again)

    assert (found.photo_matches, found.photos_compared, found.confidence) == (1, 3, "POSSIBLE")
    row = await MatchRepository(db).get(first, again)
    assert (row["confidence"], row["match_basis"], row["photo_matches"], row["photos_compared"]) == (
        "POSSIBLE", FLOORPLAN, 1, 3)
    assert await _dwelling(db, first) != await _dwelling(db, again)            # FR-7.18, FR-7.20


async def test_ac42_coloured_and_black_and_white_plans_of_one_house_match(db):
    a, b = IDS[0], IDS[1]
    await _scraped(db, a, "ITEST-P-ROMANS")
    await _scraped(db, b, "ITEST-P-DAVIS", metres_north=10)
    await _plans(db, a, FIRST)
    await _plans(db, b, BLACK_AND_WHITE)
    [found] = await match_floorplans(db, a)
    assert found.other_listing_id == b and found.score > 0.95 and found.stored


async def test_ac43_identical_neighbours_are_at_most_possible_and_stay_apart(db):
    a, b = IDS[0], IDS[1]
    await _scraped(db, a, "ITEST-P-ROMANS", building="12 Itest Heron Way")
    await _scraped(db, b, "ITEST-P-DAVIS", building="14 Itest Heron Way", metres_north=6)
    await _plans(db, a, FIRST)
    await _plans(db, b, encoded(plan(), "JPEG"))                                 # one firm drew both alike
    [found] = await match_floorplans(db, b)
    assert (found.confidence, found.reason) == ("POSSIBLE", "different_house_numbers")
    assert await _dwelling(db, a) != await _dwelling(db, b)

    await DwellingRepository(db).mark_neighbours(a, b)
    [again] = await match_floorplans(db, b)
    assert not again.stored                                                     # left as marked by hand
    row = await MatchRepository(db).get(a, b)
    assert (row["status"], row["match_basis"]) == ("neighbour", FLOORPLAN)


# ---------------------------------------------------------------------------
# Candidates and the threshold (FR-7.17)
# ---------------------------------------------------------------------------


async def test_fr717_only_candidates_with_plans_on_both_sides_are_compared(db):
    target, other_layout, bigger, far, no_plan = IDS[:5]
    await _scraped(db, target, "ITEST-P-ROMANS")
    await _scraped(db, other_layout, "ITEST-P-DAVIS", metres_north=20)
    await _scraped(db, bigger, "ITEST-P-DAVIS", metres_north=20, bedrooms="5")   # two bedrooms more
    await _scraped(db, far, "ITEST-P-DAVIS", metres_north=400)
    await _scraped(db, no_plan, "ITEST-P-DAVIS", metres_north=20)
    await _plans(db, target, FIRST)
    await _plans(db, other_layout, OTHER)
    await _plans(db, bigger, FIRST)
    await _plans(db, far, FIRST)

    stats = {}
    assert await match_floorplans(db, target, stats=stats) == []
    assert list(stats["scores"]) == [tuple(sorted((target, other_layout)))]    # the only candidate with a plan
    assert 0.3 < stats["scores"][tuple(sorted((target, other_layout)))].score < 0.5
    assert await MatchRepository(db).for_listings([target]) == []


async def test_fr717_a_bedroom_count_one_apart_is_compared_and_held_for_review(db):
    """Agents disagree about a box room: a relisting may call the fourth
    bedroom an office. Its plan matches, but a pair whose counts differ
    never merges."""
    a, b = IDS[0], IDS[1]
    await _scraped(db, a, "ITEST-P-ROMANS")
    await _scraped(db, b, "ITEST-P-DAVIS", metres_north=20, bedrooms="4")
    await _plans(db, a, FIRST)
    await _plans(db, b, FIRST)
    [found] = await match_floorplans(db, a)
    assert (found.other_listing_id, found.confidence, found.reason, found.merge) == \
        (b, "POSSIBLE", "bedrooms_differ", False)


async def test_fr717_the_threshold_is_a_setting(db):
    a, b = IDS[0], IDS[1]
    await _scraped(db, a, "ITEST-P-ROMANS")
    await _scraped(db, b, "ITEST-P-DAVIS", metres_north=20)
    await _plans(db, a, FIRST)
    await _plans(db, b, OTHER)
    assert await match_floorplans(db, a) == []
    await AppSettingsRepository(db).set("floorplan.min_overlay", 0.3)
    [found] = await match_floorplans(db, a)
    assert found.other_listing_id == b and found.stored


async def test_a_dry_run_stores_nothing(db):
    first, again = await _relisted(db)
    [found] = await match_floorplans(db, again, apply=False)
    assert found.score > 0.95 and not found.stored
    assert await MatchRepository(db).get(first, again) is None


# ---------------------------------------------------------------------------
# A pair stored before (FR-7.18, db/repositories/matches.py)
# ---------------------------------------------------------------------------


async def test_a_location_possible_becomes_a_floorplan_possible_and_keeps_its_time(db):
    first, again = await _relisted(db)
    matches = MatchRepository(db)
    await matches.record(first, again, "POSSIBLE", "LOCATION")
    week_ago = await db.fetchval(
        """UPDATE listing_matches SET updated_at = now() - interval '7 days'
           WHERE listing_id_a = $1 AND listing_id_b = $2 RETURNING updated_at""", *sorted((first, again)))

    [found] = await match_floorplans(db, again)
    row = await matches.get(first, again)
    assert (found.basis, row["match_basis"], row["updated_at"]) == (FLOORPLAN, FLOORPLAN, week_ago)
    assert row["floorplan_score"] > 0.95

    await matches.record(first, again, "POSSIBLE", "LOCATION")                    # found again by location
    assert (await matches.get(first, again))["match_basis"] == FLOORPLAN
    await matches.record(first, again, "POSSIBLE", "PHOTO_HASH", 2, 19)          # photos, held back
    row = await matches.get(first, again)
    assert (row["match_basis"], row["photo_matches"]) == ("PHOTO_HASH", 2) and row["floorplan_score"] > 0.95


async def test_a_match_keeps_its_confidence_and_basis_and_gains_the_score(db):
    matches = MatchRepository(db)
    await matches.record(IDS[0], IDS[1], "MATCH", "ADDRESS")
    stored = await matches.record_floorplan(IDS[0], IDS[1], 0.97)
    assert (stored["confidence"], stored["match_basis"], stored["floorplan_score"]) == (
        "MATCH", "ADDRESS", pytest.approx(0.97))


# ---------------------------------------------------------------------------
# The push (FR-5.8) and the floorplan task (workers/task_handlers.py)
# ---------------------------------------------------------------------------


async def test_a_floorplan_match_with_a_watched_house_is_pushed_with_its_score(db):
    first, again = IDS[0], IDS[1]
    await _scraped(db, first, "ITEST-P-ROMANS")
    house = await _dwelling(db, first)
    await db.execute("INSERT INTO watchlist (dwelling_id, added_via_listing_id, reason) VALUES ($1, $2, 'Auction')",
                     house, first)
    await _scraped(db, again, "ITEST-P-DAVIS", metres_north=40)
    await _plans(db, first, FIRST)
    await _plans(db, again, AGAIN)
    [found] = await match_floorplans(db, again)

    ntfy = _Ntfy()
    await run_push_step(PushSettings(url="http://ntfy", topic="itest", token="tk"), ntfy)
    [push] = ntfy.calls
    assert "possible second listing (Davis Tate, Reading" in push["title"]
    assert push["message"].startswith(f"Possible match: floorplans overlay at {found.score:.2f} of 1.00\n")


async def test_the_floorplan_task_matches_the_plans_it_stored(db, monkeypatch):
    monkeypatch.setenv("MINIO_ACCESS_KEY", "test")
    monkeypatch.setenv("MINIO_SECRET_KEY", "test")
    from workers import floorplan_tasks, task_handlers
    first, again = IDS[0], IDS[1]
    await _scraped(db, first, "ITEST-P-ROMANS")
    await _scraped(db, again, "ITEST-P-DAVIS", metres_north=40)
    await _plans(db, first, FIRST)
    url = f"https://media.rightmove.co.uk/floorplan/{again}/new.png"
    monkeypatch.setattr(floorplan_tasks, "download_floorplans",
                        lambda listing_id, urls: ([(f"floorplans/{again}/new.png", url, wall_map(AGAIN))], 0))
    push = AsyncMock(return_value={"sent": 0})
    monkeypatch.setattr(task_handlers, "_push_after_scrape", push)

    result = await task_handlers.floorplans_handler({"listing_id": again, "floorplan_urls": [url]})
    assert result["matching"] == {"floorplan_matches": 1, "merged": 0, "push": {"sent": 0}}
    assert (await MatchRepository(db).get(first, again))["match_basis"] == FLOORPLAN

    result = await task_handlers.floorplans_handler({"listing_id": again, "floorplan_urls": [url]})
    assert result["matching"] == {"skipped": "no_new_wall_map"}                 # nothing new to compare


# ---------------------------------------------------------------------------
# manage_photos.py
# ---------------------------------------------------------------------------


async def test_floorplan_match_is_a_dry_run_unless_applied(db, capsys):
    first, again = await _relisted(db)
    await cli.floorplan_match(db, [first, again], apply=False)
    out = capsys.readouterr().out
    assert out.count(f"{first} ~ {again}: floorplans overlay at") == 1             # each pair once
    assert "no matching photo -> POSSIBLE\n" in out and "Dry run: nothing stored" in out
    assert await MatchRepository(db).get(first, again) is None

    await cli.floorplan_match(db, [first], apply=True)
    assert "-> POSSIBLE, stored: POSSIBLE by FLOORPLAN" in capsys.readouterr().out
    assert (await MatchRepository(db).get(first, again))["match_basis"] == FLOORPLAN


async def test_compare_says_what_floorplan_matching_would_store(db, capsys):
    first, again = await _relisted(db)
    await cli.compare(db, first, again)
    assert ("Floorplan matching would store a POSSIBLE by FLOORPLAN for review. A floorplan merges only with rooms "
            "that agree and photos of the rooms that agree." in capsys.readouterr().out)


async def test_compare_says_when_the_two_are_already_one_house(db, capsys):
    first, again = await _relisted(db, photos_shared=2)
    await DwellingRepository(db).merge_listings(first, again)
    await cli.compare(db, first, again)
    out = capsys.readouterr().out
    assert "already one house, so matching compares them no more" in out
    assert "Photo matching would store nothing: they are already one house." in out
    assert "Floorplan matching would not compare them: they are already one house." in out


async def test_floorplan_report_counts_the_labelled_pairs(db, capsys, monkeypatch):
    monkeypatch.setattr(cli, "_minio", lambda: (None, "bucket"))
    monkeypatch.setattr(cli, "_read_object", lambda client, bucket, key: OBJECTS[key])
    one, same_house, relisted, number_12, number_14 = IDS[:5]
    await _scraped(db, one, "ITEST-P-ROMANS")
    await _scraped(db, same_house, "ITEST-P-DAVIS", metres_north=5)
    await _scraped(db, relisted, "ITEST-P-DAVIS", metres_north=40)
    await _scraped(db, number_12, "ITEST-P-ROMANS", building="12 Itest Heron Way", metres_north=300)
    await _scraped(db, number_14, "ITEST-P-DAVIS", building="14 Itest Heron Way", metres_north=306)
    await DwellingRepository(db).merge_listings(one, same_house)
    await _plans(db, one, FIRST)
    await _plans(db, same_house, BLACK_AND_WHITE)
    await _plans(db, relisted, AGAIN)
    await _plans(db, number_12, OTHER)
    await _plans(db, number_14, encoded(plan(HOUSE_B), "JPEG"))

    await cli.floorplan_report(db, top=5, colours_wanted=True)
    out = capsys.readouterr().out
    rows = {line[:28].strip(): line[28:].split() for line in out.splitlines() if line.startswith(("One", "Set", "Cand"))}
    assert rows["One house (one dwelling)"][:1] == ["1"]
    assert rows["Set apart by hand"][:1] == ["0"]
    assert rows["Candidates, numbers differ"][:1] == ["1"]
    assert rows["Candidates, not labelled"][:1] == ["2"]          # the relisting, with each listing of the house
    assert "One house, in colour and in black and white (AC-42): 1 pair(s)" in out
    assert f"{one} ~ {same_house}: 0.99  (0.png ~ 0.png)  colour ~ black and white" in out
    assert "One house, overlaying under 0.50, which floorplan matching would miss: 0" in out
    assert f"{number_12} ~ {number_14}: " in out and "numbers differ; Romans, Reading / Davis Tate, Reading" in out
    assert "Candidates not labelled, at 0.50 or more, which floorplan-match would store: 2" in out
    assert await MatchRepository(db).for_listings(IDS[:5]) == []                # the report stores nothing


async def test_an_old_candidate_is_not_compared(db):
    """FR-4.2: a listing off the market for more than 90 days, of a house
    not watched, is no longer a candidate."""
    first, again = IDS[0], IDS[1]
    await _scraped(db, first, "ITEST-P-ROMANS", status="OFF THE MARKET", days_ago=120)
    await _scraped(db, again, "ITEST-P-DAVIS", metres_north=40)
    await _plans(db, first, FIRST)
    await _plans(db, again, AGAIN)
    assert await match_floorplans(db, again) == []


# ---------------------------------------------------------------------------
# Plans compared by their rooms (FR-7.22): AC-48, AC-49
# ---------------------------------------------------------------------------


async def _plan_with_rooms(pool, listing_id, data, rooms):
    """A plan stored with its wall map and the rooms read from it."""
    key = f"floorplans/{listing_id}/0.png"
    OBJECTS[key] = data
    async with pool.acquire() as conn:
        await record(conn, listing_id, [StoredPlan(key, f"https://media.rightmove.co.uk/floorplan/{listing_id}/0.png",
                                                   wall_map(data), None, None, rooms)])


async def test_ac49_a_plan_drawn_again_matches_by_its_rooms(db, capsys):
    """One house relisted with its plan drawn again: the lines overlay
    under the threshold, but the rooms agree, laid out the same way."""
    first, again = IDS[0], IDS[1]
    await _scraped(db, first, "ITEST-P-ROMANS")
    await _scraped(db, again, "ITEST-P-DAVIS", metres_north=40)
    await _plan_with_rooms(db, first, FIRST, HOUSE)
    await _plan_with_rooms(db, again, OTHER, redrawn(HOUSE, drop=("Bathroom",)))

    [found] = await match_floorplans(db, again)
    assert found.score < 0.5 and (found.rooms.verdict, found.rooms.rooms, found.reason) == ("same", 6, None)
    row = await MatchRepository(db).get(first, again)
    assert (row["confidence"], row["match_basis"], row["floorplan_rooms"], row["floorplan_rooms_verdict"]) == (
        "POSSIBLE", FLOORPLAN, 6, "same")
    assert await _dwelling(db, first) != await _dwelling(db, again)      # no photo has a tier 2 vector yet

    await manage_dwellings.possible(db)
    assert "6 rooms agree" in capsys.readouterr().out
    await cli.compare(db, first, again)
    out = capsys.readouterr().out
    assert "Rooms that agree (kind, floor, dimensions): 6 (" in out and "By rooms: the same plan." in out
    assert ("Floorplan matching would store a POSSIBLE by FLOORPLAN for review: the rooms agree, but tier 2 must "
            "reach 0.85 on the photos of the rooms; their photos have no tier 2 score yet.") in out


async def test_ac48_mirror_image_neighbours_are_held_as_likely_neighbours(db, capsys):
    """A pair of semi-detached houses with no house number known: the same
    rooms, laid out as a mirror image."""
    left, right = IDS[0], IDS[1]
    await _scraped(db, left, "ITEST-P-ROMANS")
    await _scraped(db, right, "ITEST-P-DAVIS", metres_north=8)
    await _plan_with_rooms(db, left, FIRST, HOUSE)
    await _plan_with_rooms(db, right, OTHER, mirrored(HOUSE))

    [found] = await match_floorplans(db, right)
    assert (found.rooms.verdict, found.reason, found.confidence) == ("mirrored", MIRRORED_PLANS, "POSSIBLE")
    row = await MatchRepository(db).get(left, right)
    assert (row["floorplan_rooms"], row["floorplan_rooms_verdict"]) == (7, "mirrored")
    assert await _dwelling(db, left) != await _dwelling(db, right)

    await manage_dwellings.possible(db)
    assert "plans are mirror images, 7 rooms agree: likely neighbours" in capsys.readouterr().out
    await cli.compare(db, left, right)
    out = capsys.readouterr().out
    assert "By rooms: mirror images of one plan: likely neighbours." in out
    assert "for review: the plans are mirror images, likely neighbours." in out


async def test_plans_whose_rooms_differ_and_whose_lines_do_not_overlay_store_nothing(db):
    a, b = IDS[0], IDS[1]
    await _scraped(db, a, "ITEST-P-ROMANS")
    await _scraped(db, b, "ITEST-P-DAVIS", metres_north=20)
    await _plan_with_rooms(db, a, FIRST, HOUSE)
    await _plan_with_rooms(db, b, OTHER, another_house(HOUSE))
    stats = {}
    assert await match_floorplans(db, b, stats=stats) == []
    [scored] = stats["scores"].values()
    assert scored.rooms.verdict == "different"


async def test_floorplan_report_counts_the_labelled_pairs_by_their_rooms(db, capsys, monkeypatch):
    monkeypatch.setattr(cli, "_minio", lambda: (None, "bucket"))
    monkeypatch.setattr(cli, "_read_object", lambda client, bucket, key: OBJECTS[key])
    one, same_house, number_12, number_14 = IDS[:4]
    await _scraped(db, one, "ITEST-P-ROMANS")
    await _scraped(db, same_house, "ITEST-P-DAVIS", metres_north=5)
    await _scraped(db, number_12, "ITEST-P-ROMANS", building="12 Itest Heron Way", metres_north=300)
    await _scraped(db, number_14, "ITEST-P-DAVIS", building="14 Itest Heron Way", metres_north=306)
    await DwellingRepository(db).merge_listings(one, same_house)
    await _plan_with_rooms(db, one, FIRST, HOUSE)
    await _plan_with_rooms(db, same_house, OTHER, redrawn(HOUSE))
    await _plan_with_rooms(db, number_12, FIRST, HOUSE)
    await _plan_with_rooms(db, number_14, encoded(plan(HOUSE_B), "JPEG"), mirrored(HOUSE))

    await cli.floorplan_report(db, top=5, colours_wanted=False)
    out = capsys.readouterr().out.split("The same pairs by their plans' rooms")[1]
    rows = {line[:28].strip(): line[28:].split() for line in out.splitlines() if line.startswith(("One", "Set", "Cand"))}
    #                                        count same mirrored different unknown rooms
    assert rows["One house (one dwelling)"] == ["1", "1", "0", "0", "0", "7"]
    assert rows["Candidates, numbers differ"] == ["1", "0", "1", "0", "0", "-"]
    assert "Different houses, their plans' rooms the same or mirrored (AC-43, AC-48): 1" in out
    assert f"  {number_12} ~ {number_14}: " in out and "likely neighbours, 0 clash; numbers differ" in out
