"""
Unit tests for the checks of db/repositories/viewings.py (FR-11.2,
FR-11.3): pure functions, no database.
"""
import pytest

from db.repositories.viewings import CATEGORIES, OUTSIDE, PLACES, _check_finding, _costs, photo_key
from utils.floorplan_rooms import KINDS as ROOM_KINDS

pytestmark = pytest.mark.unit


def test_a_viewing_photo_s_key():
    assert photo_key(3030, 7, "IMG_0001.jpg") == "viewings/3030/7/IMG_0001.jpg"


@pytest.mark.parametrize("low, high, expected", [
    (300, 800, (300, 800)),
    (None, 5000, (5000, 5000)),
    (2000, None, (2000, 2000)),
    (None, None, (None, None)),
])
def test_one_cost_figure_stands_for_both_ends(low, high, expected):
    assert _costs(low, high) == expected


def test_fr113_categories():
    assert CATEGORIES == ("damp", "cracks", "roof", "heating", "electrics", "plumbing", "windows", "asbestos",
                          "garden_fences", "trees", "layout", "other")


@pytest.mark.parametrize("values", [
    {"category": "damp", "severity": "deal_breaker", "status": "confirmed", "room_kind": "bathroom"},
    {"category": "other", "severity": "cosmetic", "cost_low": 0, "cost_high": 0},
    {"category": "garden_fences", "severity": "moderate", "room_kind": "garden"},
    {"category": "roof", "severity": "moderate", "room_kind": "rear"},
    {},
])
def test_a_finding_s_allowed_values_pass(values):
    _check_finding(values)


def test_a_photo_or_finding_is_in_a_room_or_a_place_outside():
    # The floorplan reader's kinds stay rooms: a plan shows no garden.
    assert PLACES == ROOM_KINDS + OUTSIDE
    assert OUTSIDE == ("front", "rear", "side", "garden", "roof")
    assert not set(OUTSIDE) & set(ROOM_KINDS)


@pytest.mark.parametrize("values, message", [
    ({"category": "Damp"}, "Unknown category 'Damp': one of damp, cracks"),
    ({"severity": "minor"}, "Unknown severity 'minor': one of cosmetic, moderate, serious, deal_breaker"),
    ({"room_kind": "lounge"}, "Unknown room kind 'lounge'"),
    ({"cost_low": -1}, "its low figure first"),
    ({"cost_low": 500, "cost_high": 100}, "its low figure first"),
])
def test_a_finding_s_values_are_refused_with_the_allowed_ones_named(values, message):
    with pytest.raises(ValueError, match=message):
        _check_finding(values)
