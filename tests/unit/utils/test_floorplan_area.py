"""
Unit tests for utils/floorplan_area.py (FR-7.19, AC-47): the floor area
printed on a floorplan, or the sum of its rooms. The text tests need no
OCR; the image tests run Tesseract on synthetic plans and are skipped
where it is not installed (the worker image and CI have it).
"""
import shutil

import pytest

from tests.fixtures.floorplans import AC47_TOTAL, ROOMS_SQFT, encoded, printed_plan
from utils.floorplan_area import ROOMS, TOTAL, area_from_text, read_area

pytestmark = pytest.mark.unit

needs_tesseract = pytest.mark.skipif(shutil.which("tesseract") is None, reason="Tesseract is not installed")


@pytest.mark.parametrize("text, sqft", [
    ("TOTAL FLOOR AREA : 874 sq.ft. (81.2 sq.m.) approx.", 874),                  # AC-47
    ("TOTAL FLOOR AREA: 874 sq/ft. (81.2 sq.m.) approx.", 874),                   # as OCR reads it
    ("TOTAL FLOOR AREA: 874 sqft. (81.2 sq.m.) approx.", 874),
    ("Total area: approx. 81.2 sq. metres (874.2 sq. feet)", 874),
    ("Approximate Gross Internal Area = 81.2 sq m/874 sq ft", 874),
    ("GROSS INTERNAL AREA\n1,101 SQ FT / 102.3 SQ M", 1101),                       # figures on the next line
    ("Total Area = 81.2 m2 / 874 ft2", 874),
    ("Total Area 81.2 m²", 874),                                                   # metres only
    ("Ground Floor\nApprox. 40.4 sq. metres (435.0 sq. feet)\nFirst Floor\n"
     "Approx. 40.8 sq. metres (439.2 sq. feet)\nTotal area: approx. 81.2 sq. metres (874.2 sq. feet)", 874),
    ("Approximate Area = 874 sq ft / 81.2 sq m\nGarage = 151 sq ft / 14 sq m\n"
     "Total = 1025 sq ft / 95.2 sq m", 874),                                       # the house, not with its garage
    # Matterport, as OCR read it on production plans: ² read as "?", a mark after the label.
    ("Approximate total area\u2019\n847 ft?\n78.7 m?\nReduced headroom\n15 ft?\n1.4 m?\nBelow 5 ft\n"
     "(1) Excluding balconies and terraces", 847),
    ("Approximate total area\n1148 ft?\n15 ft?", 1148),                          # metres not read
    ("Approximate total area\u201d\n997 ft?", 997),
])
def test_reads_the_printed_total(text, sqft):
    area = area_from_text(text)
    assert (area.sqft, area.source, area.problem) == (sqft, TOTAL, None)


@pytest.mark.parametrize("text, problem", [
    ("TOTAL FLOOR AREA: 874 sq.ft. (61.2 sq.m.) approx.", "the square feet and square metres of the total disagree"),
    ("TOTAL FLOOR AREA: 87 sq.ft.", "the total is out of bounds"),
    ("Floorplan for illustration only", "no total printed"),
])
def test_a_misread_or_missing_total_gives_no_figure(text, problem):
    area = area_from_text(text)
    assert area.sqft is None and area.source is None
    assert area.problem == f"{problem}, and 0 room size(s) read"


@pytest.mark.parametrize("text, sqft, rooms", [
    ("Kitchen 4.27m x 3.66m\nLiving 5.18m x 3.66m\nBed 3.20m x 2.90m", 472, 3),
    ("Bedroom 3.20m (10'6\") x 2.90m (9'6\")\nKitchen 4.27 x 3.66m", 268, 2),
    ("Kitchen 4.27m x 3.66m (14'0\" x 120\")\nBed 3.20m x 2.90m (10'6\" x 9'6\")", 268, 2),   # feet misread
    ("Kitchen 14'0\" x 12'0\"\nLiving 17'0\" x 12'0\"", 372, 2),                   # feet only
    ("Kitchen 4,27m x 3,66m\nBed 3,20m x 2,90m", 268, 2),                         # decimal commas
])
def test_without_a_total_the_rooms_are_summed(text, sqft, rooms):
    area = area_from_text(text)
    assert (area.sqft, area.source, area.rooms) == (sqft, ROOMS, rooms)


def test_a_matterport_total_with_no_figure_read_falls_back_to_the_rooms():
    area = area_from_text("Approximate total area\u201d\nKitchen 4.27m x 3.66m\nBed 3.20m x 2.90m")
    assert (area.sqft, area.source) == (268, ROOMS)


def test_one_room_or_an_implausible_size_is_not_enough():
    assert area_from_text("Bedroom 3.20m x 2.90m").sqft is None
    assert area_from_text("Garden 32.0m x 12.0m\nBed 3.20m x 2.90m").rooms == 1     # a 32 m side is no room


def test_lines_show_what_ocr_read_about_an_area():
    area = area_from_text("Kitchen\nTOTAL FLOOR AREA: 874 sq.ft. (61.2 sq.m.) approx.\nNot to scale")
    assert area.lines == ["TOTAL FLOOR AREA: 874 sq.ft. (61.2 sq.m.) approx."]


@needs_tesseract
@pytest.mark.parametrize("variant", [dict(), dict(colour=False), dict(scale=0.6)])
def test_ac47_reads_the_total_printed_on_a_plan(variant):
    area = read_area(encoded(printed_plan(AC47_TOTAL, **variant), "JPEG"))
    assert (area.sqft, area.source) == (874, TOTAL)


@needs_tesseract
def test_reads_the_rooms_of_a_plan_with_no_total():
    area = read_area(encoded(printed_plan(None), "JPEG"))
    assert (area.sqft, area.source, area.rooms) == (ROOMS_SQFT, ROOMS, 4)


@needs_tesseract
def test_a_plan_with_neither_gives_no_figure():
    area = read_area(encoded(printed_plan(None, sizes=False)))
    assert area.sqft is None and area.problem == "no total printed, and 0 room size(s) read"


def test_bytes_that_are_no_image_raise():
    with pytest.raises(Exception):
        read_area(b"not a picture")
