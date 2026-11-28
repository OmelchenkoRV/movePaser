"""
Unit tests for utils/floorplan_rooms.py (FR-7.21): which lines name a
room and of what kind, its number, its dimensions in metres, the floor
headings and which floor each room is on, and, with Tesseract, the rooms
of a printed plan whatever its colours, size or orientation.
"""
import shutil

import pytest
from PIL import Image

from tests.fixtures.floorplans import encoded, printed_plan
from utils.floorplan_rooms import (
    Line, floor_headings, floor_name, floors_of, join_lines, name_kind, name_number, read_rooms, rooms_from_lines,
    size_in, tidy_name, word_kind, words_to_lines,
)

pytestmark = pytest.mark.unit
needs_tesseract = pytest.mark.skipif(shutil.which("tesseract") is None, reason="Tesseract is not installed")


# ---------------------------------------------------------------------------
# Names
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("word, kind", [
    ("bedroom", "bedroom"), ("bed", "bedroom"), ("lounge", "living"), ("diner", "dining"), ("wc", "wc"),
    ("ensuite", "ensuite"), ("cloakroom", "wc"),
    # OCR's misreadings of longer words
    ("edroom", "bedroom"), ("sonservatory", "conservatory"), ("bathroon", "bathroom"), ("hallwav", "hall"),
    # no room
    ("garden", None), ("room", None), ("approx", None), ("bel", None),
])
def test_a_word_names_a_kind_of_room(word, kind):
    assert word_kind(word) == kind


@pytest.mark.parametrize("text, kind", [
    ("KITCHEN/DINER", "kitchen"), ("Kitchen / Breakfast Room", "kitchen"), ("Dining Room", "dining"),
    ("Living Room", "living"), ("SITTING ROOM", "living"), ("Master Bedroom", "bedroom"),
    ("En-suite Shower Room", "ensuite"), ("En Suite", "ensuite"), ("Shower Room", "shower"),
    ("3EDROOM TWO", "bedroom"), ("Bedroom 1 3.81m x 3.00m", "bedroom"),
    ("GROUND FLOOR", None), ("Reduced headroom", None), ("675 sq.ft. (62.7 sq.m.) approx", None),
    ("Whilst every attempt has been made to ensure the accuracy of the floorplan", None),
    ("Approximate total area", None), ("Garden", None), ("UP", None),
    # a store too small for the word
    ("St", "store"), ("ST.", "store"), ("Cpd", "store"), ("St Albans", None), ("1st", None),
])
def test_a_line_names_a_room_or_not(text, kind):
    assert name_kind(text) == kind


@pytest.mark.parametrize("text, number", [
    ("Bedroom 2", 2), ("BED 3", 3), ("BEDROOM TWO", 2), ("Bedroom One", 1), ("Bedroom 1 3.81m x 3.00m", 1),
    ("Bedroom", None), ("Bedroom 12'6\" x 9'10\"", None), ("Kitchen 4.27m x 3.66m", None),
])
def test_a_room_s_number(text, number):
    assert name_number(text) == number


@pytest.mark.parametrize("text, name", [
    ("KITCHEN/DINER", "Kitchen/Diner"), ("wc", "WC"), ("Bedroom 1 3.81m x 3.00m", "Bedroom 1"),
    ("LIVING ROOM 17'0\" x 12'0\"", "Living Room"), ("  bedroom  two ", "Bedroom Two"),
])
def test_a_name_is_tidied(text, name):
    assert tidy_name(text) == name


# ---------------------------------------------------------------------------
# Dimensions
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("text, size", [
    ("3.81m x 3.00m", (3.81, 3.0)), ("3.81 x 3.00m", (3.81, 3.0)), ("4.98M X 3.24M", (4.98, 3.24)),
    ("3.81m (12'6\") x 3.00m", (3.81, 3.0)), ("3.60m max x 3.25m", (3.6, 3.25)), ("2,94 x 2,43 m", (2.94, 2.43)),
    ("381m x 300m", (3.81, 3.0)),                          # OCR dropped the decimal points
    ("12'6\" x 9'10\"", (3.81, 3.0)), ("14' x 12'", (4.27, 3.66)),
    ("31°10\" x 11'2\"", (9.7, 3.4)),                      # a foot mark read as a degree sign
    ("12'6\" x 9'10\" 3.80m x 3.01m", (3.8, 3.01)),       # the metres the plan prints count first
    ("45.00m x 3.00m", None), ("0.30m x 3.00m", None), ("12'14\" x 9'0\"", None), ("Bedroom", None),
])
def test_dimensions_in_metres(text, size):
    assert size_in(text) == size


# ---------------------------------------------------------------------------
# Floors
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("text, floor", [
    ("GROUND FLOOR", "ground"), ("1ST FLOOR", "first"), ("First Floor", "first"), ("SECOND FLOOR", "second"),
    ("Lower Ground Floor", "lower ground"), ("Floor 1", "first"), ("Floor 0", "ground"), ("Floor O", "ground"),
    ("GROUND FLOOR 675 sq.ft. (62.7 sq.m.) approx.", "ground"), ("Floorplan", None), ("Kitchen", None),
])
def test_a_floor_heading(text, floor):
    assert floor_name(text) == floor


