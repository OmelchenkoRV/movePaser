"""
Which Energy Performance Certificate is a sale's (FR-12.2), and the
certificates of a bulk file.
"""
import zipfile
from datetime import date

import pytest

from utils.epc import (
    Certificate, Details, built_year_of, certificate_for, certificates_from_file, certificates_in, details_of,
    floor_area_of, in_preference, is_certificate_of, kind_of, same_word, year_of_band,
)

pytestmark = [pytest.mark.unit]


def _cert(address1, address2=None, lodged=date(2024, 5, 1), floor=97.0, cid="c1"):
    return Certificate(cid, "ZZ9 9AA", address1, address2, None, None, floor, lodged)


@pytest.mark.parametrize("address1, address2, paon, saon, street, mine", [
    ("12 Itest Road", None, "12", None, "ITEST ROAD", True),
    ("12, Itest Road", "Reading", "12", None, "ITEST ROAD", True),
    ("12", "Itest Road", "12", None, "ITEST ROAD", True),
    ("112 Itest Road", None, "12", None, "ITEST ROAD", False),          # another number
    ("12a Itest Road", None, "12", None, "ITEST ROAD", False),
    ("12A Itest Road", None, "12A", None, "ITEST ROAD", True),
    ("Flat 2, 12 Itest Road", None, "12", None, "ITEST ROAD", False),   # a flat is not the whole building
    ("Flat 2, 12 Itest Road", None, "12", "FLAT 2", "ITEST ROAD", True),
    ("Flat 3, 12 Itest Road", None, "12", "FLAT 2", "ITEST ROAD", False),
    ("Apartment 2", "Itest Court, Itest Road", "ITEST COURT", "APARTMENT 2", "ITEST ROAD", True),
    ("Rose Cottage", "Itest Lane", "ROSE COTTAGE", None, "ITEST LANE", True),
    ("12 Other Road", None, "12", None, "ITEST ROAD", False),          # same postcode, another street
    ("12 Itest Road", None, None, None, "ITEST ROAD", False),
    # Typed by hand: a street written as one word or two, misspelt, or left out of a named house's address.
    ("Brambles, Itest House Lane", None, "BRAMBLES", None, "ITESTHOUSE LANE", True),
    ("5 Itestway", None, "5", None, "ITEST WAY", True),
    ("28, Itests Walk", None, "28", None, "ITEST'S WALK", True),
    ("1, Dahila, Woodley", None, "1", None, "DAHLIA", True),
    ("104a Bekerley Avenue", None, "104A", None, "BERKELEY AVENUE", True),
    ("Ridge View, North Hill, Itestham", None, "RIDGE VIEW NORTH HILL", None, "ITEST LANE", True),
    ("The Annex, Itest House, Itest Close", None, "ITEST HOUSE", "ANNEXE", "ITEST CLOSE", True),
    ("Itest House, Itest Close", None, "ITEST HOUSE", "ANNEXE", "ITEST CLOSE", False),   # the main house
    ("12 Broom Road", None, "12", None, "BROOK ROAD", False),          # another street, not a typo
    ("12 Churchill Road", None, "12", None, "CHURCH ROAD", False),
    ("12 Itest Road", None, "13", None, "ITEST ROAD", False),          # numbers stay exact
])
def test_fr122_a_certificate_is_the_sale_s_by_number_or_name_flat_and_street(address1, address2, paon, saon, street,
                                                                               mine):
    assert is_certificate_of(_cert(address1, address2), paon, saon, street) is mine


@pytest.mark.parametrize("a, b, same", [
    ("DAHLIA", "DAHILA", True), ("FAYLEYS", "FALEYS", True), ("HIGHCOTTS", "HIGHCOT", True), ("ANNEXE", "ANNEX", True),
    ("BROOK", "BROOM", False), ("CHURCH", "CHURCHILL", False), ("MILL", "HILL", False), ("12", "13", False),
    ("12A", "12B", False), ("ROAD", "ROAD", True),
])
def test_names_match_when_misspelt_but_numbers_only_when_equal(a, b, same):
    assert same_word(a, b) is same


def test_fr122_the_certificate_lodged_last_before_the_sale_describes_the_house_as_sold():
    old, new, later = (_cert("x", lodged=date(2015, 3, 1), floor=85.0, cid="old"),
                       _cert("x", lodged=date(2024, 2, 1), floor=97.0, cid="new"),
                       _cert("x", lodged=date(2026, 6, 1), floor=120.0, cid="later"))
    assert certificate_for(date(2025, 6, 30), [old, new, later]).certificate_id == "new"
    assert certificate_for(date(2014, 6, 30), [old, new, later]).certificate_id == "old"   # none before: the first after
    late = _cert("x", lodged=date(2025, 7, 20), cid="late")                                 # lodged 20 days after
    assert certificate_for(date(2025, 6, 30), [old, late]).certificate_id == "late"
    assert certificate_for(date(2025, 6, 30), [_cert("x", floor=None), _cert("x", lodged=None)]) is None


def test_fr122_certificates_are_tried_best_first_as_a_search_gives_no_area():
    old, new, later = (_cert("x", lodged=date(2015, 3, 1), floor=None, cid="old"),
                       _cert("x", lodged=date(2024, 2, 1), floor=None, cid="new"),
                       _cert("x", lodged=date(2026, 6, 1), floor=None, cid="later"))
    assert [c.certificate_id for c in in_preference(date(2025, 6, 30), [later, old, new, _cert("x", lodged=None)])] \
        == ["new", "old", "later"]


