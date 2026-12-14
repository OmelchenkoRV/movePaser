"""
Unit tests for utils/floorplan_area.py (FR-7.19, AC-47): the floor area
printed on a floorplan, or the sum of its rooms. The text tests need no
OCR; the image tests run Tesseract on synthetic plans and are skipped
where it is not installed (the worker image and CI have it).
"""
import shutil

import pytest

from tests.fixtures.floorplans import AC47_TOTAL, ROOMS_SQFT, encoded, printed_plan
from utils.floorplan_area import PASSES, ROOMS, TOTAL, FloorArea, area_from_text, best_of, ocr_text, read_area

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


EDENHAM = ("Approximate Gross Internal Area 1181 sq ft - 110 sq m\n(Including Garage)\n"
           "Ground Floor Area 499 sq ft - 46 sq m\nFirst Floor Area 481 sq ft - 45 sq m\n"
           "Garage Area 201 sq ft - 19 sq m")


# Alembic 043: a total stated without its garage is marked, so the living
# area does not take the garage off twice.
@pytest.mark.parametrize("text, excludes", [
    (EDENHAM, False),                                                               # said outright, Alembic 044
    ("Total floor area 109.5 sq.m. (1,179 sq.ft.) approx", False),                # counts what it draws
    ("TOTAL FLOOR AREA : 1176 sq.ft. (109.3 sq.m.) approx.\nGarage 4.82m x 2.59m", False),   # dimensions, no area
    ("TOTAL FLOOR AREA : 1176 sq.ft. (109.3 sq.m.) approx.\nGarage 4.82 x 2.59m", False),
    ("Total area: 1,026 sq ft (95.3 sq m) including garage", False),
    ("GROUND FLOOR 600 sq.ft.\nGARAGE 150 sq.ft.\nTOTAL FLOOR AREA: 1176 sq.ft. (109.3 sq.m.) approx.",
     False),                                                                        # a part before the total
    ("Approximate total area(1)\n1018 ft?\n94.5 m?\nGarage\n152 ft?\n14.1 m?", True),   # GIRAFFE360
    ("Approximate Area = 874 sq ft / 81.2 sq m\nGarage = 151 sq ft / 14 sq m\n"
     "Total = 1025 sq ft / 95.2 sq m", True),
    ("Approximate Area = 874 sq ft / 81.2 sq m (excluding garage)", True),
    ("Approximate total area 847 ft? 78.7 m? (1) Excluding balconies, terraces and garage", True),
    ("Approximate total area 847 ft? 78.7 m? (1) Excluding balconies and terraces", False),
])
def test_a_total_stated_without_its_garage_is_marked(text, excludes):
    area = area_from_text(text)
    assert (area.source, area.excludes_garage) == (TOTAL, excludes)


# A qualifier between the label and its figures is no part printed after the
# total; OCR's stray mark between the label's words does not hide it (172702658,
# whose first floor's 476 sq ft was taken for the house's 1,254).
@pytest.mark.parametrize("text", [
    "Approx. total floor area (Excl. Garage) 1,254 SQ.FT. 116.23 SQ.M.",
    "Approx. total\n\n\u2014\n\nfloor area\n\n(Excl. Garage)\n\n1,254 SQ.FT.\n\n116.23 SQ.M.\n\nGarage\n\nC\n\n"
    "Approx. floor area\n\n\u2014.\n\n476 SQ.FT.\n\n(Excl. Garage)\n\n778 SQ.FT.\n\n44.25 SQ.M.\n\n72.30 SQ.M.",
])
def test_a_qualifier_before_the_total_s_figures_is_read_past(text):
    area = area_from_text(text)
    assert (area.sqft, area.source, area.confirmed, area.excludes_garage) == (1254, TOTAL, True, True)


def test_a_qualifier_with_a_room_s_name_read_into_it_is_read_past():
    # 87569811 as OCR read it: a stray mark before "(Incl. Garage)", the
    # conservatory's name from the drawing after it; the ground floor's 675 is
    # no total.
    text = ("Approx. total\n\nfloor area\n\n\u2014\n\n(Incl. Garage)\n\nConservatory\n\n1,100 SQ.FT.\n\n"
            "102.29 SQ.M.\n\n\u2014,;,\n\nGa\n\nApprox. floor area\n\n425 SQ.FT.\n\n39.52 SQ.M.\n\n"
            "Ground Floor\n\nApprox. floor area\n\n(Excl. Garage &\n\nConservatory)\n\n675 SQ.FT.\n\n62.77 SQ.M.")
    area = area_from_text(text)
    assert (area.sqft, area.confirmed, area.excludes_garage) == (1100, True, False)


