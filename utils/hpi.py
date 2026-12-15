"""
The UK House Price Index (FR-12.6): HM Land Registry's monthly full file,
by local authority, month and property type, which brings a sale's price
to the latest month published.

The full file (UK-HPI-full-file-YYYY-MM.csv) holds every area of the UK
from 1968, a row a month and area: Date, RegionName, AreaCode, the index
of all properties (Index) and of each type (DetachedIndex,
SemiDetachedIndex, TerracedIndex, FlatIndex), with prices, changes and
sales beside them. Columns are found by name. Only the areas the sales
lie in and the months since FIRST_MONTH are kept; a type's index is
missing for some areas and months, and that type then falls back to the
area's index of all properties.

A month's file comes out about seven weeks after the month ends, so the
latest file is found by trying the months before this one, latest first.
"""
from dataclasses import dataclass
from datetime import date, datetime
from typing import Dict, Iterator, List, Optional, Sequence, Set

BASE_URL = "https://publicdata.landregistry.gov.uk/market-trend-data/house-price-index-data"
FIRST_MONTH = date(2020, 1, 1)  # sales are loaded from 2022; a margin before
MONTHS_TRIED = 4                # the months back looked for the latest file

# The index of each property type, in the house_price_index's letters: A all.
SERIES = {"A": "Index", "D": "DetachedIndex", "S": "SemiDetachedIndex", "T": "TerracedIndex", "F": "FlatIndex"}


def full_file_url(month: date) -> str:
    return f"{BASE_URL}/UK-HPI-full-file-{month:%Y-%m}.csv"


def months_to_try(today: date, back: int = MONTHS_TRIED) -> List[date]:
    """The months whose file may be the latest, latest first: last month
    and those before it."""
    months = []
    for n in range(1, back + 1):
        year, month = divmod(today.year * 12 + today.month - 1 - n, 12)
        months.append(date(year, month + 1, 1))
    return months


@dataclass(frozen=True)
class Point:
    """One figure of the index: an area's index for a type in a month."""
    area_code: str
    month: date
    property_type: str
    hpi: float


def month_of(text: str) -> Optional[date]:
    """A Date cell's month: 01/09/2026, 2026-09-01 or 2026-09."""
    text = (text or "").strip()
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%Y-%m"):
        try:
            return datetime.strptime(text, fmt).date().replace(day=1)
        except ValueError:
            continue
    return None


def _number(text: str) -> Optional[float]:
    try:
        value = float((text or "").strip())
    except ValueError:
        return None
    return value if value > 0 else None


class IndexReader:
    """Reads the full file row by row, its header first, keeping the areas
    asked for (all when None) from a month on."""

    def __init__(self, areas: Optional[Set[str]] = None, since: date = FIRST_MONTH):
        self.areas = areas
        self.since = since
        self.columns: Optional[Dict[str, int]] = None
        self.rows = 0

    def header(self, row: Sequence[str]) -> None:
        names = {name.strip().lstrip("﻿"): i for i, name in enumerate(row)}
        for needed in ("Date", "AreaCode", SERIES["A"]):
            if needed not in names:
                raise ValueError(f"No column for {needed} in the House Price Index file: {', '.join(names)}")
        self.columns = {"date": names["Date"], "area": names["AreaCode"],
                        **{kind: names[name] for kind, name in SERIES.items() if name in names}}

    def points(self, row: Sequence[str]) -> Iterator[Point]:
        """The row's figures, if its area and month are kept; the first row
        is the header."""
        if self.columns is None:
            self.header(row)
            return
        self.rows += 1
        c = self.columns
        if len(row) <= c["area"]:
            return
        area = row[c["area"]].strip()
        if self.areas is not None and area not in self.areas:
            return
        month = month_of(row[c["date"]])
        if month is None or month < self.since:
            return
        for kind in SERIES:
            if kind in c and c[kind] < len(row):
                value = _number(row[c[kind]])
                if value:
                    yield Point(area, month, kind, value)
