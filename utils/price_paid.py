"""
HM Land Registry's Price Paid Data (FR-12.1): where its files are and how
a row of them reads.

The files have no header row. A row is, by position: the transaction's
unique identifier ({GUID}), the price, the date of transfer, the postcode,
the property type (D detached, S semi-detached, T terraced, end of terrace
included, F flat or maisonette, O other), old or new (Y a new build), the
tenure (F freehold, L leasehold), PAON, SAON, street, locality, town,
district, county, the category (A a single residential property sold for
value; B repossessions, buy-to-lets, transfers to companies and other
sales) and, in the monthly file, the record's status (A addition, C
change, D deletion). A yearly file holds the sales of that year by date
of transfer; the monthly file, those lodged in the month, with changes to
and deletions of earlier ones. A sale reaches the files two weeks to two
months after it completes.

Whoever shows these prices must show ATTRIBUTION with them.
"""
import csv
import re
from dataclasses import dataclass
from datetime import date
from typing import AsyncIterator, Iterable, Iterator, List, Optional, Sequence, Set
from uuid import UUID

BASE_URL = "https://price-paid-data.publicdata.landregistry.gov.uk"
MONTHLY_URL = f"{BASE_URL}/pp-monthly-update-new-version.csv"
FIRST_YEAR = 2022           # FR-12.1: the yearly files loaded once

ATTRIBUTION = ("Contains HM Land Registry data © Crown copyright and database right 2021. "
               "This data is licensed under the Open Government Licence v3.0.")

PROPERTY_TYPES = ("D", "S", "T", "F", "O")
CATEGORIES = ("A", "B")
STATUSES = ("A", "C", "D")

# The outward code of a UK postcode: RG30 of "RG30 3HN".
_OUTWARD = re.compile(r"^[A-Z]{1,2}[0-9][0-9A-Z]?$")


def yearly_url(year: int) -> str:
    return f"{BASE_URL}/pp-{year}.csv"


def district(postcode: Optional[str]) -> Optional[str]:
    """The postcode district, the outward code: 'RG30' of 'RG30 3HN',
    'rg303hn' or 'RG30' alone; None for no postcode or a malformed one."""
    compact = "".join((postcode or "").upper().split())
    if _OUTWARD.match(compact):
        return compact
    outward = compact[:-3]
    return outward if len(compact) >= 5 and _OUTWARD.match(outward) else None


@dataclass(frozen=True)
class Sale:
    """One row of a Price Paid file."""
    transaction_id: UUID
    price: int
    sold_on: date
    postcode: str
    property_type: str
    new_build: bool
    tenure: Optional[str]       # F or L; None when the file says neither
    paon: Optional[str]
    saon: Optional[str]
    street: Optional[str]
    category: str
    status: str                 # A, C or D; a yearly file's rows are additions

    @property
    def district(self) -> Optional[str]:
        return district(self.postcode)


def _text(value: str) -> Optional[str]:
    value = value.strip()
    return value or None


def parse(fields: Sequence[str]) -> Sale:
    """A Sale from a row's fields; ValueError naming what is wrong."""
    if len(fields) not in (15, 16):
        raise ValueError(f"{len(fields)} fields, not 15 or 16")
    property_type, category = fields[4].strip(), fields[14].strip()
    status = fields[15].strip() if len(fields) == 16 else "A"
    if property_type not in PROPERTY_TYPES:
        raise ValueError(f"property type {property_type!r}")
    if category not in CATEGORIES:
        raise ValueError(f"category {category!r}")
    if status not in STATUSES:
        raise ValueError(f"record status {status!r}")
    postcode = " ".join(fields[3].upper().split())       # empty for land and new plots without one
    tenure = fields[6].strip()
    return Sale(
        transaction_id=UUID(fields[0].strip().strip("{}")),
        price=int(fields[1]),
        sold_on=date.fromisoformat(fields[2].strip()[:10]),
        postcode=postcode,
        property_type=property_type,
        new_build=fields[5].strip() == "Y",
        tenure=tenure if tenure in ("F", "L") else None,
        paon=_text(fields[7]),
        saon=_text(fields[8]),
        street=_text(fields[9]),
        category=category,
        status=status,
    )


@dataclass
class Reading:
    """What reading a file found: rows read, rows kept, sales without a
    postcode (land and new plots, which no distance can be measured to),
    and rows that could not be read, with the first few problems."""
    read: int = 0
    kept: int = 0
    no_postcode: int = 0
    unreadable: int = 0
    problems: List[str] = None

    def __post_init__(self):
        if self.problems is None:
            self.problems = []

    def bad(self, line_number: int, problem: str) -> None:
        self.unreadable += 1
        if len(self.problems) < 5:
            self.problems.append(f"line {line_number}: {problem}")


def kept(line: str, number: int, districts: Set[str], reading: Reading) -> Optional[Sale]:
    """The sale of a line when it is in one of districts (outward codes,
    upper case), counting in reading what was read, kept, had no postcode
    and was not read; a deletion is always kept, having no postcode to go by: deleting a sale
    that was never stored changes nothing."""
    if not line.strip():
        return None
    reading.read += 1
    try:
        sale = parse(next(csv.reader([line])))
    except (ValueError, IndexError, StopIteration) as e:
        reading.bad(number, str(e))
        return None
    if sale.status == "D" or sale.district in districts:
        reading.kept += 1
        return sale
    if not sale.postcode:
        reading.no_postcode += 1
    return None


def sales_in(lines: Iterable[str], districts: Iterable[str], reading: Reading) -> Iterator[Sale]:
    """The sales of these lines in these postcode districts (kept)."""
    wanted = {d.upper() for d in districts}
    for number, line in enumerate(lines, start=1):
        sale = kept(line, number, wanted, reading)
        if sale is not None:
            yield sale


async def download_lines(url: str, client=None) -> AsyncIterator[str]:
    """The lines of a file on the web, streamed: a yearly file runs to
    hundreds of megabytes."""
    import httpx
    owns = client is None
    client = client or httpx.AsyncClient(timeout=httpx.Timeout(60.0, read=300.0), follow_redirects=True)
    try:
        async with client.stream("GET", url) as response:
            response.raise_for_status()
            async for line in response.aiter_lines():
                yield line
    finally:
        if owns:
            await client.aclose()