def test_a_label_heading_a_breakdown_of_floors_is_no_total():
    # 89125968: the ground floor's 398 sq ft was taken for the house's.
    text = ("Approximate Gross Internal Area\nGround Floor = 37.0 sq m / 398 sq ft\n"
            "First Floor = 36.5 sq m / 393 sq ft\nGarage = 16.5 sq m / 178 sq ft\nTotal = 90.0 sq m / 969 sq ft")
    area = area_from_text(text)
    assert (area.sqft, area.confirmed, area.excludes_garage, area.garage_sqft) == (969, True, False, 178)
    # A floor named inside a total's label is no breakdown.
    assert area_from_text("Total floor area (ground and first floor) 874 sq ft / 81.2 sq m").sqft == 874


@pytest.mark.parametrize("text", [
    # 90970356 as OCR read a small plan: "SQ.FT." as "SOFT", 77.3 sq m without its point.
    "1ST FLOOR\nAPPROK FLOOR\nAREA 377 SOFT\nAPPROX. FLOOR\nGROUND FLOOR\nAREA 455 SOFT\nTOTAL APPROX\n"
    "FLOOR AREA 832 SOFT. (773SQ.M.)",
    "IST FLOOR,\nAREA 37? SOFT.\nGROUND FLOOR:\nAREA 486 SQFT.\nTOTAL APPROX. FLOOR AREA 832 SOFT. (77350.M.)",
])
def test_a_small_plan_s_misread_units_and_lost_point(text):
    area = area_from_text(text)
    assert (area.sqft, area.source) == (832, TOTAL)


# Plans as OCR read them on the server, where a floor's area was taken for the house's.
@pytest.mark.parametrize("text, sqft", [
    # 90970356: the "F" of "FLOOR" dropped and sq m read "S0M": the ground floor's pair won.
    ("1ST FLOOR\nAPPROX FLOOR\nMEASLY,\nSO.M)\n—\nGROUND FLOOR\nAPPROX. FLOOR\nAREA 455 SOFT\n422SQM)\n"
     "TOTAL APPROX\nLOOR AREA 832 SO.FT.(773S0M)", 832),
    # 164002256: a scrap between "total" and "floor area".
    ("Approx. total\nRe\nfloor area\n783 SQ.FT.\nConservatory\n72.84 SQ.M.\n>\nGround Floor\nFirst Floor\n"
     "Approx. floor area\nApprox. floor area\n438 SQ.FT.\n346 SQ.FT.\n40.68 SQ.M.\n32.16 SQ.M.", 783),
    # 89125587: a stray "4" before the breakdown hid that it is one.
    ("Approximate Gross Internal Area\n4\nGround Floor = 76.3 sq m/ 821 sq ft\nFirst Floor = 42.1sq m/ 453 sq ft\n"
     "Total = 118.4 sq m/1,274 sq ft", 1274),
    # 95688282: the total before its label, the ground floor's area after it.
    ("Floor Plans - approx. 97 m? (1045 sq ft) total\nGround Floor\napprox. 51m? - ceiling height 2.62 m\n"
     "Bathroom\nFirst Floor\n2.24 x 1.73m\napprox. 46 m?", 1045),
    # 94897356: each floor's area and no total.
    ("GROUND FLOOR GROSS INTERNAL FLOOR AREA\n347 SQ FT/32.21 SQM\nFIRST FLOOR GROSS INTERNAL FLOOR AREA\n"
     "406 SQ FT/37.78 SQM", 753),
    # A floor's figures before "Total" are no total.
    ("First Floor 35.0 sq m / 377 sq ft Total\n832 sq ft / 77.3 sq m", 832),
    # One floor's area printed twice is no sum.
    ("GROUND FLOOR GROSS INTERNAL FLOOR AREA 347 SQ FT/32.21 SQM\n"
     "GROUND FLOOR GROSS INTERNAL FLOOR AREA 347 SQ FT/32.21 SQM", 347),
])
def test_the_house_s_total_is_not_a_floor_s(text, sqft):
    assert area_from_text(text).sqft == sqft


