"""
The UK House Price Index's full file (FR-12.6): columns found by name, the
months and areas kept, and where the latest file is looked for.
"""
import csv
import io
from datetime import date

import pytest

from utils.hpi import IndexReader, Point, full_file_url, month_of, months_to_try

pytestmark = [pytest.mark.unit]

FILE = """Date,RegionName,AreaCode,AveragePrice,Index,IndexSA,1m%Change,12m%Change,AveragePriceSA,SalesVolume,\
DetachedPrice,DetachedIndex,Detached1m%Change,Detached12m%Change,SemiDetachedPrice,SemiDetachedIndex,\
SemiDetached1m%Change,SemiDetached12m%Change,TerracedPrice,TerracedIndex,Terraced1m%Change,Terraced12m%Change,\
FlatPrice,FlatIndex,Flat1m%Change,Flat12m%Change
01/12/2019,Itestshire,E06000999,300000,140.1,,,,,,500000,141.0,,,350000,139.5,,,280000,138.0,,,200000,130.0,,
01/01/2025,Itestshire,E06000999,340000,150.2,,,,,,560000,151.0,,,390000,149.5,,,310000,148.0,,,210000,,,
01/09/2026,Itestshire,E06000999,345000,152.0,,,,,,570000,153.0,,,395000,151.0,,,315000,149.0,,,212000,131.0,,
01/09/2026,Elsewhere,E06000998,250000,120.0,,,,,,,,,,,,,,,,,,,,,
"""


def _read(areas=None, text=FILE):
    reader = IndexReader(areas)
    return reader, [p for row in csv.reader(io.StringIO(text)) for p in reader.points(row)]


def test_fr126_each_type_s_index_is_kept_for_the_areas_asked_from_2020():
    reader, points = _read({"E06000999"})
    assert reader.rows == 4
    assert points[:5] == [Point("E06000999", date(2025, 1, 1), "A", 150.2),
                          Point("E06000999", date(2025, 1, 1), "D", 151.0),
                          Point("E06000999", date(2025, 1, 1), "S", 149.5),
                          Point("E06000999", date(2025, 1, 1), "T", 148.0),   # no flat index that month
                          Point("E06000999", date(2026, 9, 1), "A", 152.0)]
    assert len(points) == 9 and {p.area_code for p in points} == {"E06000999"}


def test_every_area_is_kept_when_none_are_named():
    assert {p.area_code for p in _read()[1]} == {"E06000999", "E06000998"}


def test_a_file_without_the_columns_is_refused():
    with pytest.raises(ValueError, match="No column for AreaCode"):
        _read(text="Date,RegionName,Index\n01/01/2025,Itestshire,150\n")


@pytest.mark.parametrize("text, month", [
    ("01/09/2026", date(2026, 9, 1)), ("2026-09-01", date(2026, 9, 1)), ("2026-09", date(2026, 9, 1)),
    ("Sep 2026", None), ("", None),
])
def test_a_date_cell_s_month(text, month):
    assert month_of(text) == month


def test_the_latest_file_is_looked_for_from_last_month_back():
    assert months_to_try(date(2026, 12, 15)) == [date(2026, 11, 1), date(2026, 10, 1), date(2026, 9, 1),
                                                 date(2026, 8, 1)]
    assert months_to_try(date(2027, 1, 3), 2) == [date(2026, 12, 1), date(2026, 11, 1)]
    assert full_file_url(date(2026, 9, 1)).endswith("/house-price-index-data/UK-HPI-full-file-2026-09.csv")
