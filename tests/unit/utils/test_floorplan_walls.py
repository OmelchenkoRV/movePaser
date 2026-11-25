"""
Unit tests for utils/floorplan_walls.py (FR-7.16, AC-42): one plan gives
the same wall map whatever its colours, size, format, margin or logo, and
plans of different houses overlay far less. The plans are synthetic
(tests/fixtures/floorplans.py).
"""
import pytest

from tests.fixtures.floorplans import HOUSE_B, encoded, plan
from utils.floorplan_walls import MAP_BYTES, overlay, plan_colours, wall_map, wall_share

pytestmark = pytest.mark.unit

ORIGINAL = wall_map(encoded(plan()))


@pytest.mark.parametrize("name, data", [
    ("AC-42: the same plan in black and white", encoded(plan(colour=False))),
    ("exported again at 60% as JPEG", encoded(plan(scale=0.6), "JPEG")),
    ("black and white at 140% as JPEG", encoded(plan(colour=False, scale=1.4), "JPEG")),
    ("a wider, transparent margin", encoded(plan(margin=80, transparent=True))),
    ("an agent's logo in a corner", encoded(plan(logo=True))),
    ("logo, black and white, 60% JPEG", encoded(plan(logo=True, colour=False, scale=0.6), "JPEG")),
])
def test_one_plan_overlays_with_itself(name, data):
    assert overlay(ORIGINAL, wall_map(data)) >= 0.95, name


@pytest.mark.parametrize("data", [
    encoded(plan(HOUSE_B)),
    encoded(plan(HOUSE_B, colour=False, logo=True)),
])
def test_another_house_overlays_far_less(data):
    # These two share their outer walls and size, which real neighbours
    # seldom do; real different houses overlaid at 0.38 at most.
    assert overlay(ORIGINAL, wall_map(data)) < 0.5


def test_the_map_is_packed_bits_of_the_walls():
    assert len(ORIGINAL) == MAP_BYTES == 2048
    assert 0.05 < wall_share(ORIGINAL) < 0.15
    assert overlay(ORIGINAL, ORIGINAL) == 1.0


def test_walls_lighter_than_the_line_give_an_empty_map_that_matches_nothing():
    grey = wall_map(encoded(plan(wall=(128, 128, 128))))
    assert wall_share(grey) == 0.0
    assert overlay(ORIGINAL, grey) == 0.0 == overlay(grey, grey)


def test_a_blank_image_has_no_walls():
    assert wall_share(wall_map(encoded(plan(rooms=())))) == 0.0


def test_not_an_image_raises():
    with pytest.raises(Exception):
        wall_map(b"not an image")


@pytest.mark.parametrize("bad", [b"", b"\x00" * 10, "text"])
def test_only_maps_of_the_right_size_compare(bad):
    with pytest.raises(ValueError):
        overlay(ORIGINAL, bad)


# ---------------------------------------------------------------------------
# Colour or black and white (floorplan-report, AC-42)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("image, expected", [
    (plan(), "colour"),
    (plan(colour=False), "black and white"),
    (plan(colour=False, logo=True), "black and white"),     # a logo alone is not colour
    (plan(transparent=True, colour=False), "black and white"),
])
def test_tells_a_coloured_plan_from_a_black_and_white_one(image, expected):
    assert plan_colours(encoded(image, "JPEG")) == expected