# Alembic 045: the total with the parts a plan prints apart from its area.
@pytest.mark.parametrize("text, sqft, with_parts", [
    # 96190890, RICS IPMS 2: the agent quotes 1,163, the total with the outbuilding.
    ("Approximate Area = 814 sq ft / 75.6 sqm\nOutbuilding = 357 sq ft / 33.1sqm\nTotal = 1171 sq ft / 108.7 sqm\n"
     "For identification only\nDenotes restricted\nhead height", 814, 1171),
    # 94536594: space of limited headroom and an outbuilding; the agent quotes 1,434.
    ("Approximate Area = 1071 sq ft / 99.4 sqm\n7\na)\nLimited Use Area(s) = 246 sq ft / 22.8 sqm\n"
     "Outbuilding = 117 sq ft / 10.8 sqm\nTotal = 1434 sq ft / 133 sqm", 1071, 1434),
    ("Approximate Area = 874 sq ft / 81.2 sq m\nGarage = 151 sq ft / 14 sq m\nTotal = 1025 sq ft / 95.2 sq m", 874, 1025),
    # One total: none besides.
    ("GROUND FLOOR\n1ST FLOOR\n867 sq.ft. (80.5 sq.m.) approx.\n764 sqft. (71.0 sq.m.) approx,\n"
     "TOTAL FLOOR AREA: 1631 sq.ft. (151.5 sq.m.) approx.", 1631, None),
    ("Approximate Gross Internal Area\nGround Floor = 76.3 sq m/ 821 sq ft\nFirst Floor = 42.1sq m/ 453 sq ft\n"
     "Total = 118.4 sq m/1,274 sq ft", 1274, None),
    ("Approximate Area = 1217 sq ft / 113 sqm\nFor identification only - Not to scale", 1217, None),
    # A total more than twice the area is no total of its parts.
    ("Approximate Area = 500 sq ft / 46.5 sqm\nTotal = 1171 sq ft / 108.7 sqm", 500, None),
])
def test_the_total_with_the_parts_printed_apart_is_kept(text, sqft, with_parts):
    area = area_from_text(text)
    assert (area.sqft, area.with_parts_sqft) == (sqft, with_parts)


def test_a_lost_point_is_only_taken_on_a_whole_number_of_metres():
    # 102.3 sq m is no misread of 10.23: the pair agrees as printed.
    assert area_from_text("Total floor area 1,101 sq ft / 102.3 sq m").sqft == 1101


# Alembic 044: the garage's own area, when the plan prints one.
@pytest.mark.parametrize("text, garage", [
    (EDENHAM, 201),
    ("Approximate total area(1)\n1018 ft?\n94.5 m?\nGarage\n152 ft?\n14.1 m?", 152),          # GIRAFFE360
    ("Approximate Area = 874 sq ft / 81.2 sq m\nGarage = 151 sq ft / 14 sq m\n"
     "Total = 1025 sq ft / 95.2 sq m", 151),
    ("TOTAL FLOOR AREA : 1176 sq.ft. (109.3 sq.m.) approx.\nGarage 4.82m x 2.59m", None),     # dimensions only
    ("TOTAL FLOOR AREA : 1176 sq.ft. (109.3 sq.m.) approx.\nGarage\n16'5 x 8'10\n5.00 x 2.70m", None),
    ("Total floor area 109.5 sq.m. (1,179 sq.ft.) approx", None),
])
def test_the_garage_s_printed_area_is_kept(text, garage):
    area = area_from_text(text)
    assert (area.source, area.garage_sqft) == (TOTAL, garage)


def test_a_sum_of_rooms_never_counts_the_garage():
    area = area_from_text("Kitchen 4.27m x 3.66m\nBed 3.20m x 2.90m\nGarage 5.30 x 2.50m")
    assert (area.source, area.excludes_garage) == (ROOMS, True)
    area = best_of(iter([FloorArea(664, ROOMS, rooms=5, excludes_garage=True), _total(720, False),
                         _total(780, False)]))
    assert (area.source, area.excludes_garage) == (ROOMS, True)