def test_floors_side_by_side_take_the_heading_nearest_across():
    headings = [("ground", (0.2, 0.02)), ("first", (0.8, 0.02))]
    assert floors_of([(0.1, 0.5), (0.45, 0.9), (0.55, 0.3), (0.9, 0.7)], headings) == [
        "ground", "ground", "first", "first"]


def test_floors_one_above_another_with_their_headings_under_them():
    headings = [("first", (0.5, 0.48)), ("ground", (0.5, 0.98))]       # as the firm printed them
    assert floors_of([(0.1, 0.2), (0.8, 0.22), (0.1, 0.73), (0.8, 0.6)], headings) == [
        "first", "first", "ground", "ground"]


def test_floors_one_above_another_with_their_headings_over_them():
    headings = [("ground", (0.5, 0.02)), ("first", (0.5, 0.52))]
    assert floors_of([(0.1, 0.2), (0.8, 0.45), (0.1, 0.73), (0.8, 0.98)], headings) == [
        "ground", "ground", "first", "first"]


def test_a_block_summing_up_the_floors_areas_is_no_heading():
    """170147915: "Ground Floor Area 390 sq ft" and the next two lines over
    the drawing, the plain headings under each floor drawn side by side."""
    summary = [("ground", (0.5, -0.30), True), ("first", (0.5, -0.25), True), ("second", (0.5, -0.20), True)]
    plain = [("ground", (0.1, 1.05), False), ("first", (0.43, 1.05), False), ("second", (0.8, 1.05), False)]
    rooms = [(0.14, 0.23), (0.49, 0.24), (0.85, 0.76)]
    assert floor_headings(summary + plain, rooms) == [(n, p) for n, p, _ in plain]
    assert floor_headings(summary, rooms) == []                     # the summary alone places nothing
    assert floors_of(rooms, floor_headings(summary + plain, rooms)) == ["ground", "first", "second"]


def test_headings_that_give_each_floor_s_area_still_place_rooms():
    over_each = [("ground", (0.25, 0.02), True), ("first", (0.75, 0.02), True)]          # side by side
    assert floor_headings(over_each, [(0.2, 0.5), (0.8, 0.5)]) == [(n, p) for n, p, _ in over_each]
    stacked = [("ground", (0.5, 0.02), True), ("first", (0.5, 0.52), True)]            # one above another
    assert floor_headings(stacked, [(0.2, 0.3), (0.8, 0.8)]) == [(n, p) for n, p, _ in stacked]


def test_one_heading_is_every_room_s_floor_and_none_is_none():
    assert floors_of([(0.1, 0.2), (0.9, 0.9)], [("ground", (0.5, 0.0))]) == ["ground", "ground"]
    assert floors_of([(0.1, 0.2)], []) == [None]


# ---------------------------------------------------------------------------
# Lines to rooms
# ---------------------------------------------------------------------------


def test_words_close_together_on_one_level_join():
    lines = join_lines([Line("KITCHEN/BREAK", 100, 100, 230, 115), Line("FAST ROOM", 240, 101, 330, 116),
                        Line("LOUNGE", 600, 100, 680, 115)])
    assert [line.text for line in lines] == ["KITCHEN/BREAK FAST ROOM", "LOUNGE"]


def test_words_to_lines_from_tesseract_s_tsv():
    tsv = ("level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
           "5\t1\t1\t1\t1\t1\t200\t100\t80\t20\t95\tBEDROOM\n"
           "5\t1\t1\t1\t1\t2\t290\t100\t20\t20\t95\t2\n"
           "4\t1\t2\t1\t1\t0\t200\t130\t200\t20\t-1\t\n"
           "5\t1\t2\t1\t1\t1\t200\t130\t200\t20\t90\t3.81m x 3.00m\n")
    lines = words_to_lines(tsv, scale=2.0)
    assert [(line.text, line.left, line.top, line.right, line.bottom) for line in lines] == [
        ("BEDROOM 2", 100, 50, 155, 60), ("3.81m x 3.00m", 100, 65, 200, 75)]


