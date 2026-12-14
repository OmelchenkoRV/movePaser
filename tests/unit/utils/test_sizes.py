"""
Unit tests for utils/sizes.py (FR-4.14, AC-46): sizes read with their
unit, stored in square feet and checked against the bedrooms.
"""
import pytest

from utils.sizes import (
    bedroom_count, is_plausible, parse_size, plausible_range, size_from_sizings, to_square_feet,
    listing_sizes,
    preferred_size,
    sizes_agree,
    trusted_size,
)

pytestmark = pytest.mark.unit


class TestParseSize:
    @pytest.mark.parametrize("text, expected", [
        ("928 sq ft", 928),
        ("1,101 sq ft", 1101),
        ("928 sq ft\n86 sq m", 928),               # the info reel: square feet first
        ("85 sq m", 915),                          # AC-46
        ("86 sq m\n928 sq ft", 926),               # the first size with a unit wins
        ("1101sqft", 1101),
        ("874 sq.ft. (81.2 sq.m.) approx.", 874),
        ("81.2 sq.m.", 874),
        ("approx. 1,200 square feet", 1200),
        ("100 square metres", 1076),
        ("50 m²", 538),
        ("81 sq ft", 81),                          # read as given; the bedrooms judge it
    ])
    def test_number_left_of_the_unit(self, text, expected):
        assert parse_size(text) == expected

    @pytest.mark.parametrize("text", [
        "Ask agent", "", None, 1200, "3 bedrooms", "12' x 10' (3.66m x 3.05m)", "0 sq ft",
        "850 - 1,100 sq ft", "850 to 1,100 sq ft", "2 sq miles",
    ])
    def test_no_size(self, text):
        assert parse_size(text) is None

    def test_a_range_of_one_figure_is_that_figure(self):
        assert parse_size("928 - 928 sq ft") == 928


class TestSizings:
    """The page model's list, as the saved pages give it."""

    AVAILABLE = [
        {"unit": "sqm", "displayUnit": "sq. m.", "minimumSize": 86, "maximumSize": 86},
        {"unit": "ha", "displayUnit": "ha.", "minimumSize": 0.01, "maximumSize": 0.01},
        {"unit": "sqft", "displayUnit": "sq. ft.", "minimumSize": 928, "maximumSize": 928},
        {"unit": "ac", "displayUnit": "ac.", "minimumSize": 0.02, "maximumSize": 0.02},
    ]

    def test_square_feet_entry_first(self):
        assert size_from_sizings(self.AVAILABLE) == 928

    def test_square_metres_when_there_are_no_square_feet(self):
        assert size_from_sizings([{"unit": "sqm", "minimumSize": 85, "maximumSize": 85}]) == 915

    def test_ask_agent_gives_an_empty_list(self):
        assert size_from_sizings([]) is None

    @pytest.mark.parametrize("entry, expected", [
        ({"unit": "sqft", "minimumSize": 928}, 928),
        ({"unit": "sqft", "minimumSize": 928, "maximumSize": 0}, 928),
        ({"unit": "sqft", "minimumSize": 0, "maximumSize": 928}, 928),
        ({"unit": "sqft", "minimumSize": 850, "maximumSize": 1100}, None),
        ({"unit": "sqft", "minimumSize": 0, "maximumSize": 0}, None),
        ({"unit": "sqft", "minimumSize": "1,101", "maximumSize": "1,101"}, 1101),
        ({"unit": "ac", "minimumSize": 0.25, "maximumSize": 0.25}, None),
    ])
    def test_single_figures_only(self, entry, expected):
        assert size_from_sizings([entry]) == expected

    def test_junk_entries_are_skipped(self):
        assert size_from_sizings([None, "sqft", {"unit": "sqft", "minimumSize": 700}]) == 700


class TestPlausible:
    @pytest.mark.parametrize("bedrooms, expected", [
        (3, 3), ("3", 3), (" 4 ", 4), ("Studio", 0), (0, 0), (None, None), ("", None),
        ("Ask agent", None), (True, None), (-1, None),
    ])
    def test_bedroom_count(self, bedrooms, expected):
        assert bedroom_count(bedrooms) == expected

    @pytest.mark.parametrize("bedrooms, expected", [
        ("0", (100, 1500)), ("1", (200, 3000)), ("3", (400, 6000)), ("5", (600, 9000)),
        (None, (100, 99_999)), ("80", (8100, 99_999)),
    ])
    def test_range_per_room(self, bedrooms, expected):
        assert plausible_range(bedrooms) == expected

    def test_ac46_square_metres_typed_into_the_square_feet_box(self):
        assert not is_plausible(81, "3")
        assert trusted_size(81, "3") is None

    def test_ac46_square_metres_read_with_their_unit(self):
        assert trusted_size(to_square_feet(85, "sqm"), "3") == 915

    @pytest.mark.parametrize("size, bedrooms, expected", [
        (400, "3", True), (399, "3", False), (6000, "3", True), (6001, "3", False),
        (9280, "3", False),                        # 928 with a digit too many
        (10890, "4", False),                       # a quarter of an acre
        (150, None, True), (99, None, False),
    ])
    def test_bounds(self, size, bedrooms, expected):
        assert is_plausible(size, bedrooms) is expected

    @pytest.mark.parametrize("size", [None, 0, True, "928", 928.0])
    def test_only_whole_numbers_are_trusted(self, size):
        assert trusted_size(size, "3") is None



class TestPreferredSize:
    """FR-4.14, FR-7.19: the plan's printed area before the agent's figure."""

    @pytest.mark.parametrize("measured, size, expected", [
        (874, 1020, 874),           # the agent counted the garage
        (None, 1020, 1020),         # no plan read
        (81, 1020, 1020),           # an implausible plan figure is not used
        (874, 81, 874),
        (None, 81, None),
    ])
    def test_the_plan_s_area_comes_first(self, measured, size, expected):
        assert preferred_size(measured, size, "3") == expected


class TestListingSizes:
    """FR-4.14, Alembic 043: a plan's total and living area, else the agent's size."""

    @pytest.mark.parametrize("measured, living, size, expected", [
        (1181, 912, 893, [912, 1181]),     # the plan's figures; the agent's is not used
        (874, 874, 1020, [874]),           # no garage or porch: one figure
        (874, None, 1020, [874]),          # rooms not read
        (None, None, 1020, [1020]),        # no plan read
        (81, None, 1020, [1020]),          # an implausible plan figure is not used
        (None, None, None, []),
    ])
    def test_the_plan_s_figures_come_first(self, measured, living, size, expected):
        assert listing_sizes(measured, living, size, "3") == expected

    def test_the_size_with_the_garage_when_the_plan_prints_it_apart(self):
        assert listing_sizes(935, 935, 1203, "3", gross=1203) == [935, 1203]

    @pytest.mark.parametrize("a, b, agree", [
        ([912, 1181], [893], True),        # by the living area
        ([1181], [893], False),
        ([1181], [1170, 900], True),
        ([], [893], True),                 # unknown: no constraint
    ])
    def test_any_figure_within_the_tolerance_agrees(self, a, b, agree):
        assert sizes_agree(a, b, 0.05) is agree