# OCR text of production plans (GIRAFFE360, Matterport, Metropix), 26 November 2026.
@pytest.mark.parametrize("text, sqft, confirmed", [
    # a unit lost: the pair 998 and 92.7 (x 10.764) is the total; the balconies after it are not
    ("Approximate total area\u201d\n\n998\n\n92.7 m?\n\nBalconies and terraces\n\n310 ft?\n\n28.8 m?", 998, True),
    # bare "ft" and "m?", room sizes between them dropped
    ("Approximate total area 13'4\" x 6'1\" 797 ft? 4.07 x 1.86 m 74 m? Reduced headroom 97 ft?", 797, True),
    ("Approximate total area\n\n1128 ft\n\n104.7 m?\n\nReduced headroom\n\n15 ft?", 1128, True),
    ("Approximate total area\u201d\n\n416 ft\n\nLiving Room", 416, False),         # one unit, no ²
    ("Approximate total area\u201d\n\n788 ft*\n\nFloor 0", 788, False),            # ² read as "*"
    ("Approximate total area 804 ft?\n74.6 m*", 804, True),
    # the square feet misread out of bounds: the square metres give it
    ("TOTAL FLOOR AREA\n4 sq.ft. (42.2 sq.m.) approx.", 454, False),
    ("APPROX GROSS INTERNAL FLOOR AREA: 109 SQ.M /H70 SQ_FT", 1173, False),
])
def test_reads_totals_ocr_has_broken(text, sqft, confirmed):
    area = area_from_text(text)
    assert (area.sqft, area.source, area.confirmed) == (sqft, TOTAL, confirmed)


def test_a_hyphenated_unit_misread_in_metres_gives_no_total():
    # "1189 sq-ft. (120.4 sq.m.)": 120.4 is a misread of 110.4, so neither is kept
    area = area_from_text("TOTAL FLOOR AREA : 1189 sq-ft. (120.4 sq.m.) approx.")
    assert area.sqft is None
    assert area.problem.startswith("the square feet and square metres of the total disagree")


def test_the_figures_after_balconies_are_not_the_total():
    assert area_from_text("Approximate total area\nBalconies and terraces\n310 ft?\n28.8 m?").sqft is None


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


def test_a_garden_or_garage_is_no_room():
    area = area_from_text("Garden 32'10\" x 17' (10.00 x 5.30m)\nKitchen 4.27m x 3.66m\nGarage 5.30 x 2.50m\n"
                          "Bed 3.20m x 2.90m")
    assert (area.sqft, area.source, area.rooms) == (268, ROOMS, 2)


# ---------------------------------------------------------------------------
# Over the OCR passes (best_of)
# ---------------------------------------------------------------------------

def _total(sqft, confirmed):
    return FloorArea(sqft, TOTAL, confirmed=confirmed)


def test_the_first_confirmed_total_ends_the_passes():
    taken = []

    def readings():
        for area in (FloorArea(500, ROOMS, rooms=4), _total(874, True), _total(900, True)):
            taken.append(area)
            yield area
    assert best_of(readings()).sqft == 874 and len(taken) == 2


def test_a_total_in_one_unit_counts_when_the_passes_agree():
    assert best_of(iter([_total(780, False), FloorArea(problem="no total printed"), _total(781, False)])).sqft == 780


def test_passes_that_read_a_total_differently_give_the_rooms():
    area = best_of(iter([FloorArea(664, ROOMS, rooms=5), _total(720, False), _total(780, False)]))
    assert (area.sqft, area.source) == (664, ROOMS)
    assert area.problem == "the passes read the total differently: 720, 780"


def test_without_a_total_the_first_pass_with_rooms_counts():
    area = best_of(iter([FloorArea(problem="no total printed"), FloorArea(562, ROOMS, rooms=4)]))
    assert (area.sqft, area.source) == (562, ROOMS)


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
@pytest.mark.parametrize("read_pass", PASSES)
def test_each_pass_reads_the_plan(read_pass):
    assert "TOTAL FLOOR AREA" in ocr_text(encoded(printed_plan(AC47_TOTAL), "JPEG"), read_pass)


def test_read_area_tries_the_later_passes_when_the_first_reads_no_total(monkeypatch):
    # As on production plans with a small grey total: the first pass loses
    # its digits, the enlarged pass reads them. OCR is stood in for.
    import utils.floorplan_area as floorplan_area
    texts = {PASSES[0]: "TOTAL FLOOR AREA / sq.ft. (7 / sq.m.) approx.",
             PASSES[1]: "TOTAL FLOOR AREA : 782 sq.ft. (72.7 sq.m.) approx.",
             PASSES[2]: "never read"}
    read = []
    monkeypatch.setattr(floorplan_area, "ocr_text", lambda data, read_pass: read.append(read_pass) or texts[read_pass])
    area = floorplan_area.read_area(b"a plan")
    assert (area.sqft, area.source, area.confirmed) == (782, TOTAL, True)
    assert read == list(PASSES[:2])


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
