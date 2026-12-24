"""
Price Paid Data rows (FR-12.1): what a row of the Land Registry's files
reads as, and which rows a load keeps.
"""
from datetime import date
from uuid import UUID

import pytest

from utils.price_paid import Reading, district, parse, sales_in, yearly_url

pytestmark = [pytest.mark.unit]

ID = "{0D1C2B3A-4E5F-4A6B-8C7D-0123456789AB}"


def _row(**changes):
    fields = {"id": ID, "price": "345000", "date": "2026-02-05 00:00", "postcode": "ZZ9 9AA", "type": "S",
              "new": "N", "tenure": "F", "paon": "12", "saon": "", "street": "ITEST ROAD", "locality": "",
              "town": "READING", "district": "READING", "county": "READING", "category": "A", "status": "A"}
    fields.update(changes)
    return [fields[k] for k in fields if fields[k] is not None]


def test_a_monthly_row_reads_as_a_sale():
    sale = parse(_row(postcode="zz9  9aa", new="Y", tenure="U", saon="FLAT 2", status="C"))
    assert sale.transaction_id == UUID("0d1c2b3a-4e5f-4a6b-8c7d-0123456789ab")
    assert (sale.price, sale.sold_on, sale.postcode, sale.district) == (345000, date(2026, 2, 5), "ZZ9 9AA", "ZZ9")
    assert (sale.property_type, sale.new_build, sale.tenure, sale.paon, sale.saon, sale.street) == \
        ("S", True, None, "12", "FLAT 2", "ITEST ROAD")
    assert (sale.category, sale.status) == ("A", "C")


def test_a_yearly_row_has_no_status_and_is_an_addition():
    assert parse(_row(status=None)).status == "A"


@pytest.mark.parametrize("changes, problem", [
    ({"type": "X"}, "property type 'X'"),
    ({"category": "C"}, "category 'C'"),
    ({"status": "Z"}, "record status 'Z'"),
    ({"price": "a lot"}, "invalid literal"),
    ({"county": None, "category": None, "status": None}, "13 fields"),
])
def test_a_malformed_row_is_refused(changes, problem):
    with pytest.raises(ValueError, match=problem):
        parse(_row(**changes))


@pytest.mark.parametrize("postcode, outward", [
    ("RG30 9ZZ", "RG30"), ("rg309zz", "RG30"), ("RG30", "RG30"), ("RG1 6DD", "RG1"), ("EC1A 1BB", "EC1A"),
    ("W1A 1AA", "W1A"), ("", None), (None, None), ("NOT A POSTCODE", None),
])
def test_the_district_is_the_outward_code(postcode, outward):
    assert district(postcode) == outward


def test_a_load_keeps_the_sales_of_its_districts_and_every_deletion():
    other = "{0D1C2B3A-4E5F-4A6B-8C7D-0123456789AC}"
    lines = [",".join(f'"{f}"' for f in row) for row in (
        _row(), _row(id=other, postcode="ZY8 1AA"), _row(id=other, postcode="", status="D"), _row(type="X"),
        _row(id=other, postcode=""))]
    reading = Reading()
    found = list(sales_in(lines + [""], ["zz9"], reading))
    assert [(s.postcode, s.status) for s in found] == [("ZZ9 9AA", "A"), ("", "D")]
    assert (reading.read, reading.kept, reading.no_postcode, reading.unreadable) == (5, 2, 1, 1)
    assert reading.problems == ["line 4: property type 'X'"]


def test_the_yearly_files_are_named_by_year():
    assert yearly_url(2024) == "https://price-paid-data.publicdata.landregistry.gov.uk/pp-2024.csv"