@pytest.mark.parametrize("data, area", [
    ({"total_floor_area": 97}, 97.0), ({"total_floor_area": "88.5"}, 88.5), ({"total_floor_area": 0}, None),
    ({"floor_area": 50}, None), ({}, None),
])
def test_a_full_certificate_s_total_floor_area(data, area):
    assert floor_area_of(data) == area


@pytest.mark.parametrize("built_form, property_type, kind", [
    ("Mid-Terrace", "House", "T"), ("End-Terrace", "House", "T"), ("Enclosed Mid-Terrace", "House", "T"),
    ("Semi-Detached", "House", "S"), ("Detached", "Bungalow", "D"), ("Semi-Detached", "Flat", "F"),
    (None, "Maisonette", "F"), ("NO DATA!", "House", None), ("Detached", "Park home", None),
    ("4", "0", "T"), ("2", "1", "S"), ("1", "2", "F"), (None, None, None),
])
def test_fr1210_a_certificate_s_form_is_the_land_registry_s_type(built_form, property_type, kind):
    assert kind_of(built_form, property_type) == kind


def test_fr1210_a_full_certificate_s_size_and_form():
    found = details_of({"total_floor_area": 65.4, "built_form": "Mid-Terrace", "property_type": "House",
                        "number_habitable_rooms": "4"})
    assert found == Details(65.4, "Mid-Terrace", "House", 4) and found.kind == "T"
    assert details_of({"totalFloorArea": 1, "builtForm": "Detached", "propertyType": "House"}).kind == "D"
    assert details_of({}) == Details(None, None, None, None)


@pytest.mark.parametrize("band, year", [
    ("A", 1890), ("B", 1914), ("K", 2009), ("L", 2016), ("M", 2024), ("k", 2009),                # a full certificate's
    ("England and Wales: before 1900", 1890), ("England and Wales: 2007-2011", 2009),            # a bulk file's
    ("England and Wales: 2012 onwards", 2014), ("Pre-1900", 1890), ("1750", 1750), (2010, 2010),
    ("NR", None), ("0", None), ("NO DATA!", None), ("INVALID!", None), ("", None), (None, None),
])
def test_fr1220_the_year_an_age_band_stands_for(band, year):
    assert year_of_band(band) == year


def test_fr1220_when_a_full_certificate_says_the_house_was_built():
    main = {"building_part_number": 1, "identifier": "Main Dwelling"}
    extension = {"building_part_number": 2, "identifier": "Extension 1", "construction_age_band": "K"}
    # An existing home's band, the main dwelling's and not its extension's, wherever it stands.
    assert built_year_of({"sap_building_parts": [extension, {**main, "construction_age_band": "C"}]}) == 1939
    # A new home's year; the day it was lodged when it gives none.
    assert built_year_of({"sap_building_parts": [{**main, "construction_year": 2013}], "transaction_type": 6}) == 2013
    assert built_year_of({"sap_building_parts": [main], "transaction_type": "6", "registration_date": "2016-03-01"}) == 2016
    assert built_year_of({"sap_building_parts": [main], "transaction_type": 1, "registration_date": "2016-03-01"}) is None
    assert built_year_of({"sap_building_parts": None}) is None and built_year_of({}) is None
    assert details_of({"sap_building_parts": [{**main, "construction_age_band": "J"}]}).built_year == 2004


def test_fr1220_a_bulk_file_gives_the_age():
    header = [*HEADER, "CONSTRUCTION_AGE_BAND", "TRANSACTION_TYPE"]
    rows = [header, ["a1", "1 Itest Road", "", "", "ZZ9 9AA", "90", "2024-05-01", "", "England and Wales: 1950-1966", "rental"],
            ["a2", "2 Itest Road", "", "", "ZZ9 9AA", "90", "2011-05-01", "", "NO DATA!", "new dwelling"],
            ["a3", "3 Itest Road", "", "", "ZZ9 9AA", "90", "2011-05-01", "", "", "marketed sale"]]
    assert [c.built_year for c in certificates_in(rows)] == [1958, 2011, None]


HEADER = ["LMK_KEY", "ADDRESS1", "ADDRESS2", "ADDRESS3", "POSTCODE", "TOTAL_FLOOR_AREA", "LODGEMENT_DATE", "UPRN"]


def test_a_bulk_file_s_columns_are_found_by_name():
    rows = [HEADER, ["a1", "12 Itest Road", "", "", "zz9 9aa", "97.5", "2024-05-01", "100"],
            ["a2", "14 Itest Road", "", "", "ZZ9 9AA", "", "2023-01-02 00:00:00", ""], ["", "", "", "", "", "", "", ""]]
    found = list(certificates_in(rows))
    assert [(c.certificate_id, c.postcode, c.floor_m2, c.lodged_on, c.uprn) for c in found] == [
        ("a1", "ZZ9 9AA", 97.5, date(2024, 5, 1), "100"), ("a2", "ZZ9 9AA", None, date(2023, 1, 2), None)]
    with pytest.raises(ValueError, match="No column for floor_m2"):
        list(certificates_in([["LMK_KEY", "ADDRESS1", "POSTCODE", "LODGEMENT_DATE"]]))


def test_a_bulk_download_is_read_from_its_zip(tmp_path):
    path = tmp_path / "domestic-E06000038-Reading.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("domestic-E06000038-Reading/recommendations.csv", "LMK_KEY,IMPROVEMENT\n")
        archive.writestr("domestic-E06000038-Reading/certificates.csv",
                         ",".join(HEADER) + "\na1,12 Itest Road,,,ZZ9 9AA,97.5,2024-05-01,\n")
    assert [c.certificate_id for c in certificates_from_file(str(path))] == ["a1"]
