"""Unit tests for utils/address_parts.py (FR-4.3, FR-8.5 to FR-8.7)."""
import pytest

from utils.address_parts import (
    normalise_house_number, normalise_postcode, normalise_street, split_house_number,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("building, expected", [
    ("67 Cumberland Road", ("67", "Cumberland Road")),
    ("14a Tyle Rd", ("14A", "Tyle Rd")),
    ("12-14 High Street", ("12-14", "High Street")),
    ("1, Kings Road", ("1", "Kings Road")),
    ("Tyle Road", (None, "Tyle Road")),
    ("Flat 2", (None, "Flat 2")),
    ("  ", (None, None)),
    (None, (None, None)),
])
def test_split_house_number(building, expected):
    assert split_house_number(building) == expected


@pytest.mark.parametrize("a, b", [
    ("Tyle Rd", "Tyle Road"),
    ("14 Tyle Road", "tyle  road"),
    ("St. Peter's Rd", "St Peters Road"),
    ("Heron Way", "HERON WAY"),
    ("Meadow Cl", "Meadow Close"),
])
def test_same_street_written_differently(a, b):
    assert normalise_street(a) == normalise_street(b)


def test_only_the_last_word_is_expanded():
    assert normalise_street("St Peters Road") == "st peters road"
    assert normalise_street("Church St") == "church street"


def test_different_streets_stay_different():
    assert normalise_street("Tyle Road") != normalise_street("Tyle Close")
    assert normalise_street(None) is None


def test_numbers_and_postcodes():
    assert normalise_house_number(" 14 a ") == "14A"
    assert normalise_house_number(None) is None
    assert normalise_postcode("rg30 4tf") == "RG304TF"
    assert normalise_postcode("") is None
