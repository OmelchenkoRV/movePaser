"""
The final check before a merge (FR-7.20), without a database: the rules
of db/merge_check.py in their order, AC-44 and AC-49 among them.
"""
import pytest

from db.merge_check import LOW_SHARE, MIRRORED_PLANS, ROOMS_DIFFER, Decision, final_check, needs_room_photos
from db.photo_matching import PhotoSettings
from utils.room_comparison import DIFFERENT, MIRRORED, SAME, UNKNOWN, RoomComparison

pytestmark = pytest.mark.unit

SETTINGS = PhotoSettings()          # 2 photo pairs, half the photos, tier 2 at 0.85


def rooms(verdict):
    return RoomComparison(verdict=verdict)


@pytest.mark.parametrize("case, blocked, pairs, compared, verdict, tier2, expected", [
    ("one agent's two live listings", "same_agent", 19, 19, SAME, 0.95, Decision(False, "same_agent", 0.95)),
    ("plans that differ hold back even every photo matching", None, 28, 28, DIFFERENT, None,
     Decision(False, ROOMS_DIFFER)),
    ("half the photos merge, plans or not", None, 10, 19, None, None, Decision(True)),
    ("half the photos merge though the plan is drawn mirrored", None, 10, 19, MIRRORED, None, Decision(True)),
    ("mirrored plans hold back fewer photos", None, 2, 19, MIRRORED, 0.95, Decision(False, MIRRORED_PLANS, 0.95)),
    ("AC-49: the same rooms and the photos of the rooms agree", None, 0, 16, SAME, 0.90, Decision(True, None, 0.90)),
    ("the same rooms, few photos by tier 1, the rooms' photos by tier 2", None, 2, 19, SAME, 0.87,
     Decision(True, None, 0.87)),
    ("AC-44: shared aerial shots and rooms built alike", None, 2, 19, SAME, 0.72, Decision(False, LOW_SHARE, 0.72)),
    ("the same rooms but no tier 2 yet", None, 0, 16, SAME, None, Decision(False, None)),
    ("tier 2 alone, the rooms not compared (FR-7.11)", None, 2, 19, UNKNOWN, 0.95, Decision(False, LOW_SHARE, 0.95)),
    ("no plans: FR-7.6 as before", None, 2, 19, None, 0.95, Decision(False, LOW_SHARE, 0.95)),
])
def test_fr720_the_final_check(case, blocked, pairs, compared, verdict, tier2, expected):
    found = final_check(blocked, pairs, compared, rooms(verdict) if verdict else None, tier2, SETTINGS)
    assert found == expected, case


def test_tier_2_is_asked_only_when_the_rooms_agree_and_tier_1_cannot_merge():
    assert needs_room_photos(None, 2, 19, rooms(SAME), SETTINGS)
    assert not needs_room_photos(None, 10, 19, rooms(SAME), SETTINGS)          # tier 1 merges anyway
    assert not needs_room_photos(None, 2, 19, rooms(MIRRORED), SETTINGS)
    assert not needs_room_photos(None, 2, 19, None, SETTINGS)
    assert not needs_room_photos("different_house_numbers", 2, 19, rooms(SAME), SETTINGS)


def test_the_tier_2_threshold_is_a_setting():
    stricter = PhotoSettings(min_similarity=0.95)
    assert final_check(None, 0, 16, rooms(SAME), 0.90, stricter) == Decision(False, None, 0.90)
