"""
Unit tests for manage_viewings.py's parsing and the findings file
(db/repositories/viewings.findings_from_json, FR-11.6): no database.
"""
import pytest

from db.repositories.viewings import findings_from_json
from manage_viewings import build_parser, fmt_cost, parse_cost, parse_photo
from manage_watchlist import UsageError

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("text, expected", [
    ("500", (500, 500)), ("300-800", (300, 800)), ("£1,500-£3,000", (1500, 3000)), ("1.5k-3k", (1500, 3000)),
    ("2k", (2000, 2000)), (None, (None, None)),
])
def test_a_cost(text, expected):
    assert parse_cost(text) == expected


@pytest.mark.parametrize("text", ["cheap", "800-300", "1-2-3", "-500", ""])
def test_a_cost_that_is_not_one(text):
    with pytest.raises(UsageError):
        parse_cost(text)


def test_a_photo_by_id_or_name():
    assert (parse_photo("12"), parse_photo("20261205_144543.jpg")) == (12, "20261205_144543.jpg")


def test_a_cost_written():
    assert (fmt_cost(300, 800), fmt_cost(500, 500), fmt_cost(None, None)) == \
        ("£300–£800", "£500", "cost not known")


def test_the_commands_parse():
    parser = build_parser()
    args = parser.parse_args(["finding", "96271953", "--category", "damp", "--severity", "moderate",
                              "--description", "Mould", "--room", "bathroom", "--cost", "300-800",
                              "--photo", "a.jpg", "--photo", "7"])
    assert (args.category, args.room, args.photo, args.optional, args.status) == \
        ("damp", "bathroom", ["a.jpg", "7"], False, "open")
    change = parser.parse_args(["change", "3", "--optional", "yes", "--room", "-"])
    assert (change.finding_id, change.optional, change.room, change.status) == (3, "yes", "-", None)
    with pytest.raises(SystemExit):
        parser.parse_args(["finding", "96271953", "--category", "rot", "--severity", "moderate",
                           "--description", "x"])


def test_an_assessment_file_is_read_loosely():
    viewing, [damp, fences] = findings_from_json({"viewing": 4, "findings": [
        {"category": "Damp", "severity": "moderate", "description": " Mould on the shower-room ceiling ",
         "room": "Bathroom", "fix": "Extractor fan", "cost": [300, 800], "photos": ["20261205_144543.jpg", 12]},
        {"category": "Garden and fences", "severity": "deal-breaker", "description": "Fences down",
         "cost": {"low": 1500, "high": 3000}, "optional": True, "status": "Confirmed"},
    ]})
    assert viewing == 4
    assert {k: damp[k] for k in ("category", "severity", "description", "room_kind", "cost_low", "cost_high",
                                 "photos", "status", "viewing_id")} == \
        {"category": "damp", "severity": "moderate", "description": "Mould on the shower-room ceiling",
         "room_kind": "bathroom", "cost_low": 300, "cost_high": 800, "photos": ("20261205_144543.jpg", 12),
         "status": "open", "viewing_id": None}
    assert (fences["category"], fences["severity"], fences["optional"], fences["status"]) == \
        ("garden_fences", "deal_breaker", True, "confirmed")


def test_a_bare_list_and_one_cost():
    viewing, [roof] = findings_from_json([{"category": "roof", "severity": "serious",
                                           "description": "Old felt flat roof", "cost": 5000}])
    assert (viewing, roof["cost_low"], roof["cost_high"]) == (None, 5000, 5000)


@pytest.mark.parametrize("doc, message", [
    ({"findings": "x"}, "a list of findings"),
    ({"view": 1, "findings": []}, "a list of findings"),
    ([], "holds no findings"),
    ("text", "a list of findings"),
    ({"viewing": "four", "findings": [{}]}, "viewing is a viewing's id"),
    ([{"category": "rot", "severity": "moderate", "description": "x"}], "finding 1: Unknown category 'rot'"),
    ([{"category": "damp", "severity": "moderate"}], "finding 1: A finding needs a description"),
    ([{"category": "damp", "severity": "moderate", "description": "x", "colour": "red"}],
     "finding 1: no field colour: the fields are category"),
    ([{"category": "damp", "severity": "moderate", "description": "x", "cost": "cheap"}], "finding 1: a cost is"),
    ([{"category": "damp", "severity": "moderate", "description": "x", "cost": [900, 300]}], "its low figure first"),
    ([{"category": "damp", "severity": "moderate", "description": "x", "photos": "a.jpg"}], "photos is a list"),
    ([{"category": "damp", "severity": "moderate", "description": "x", "optional": "yes"}], "optional is true"),
    ([{"category": "damp", "severity": "moderate", "description": "x"},
      {"category": "roof", "severity": "awful", "description": "y"}], "finding 2: Unknown severity 'awful'"),
])
def test_an_assessment_file_s_problems_are_named(doc, message):
    with pytest.raises(ValueError, match=message.replace("(", r"\(").replace(")", r"\)")):
        findings_from_json(doc)


def test_every_problem_of_a_file_is_named_at_once():
    with pytest.raises(ValueError) as e:
        findings_from_json([{"category": "rot", "severity": "moderate", "description": "x"},
                            {"category": "roof", "severity": "awful", "description": "y"}])
    assert "finding 1:" in str(e.value) and "finding 2:" in str(e.value)
