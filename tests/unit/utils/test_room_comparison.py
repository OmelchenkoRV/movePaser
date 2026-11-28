"""
Unit tests for utils/room_comparison.py (FR-7.22, AC-48): rooms pair by
kind, floor and dimensions; rooms that cannot pair clash; the layout of
the paired rooms tells one plan from its mirror image.
"""
import pytest

from tests.fixtures.rooms import HOUSE, NEXT_DOOR, TOWNHOUSE, mirrored, redrawn, room
from utils.room_comparison import (
    DIFFERENT, MIRRORED, SAME, UNKNOWN, compare_rooms, count_clashes, layout_of, measured_again, pair_rooms,
    place_rooms, sides_agree,
)

pytestmark = pytest.mark.unit


def test_sides_agree_either_way_round_within_the_tolerance():
    assert sides_agree([3.35, 3.24], [3.24, 3.35])
    assert sides_agree([3.35, 3.24], [3.40, 3.20])                 # 5 and 4 cm
    assert not sides_agree([3.35, 3.24], [3.55, 3.24])             # 20 cm
    assert sides_agree([7.49, 5.73], [7.30, 5.73])                 # 19 cm of 7.49 m: under 3%
    assert not sides_agree([3.90, 3.33], [4.40, 3.10])


def test_ac49_a_plan_drawn_again_is_the_same_house():
    found = compare_rooms([HOUSE], [redrawn(HOUSE, drop=("Bathroom", "Kitchen"))])
    assert found.verdict == SAME and found.layout == SAME
    assert sorted(a["name"] for a, _ in found.pairs) == ["Bedroom 1", "Bedroom 2", "Bedroom 3", "Dining Room", "Lounge"]
    assert found.clashes == 0


def test_ac48_the_mirror_image_next_door_is_mirrored():
    found = compare_rooms([HOUSE], [mirrored(HOUSE)])
    assert found.rooms == 7 and found.layout == MIRRORED and found.verdict == MIRRORED
    assert found.across[0] == 0 and found.down[0] == found.down[1]   # every order across reversed, down kept


def test_a_plan_turned_round_is_the_same():
    turned = [{**r, "x": round(1 - r["x"], 3), "y": round(1 - r["y"], 3)} for r in HOUSE]
    assert compare_rooms([HOUSE], [turned]).verdict == SAME


def test_rooms_of_another_size_in_the_same_places_clash_but_may_be_one_house_measured_again():
    other = [{**r, "size_m": [round(r["size_m"][0] + 0.6, 2), r["size_m"][1]] if r["size_m"] else None} for r in HOUSE]
    found = compare_rooms([HOUSE], [other])
    assert (found.rooms, found.clashes, found.measured_again, found.verdict) == (0, 7, 7, UNKNOWN)


def test_too_few_rooms_read_cannot_tell():
    found = compare_rooms([HOUSE], [redrawn(HOUSE)[:2]])
    assert (found.rooms, found.verdict) == (2, UNKNOWN)
    assert compare_rooms([HOUSE], [None]).verdict == UNKNOWN          # a plan not read yet
    assert compare_rooms([[r for r in HOUSE if not r["size_m"]]], [HOUSE]).verdict == UNKNOWN


def test_rooms_pair_only_with_their_own_kind_and_floor():
    bedroom = room("Bedroom", "bedroom", (3.0, 3.0), 0.5, 0.5, "first")
    assert pair_rooms([bedroom], [{**bedroom, "kind": "study"}]) == []
    assert pair_rooms([bedroom], [{**bedroom, "floor": "ground", "size_m": [3.04, 3.0]}]) == []
    assert len(pair_rooms([bedroom], [{**bedroom, "floor": None}])) == 1     # a plan naming no floor


def test_each_room_pairs_once_closest_first():
    a = [room("Bedroom 2", "bedroom", (3.00, 2.90), 0.2, 0.2), room("Bedroom 3", "bedroom", (3.02, 2.92), 0.8, 0.2)]
    b = [room("Bedroom", "bedroom", (3.02, 2.92), 0.5, 0.5)]
    [(paired, _)] = pair_rooms(a, b)
    assert paired["name"] == "Bedroom 3"


def test_clashes_count_rooms_of_one_kind_and_floor_left_on_both_sides():
    a = [room("Bedroom 1", "bedroom", (3.9, 3.3), 0, 0, "first"), room("Kitchen", "kitchen", (4, 3), 0, 0)]
    b = [room("Bedroom", "bedroom", (4.4, 3.1), 0, 0, "ground"), room("Kitchen", "kitchen", (4, 3), 0, 0)]
    assert count_clashes(a, b, pair_rooms(a, b)) == 0               # the bedrooms are on different floors
    b[0]["floor"] = None                                             # a plan without floors: kinds only
    assert count_clashes(a, b, pair_rooms(a, b)) == 1
    b[0]["floor"] = "first"
    assert count_clashes(a, b, pair_rooms(a, b)) == 1


def test_the_layout_counts_orders_within_one_plan_and_floor_only():
    a = [{**r, "_plan": 0} for r in HOUSE if r["size_m"]]
    b = [{**r, "_plan": i % 2} for i, r in enumerate(a)]             # the other listing drew a plan per floor
    layout, across, down = layout_of(list(zip(a, b)))
    assert across[1] + down[1] < 2 * 21                              # pairs across its two plans give no order
    assert layout in (SAME, None)


def test_rooms_equal_to_the_centimetre_pair_across_a_misread_floor():
    kitchen = room("Kitchen", "kitchen", (4.13, 2.42), 0.2, 0.3, "ground")
    assert len(pair_rooms([kitchen], [{**kitchen, "size_m": [4.12, 2.41], "floor": "first"}])) == 1
    assert pair_rooms([kitchen], [{**kitchen, "size_m": [4.09, 2.42], "floor": "first"}]) == []