def test_each_name_takes_the_dimensions_under_it_and_not_the_next_room_s():
    lines = [
        Line("GROUND FLOOR", 400, 10, 600, 30),
        Line("KITCHEN", 100, 100, 200, 115), Line("14'0\" x 12'0\"", 90, 118, 210, 133),
        Line("4.27m x 3.66m", 92, 136, 208, 151),
        Line("UTILITY", 100, 170, 190, 185),                           # prints no size
        Line("LOUNGE", 100, 200, 190, 215), Line("5.18m x 3.66m", 92, 218, 208, 233),
        Line("BEDROOM 2", 600, 100, 720, 115), Line("3.05m x 2.74m", 600, 118, 720, 133),
        Line("Whilst every attempt has been made to ensure the accuracy", 50, 300, 900, 315),
    ]
    found = rooms_from_lines(lines, box=(0, 0, 1000, 400))
    assert [(r.name, r.kind, r.number, r.size_m, r.floor) for r in found.rooms] == [
        ("Kitchen", "kitchen", None, (4.27, 3.66), "ground"),
        ("Bedroom 2", "bedroom", 2, (3.05, 2.74), "ground"),
        ("Utility", "utility", None, None, "ground"),
        ("Lounge", "living", None, (5.18, 3.66), "ground"),
    ]
    kitchen = found.rooms[0]
    assert (kitchen.x, kitchen.y) == (0.15, 0.269)              # the name's centre in the drawing's box
    assert found.floors == ["ground"] and found.sized == 3


def test_the_summary_of_areas_does_not_place_the_rooms():
    lines = [
        Line("Ground Floor Area 390 sq ft - 36 sqm", 400, 60, 800, 90),
        Line("First Floor Area 396 sq ft - 37 sqm", 400, 110, 800, 140),
        Line("Second Floor Area 336 sq ft - 31 sqm", 400, 160, 800, 190),
        Line("Kitchen", 80, 880, 180, 900), Line("2.94 x 2.73m", 70, 905, 200, 925),
        Line("St", 75, 590, 95, 610),
        Line("Bedroom 1", 470, 430, 590, 450), Line("4.08 x 3.66m", 460, 455, 600, 475),
        Line("Bedroom 3", 890, 490, 1010, 510), Line("4.04 x 2.63m", 880, 515, 1020, 535),
        Line("Ground Floor", 40, 1110, 200, 1130), Line("First Floor", 430, 1110, 580, 1130),
        Line("Second Floor", 870, 1110, 1040, 1130),
    ]
    found = rooms_from_lines(lines, box=(0, 250, 1190, 1060))
    assert [(r.name, r.kind, r.floor) for r in found.rooms] == [
        ("Bedroom 1", "bedroom", "first"), ("Bedroom 3", "bedroom", "second"), ("St", "store", "ground"),
        ("Kitchen", "kitchen", "ground")]
    assert found.floors == ["ground", "first", "second"]


def test_a_plan_without_room_names_says_so():
    found = rooms_from_lines([Line("TOTAL FLOOR AREA 874 sq.ft.", 0, 0, 300, 20)])
    assert (found.rooms, found.problem) == ([], "no room name read in 1 line(s) of text")
    assert rooms_from_lines([]).problem == "OCR read no text"


# ---------------------------------------------------------------------------
# A printed plan, read with Tesseract
# ---------------------------------------------------------------------------

PRINTED = [("Kitchen", "kitchen", None, (4.27, 3.66)), ("Living Room", "living", None, (5.18, 3.66)),
           ("Bedroom", "bedroom", None, (3.2, 2.9)), ("Bedroom 2", "bedroom", 2, (3.05, 2.74))]


def _read(image, fmt="PNG"):
    found = read_rooms(encoded(image, fmt))
    return sorted(found.rooms, key=lambda r: r.name), found


@needs_tesseract
@pytest.mark.parametrize("kwargs, fmt", [({}, "PNG"), ({"colour": False}, "JPEG"), ({"scale": 0.6}, "JPEG")])
def test_fr721_a_printed_plan_s_rooms_whatever_its_colours_or_size(kwargs, fmt):
    rooms, found = _read(printed_plan(**kwargs), fmt)
    assert [(r.name, r.kind, r.number, r.size_m) for r in rooms] == sorted(PRINTED)
    kitchen, living = rooms[2], rooms[3]
    assert kitchen.x == pytest.approx(0.25, abs=0.02) and kitchen.y == pytest.approx(0.22, abs=0.02)
    assert living.x == pytest.approx(0.75, abs=0.02)
    assert found.floors == [] and all(r.floor is None for r in rooms)


@needs_tesseract
def test_fr721_the_heading_gives_the_floor_and_a_mirrored_plan_its_rooms_mirrored():
    rooms, found = _read(printed_plan(heading="GROUND FLOOR"))
    assert found.floors == ["ground"] and {r.floor for r in rooms} == {"ground"}

    mirrored, _ = _read(printed_plan(mirrored=True))
    assert [(r.name, r.size_m) for r in mirrored] == [(r.name, r.size_m) for r in rooms]
    for room, other in zip(rooms, mirrored):                      # the same rooms, left for right
        assert other.x == pytest.approx(1 - room.x, abs=0.2) and other.y == pytest.approx(room.y, abs=0.02)
    assert mirrored[2].x == pytest.approx(0.75, abs=0.02)        # the kitchen, on the right


@needs_tesseract
def test_an_image_without_text_names_no_room():
    found = read_rooms(encoded(Image.new("RGB", (800, 600), "white")))
    assert (found.rooms, found.problem) == ([], "OCR read no text")