def test_one_order_reversed_is_no_mirror_image():
    a = [{**r, "_plan": 0} for r in (room("Kitchen", "kitchen", (4, 3), 0.2, 0.2), room("Lounge", "living", (5, 4), 0.6, 0.25),
                                    room("Dining", "dining", (3, 3), 0.25, 0.7))]
    b = [{**a[0], "x": 0.6}, {**a[1], "x": 0.2}, {**a[2], "x": 0.22}]   # one order across reversed, the others too close
    layout, across, down = layout_of(list(zip(a, b)))
    assert across == (0, 1) and layout is None


def test_the_stores_show_the_townhouse_next_door_is_its_mirror_image():
    """170147915 and 173702435: every room that prints its dimensions spans
    the house, so their names lie alike; the stores, placed by their order
    down the page, lie the other way round."""
    found = compare_rooms([TOWNHOUSE], [NEXT_DOOR])
    assert (found.rooms, found.clashes, len(found.placed)) == (6, 0, 2)
    assert (found.layout, found.verdict) == (MIRRORED, MIRRORED)
    assert found.across[0] == 0 and found.across[1] >= 2 and found.down[0] == found.down[1]
    without_stores = compare_rooms([[r for r in TOWNHOUSE if r["size_m"]]], [[r for r in NEXT_DOOR if r["size_m"]]])
    assert without_stores.verdict == SAME                       # what the rooms with dimensions alone say
    assert compare_rooms([TOWNHOUSE], [redrawn(TOWNHOUSE)]).verdict == SAME


def test_rooms_without_dimensions_are_placed_only_when_their_order_is_clear():
    def store(x, y, floor="ground"):
        return room("St", "store", None, x, y, floor)
    mine, theirs = [store(0.1, 0.4), store(0.2, 0.7)], [store(0.3, 0.42), store(0.1, 0.69)]
    assert [(a["y"], b["y"]) for a, b in place_rooms(mine, theirs, [])] == [(0.4, 0.42), (0.7, 0.69)]
    assert place_rooms(mine, theirs[:1], []) == []                                  # as many on each side
    assert place_rooms(mine, [store(0.3, 0.42), store(0.1, 0.45)], []) == []        # side by side: no order
    assert place_rooms(mine, [store(0.3, 0.42, "first"), store(0.1, 0.7)], []) == []
    assert place_rooms([store(0.1, 0.4, None)], [store(0.3, 0.42, None)], []) == []  # floors unknown


def test_placed_rooms_vote_on_the_layout_but_never_count_as_agreeing():
    found = compare_rooms([TOWNHOUSE[:3]], [NEXT_DOOR[:3]])
    assert (found.rooms, found.verdict) == (1, UNKNOWN)


def test_one_house_measured_again_is_not_different():
    """172169789 and 90902055, one house: each room where it was, but
    measured 5 to 50 cm apart by another firm."""
    first = [room("Kitchen", "kitchen", (5.00, 3.11), 0.22, 0.19), room("Lounge", "living", (4.00, 3.15), 0.16, 0.70),
             room("Bathroom", "bathroom", (2.29, 1.95), 0.91, 0.14, "first"),
             room("Bedroom 1", "bedroom", (3.97, 2.70), 0.67, 0.26, "first"),
             room("Bedroom 2", "bedroom", (3.59, 2.56), 0.67, 0.75, "first"),
             room("Bedroom 3", "bedroom", (2.71, 2.36), 0.88, 0.83, "first")]
    again = [room("Kitchen", "kitchen", (5.14, 3.26), 0.23, 0.26), room("Lounge", "living", (3.96, 3.19), 0.15, 0.73),
             room("Bathroom", "bathroom", (2.34, 2.19), 0.89, 0.16, "first"),
             room("Bedroom 1", "bedroom", (3.96, 3.21), 0.65, 0.28, "first"),
             room("Bedroom 2", "bedroom", (3.68, 2.50), 0.66, 0.75, "first"),
             room("Bedroom 3", "bedroom", (2.80, 2.60), 0.88, 0.80, "first")]
    found = compare_rooms([first], [again])
    assert (found.rooms, found.clashes, found.measured_again, found.verdict) == (2, 4, 4, UNKNOWN)
    assert len(measured_again(first, again, [])) == 6           # every room where it was


def test_rooms_measured_again_still_keep_two_plans_from_the_same():
    """A neighbour of one type whose two rooms are another size where the
    other house has its own: not DIFFERENT, nor the SAME house."""
    other = [{**r, "size_m": [round(r["size_m"][0] + 0.4, 2), r["size_m"][1]]}
             if r["name"] in ("Bedroom 2", "Bedroom 3") else r for r in HOUSE]
    found = compare_rooms([HOUSE], [other])
    assert (found.rooms, found.clashes, found.measured_again, found.verdict) == (5, 2, 2, SAME)
    shorter = [r for r in HOUSE if r["name"] not in ("Kitchen", "Dining Room", "Lounge")]
    shorter_other = [r for r in other if r["name"] not in ("Kitchen", "Dining Room", "Lounge")]
    found = compare_rooms([shorter], [shorter_other])
    assert (found.rooms, found.clashes, found.verdict) == (2, 2, UNKNOWN)


def test_rooms_of_another_size_elsewhere_still_clash():
    moved = [{**r, "size_m": [round(r["size_m"][0] + 0.6, 2), r["size_m"][1]], "x": round(1 - r["x"], 3)}
             if r["size_m"] else r for r in HOUSE]
    found = compare_rooms([HOUSE], [moved])
    assert (found.measured_again, found.verdict) == (0, DIFFERENT)
