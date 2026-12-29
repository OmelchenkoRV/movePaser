"""
Energy Performance Certificates for sold prices (FR-12.2): which of a
postcode's certificates is a sale's, and the certificates of a bulk file.

The Land Registry names an address by SAON (a flat or unit), PAON (a house
number or name) and street; the register by up to three free address
lines ("12 Itest Road", "Flat 2, 10 Itest Court, Itest Road", "Rose
Cottage, Itest Lane"). Within one postcode a certificate is the sale's
when its lines hold the PAON as a whole word or phrase (12 is not 112 or
12A), the SAON's number or name when the sale has one, no flat when it has
none (a sale of the whole building is not one flat's certificate), and,
for a numbered house, the street's first word: a name is already the
house's within its postcode, and the register leaves the street out of
some. Certificates are typed by whoever lodges them, so names match when
they are close (same_word: Dahila for Dahlia, Annex for Annexe) and a
street when written as one word or two (Brick House for Brickhouse,
Edenway for Eden Way); numbers match exactly.

A house has a certificate each time it is sold or let; the one that
describes it as it sold is the latest lodged before the sale, or within
LODGED_AFTER of it, as a certificate may be lodged a little late. Failing
that, the first lodged after it: an extension since is less likely than
not. A postcode search gives no floor area: only the full certificate
holds it (total_floor_area, in every SAP and RdSAP schema), so the
certificates are taken in that order (in_preference) and the first with
an area wins.

A certificate also says when the house was built (built_year_of, FR-12.20):
an existing home's by an age band, a letter in the full certificate and in
words in a bulk file, a new home's by the year. The middle of a band stands
for it.
"""
import csv
import io
import re
import zipfile
from dataclasses import dataclass
from difflib import SequenceMatcher
from datetime import date, timedelta
from typing import Dict, Iterable, Iterator, List, Optional, Sequence

LODGED_AFTER = timedelta(days=30)

# Words that mark a flat or unit, in either naming.
FLAT_WORDS = {"FLAT", "FLATS", "APARTMENT", "APT", "UNIT", "MAISONETTE", "STUDIO", "ROOM"}

# How alike two names of five letters or more must be to be one name
# misspelt: Dahila is Dahlia (0.83), Faleys is Fayleys (0.92); Brook is not
# Broom and Church not Churchill (0.80).
CLOSE = 0.82
CLOSE_MIN_LETTERS = 5


@dataclass(frozen=True)
class Certificate:
    """A domestic certificate's address, size and date."""
    certificate_id: str
    postcode: str
    address1: Optional[str]
    address2: Optional[str]
    address3: Optional[str]
    uprn: Optional[str]
    floor_m2: Optional[float]           # None until the full certificate is read
    lodged_on: Optional[date]
    address4: Optional[str] = None
    built_year: Optional[int] = None    # built_year_of's, from a bulk file

    @property
    def address(self) -> str:
        return ", ".join(a for a in (self.address1, self.address2, self.address3, self.address4) if a)


def words(text: Optional[str]) -> List[str]:
    """Upper-case words of letters and digits, apostrophes dropped:
    "12a, Chitty's Rd." -> ['12A', 'CHITTYS', 'RD']."""
    text = re.sub(r"['\u2019]", "", (text or "").upper())
    return re.sub(r"[^A-Z0-9]+", " ", text).split()


def same_word(a: str, b: str) -> bool:
    """One word, or one name misspelt: both of letters only, five or more,
    and at least CLOSE alike. Numbers must be equal."""
    if a == b:
        return True
    return (a.isalpha() and b.isalpha() and min(len(a), len(b)) >= CLOSE_MIN_LETTERS
            and SequenceMatcher(None, a, b).ratio() >= CLOSE)


def _holds(phrase: Sequence[str], text: Sequence[str]) -> bool:
    n = len(phrase)
    return n > 0 and any(all(same_word(p, t) for p, t in zip(phrase, text[i:i + n]))
                         for i in range(len(text) - n + 1))


def _names_street(road: Sequence[str], text: Sequence[str]) -> bool:
    """Whether the address names the street by its first word, misspelt or
    not, or written as one word or two: Brickhouse Lane is Brick House Lane,
    Eden Way is Edenway. Run-together words must be spelt alike."""
    if any(same_word(road[0], w) for w in text):
        return True
    joined = {"".join(text[i:i + 2]) for i in range(len(text) - 1)}
    return road[0] in joined or (len(road) > 1 and road[0] + road[1] in text)


def is_certificate_of(certificate: Certificate, paon: Optional[str], saon: Optional[str],
                      street: Optional[str]) -> bool:
    """Whether a certificate of the sale's postcode is of the sale's address."""
    text = words(certificate.address)
    house = words(paon)
    if not house or not _holds(house, text):
        return False
    if saon:
        unit = [w for w in words(saon) if w not in FLAT_WORDS] or words(saon)
        if not _holds(unit, text):
            return False
    elif text and text[0] in FLAT_WORDS:
        return False
    road = words(street)
    named = not any(ch.isdigit() for ch in "".join(house))
    return named or not road or _names_street(road, text)


def in_preference(sold_on: date, certificates: Iterable[Certificate]) -> List[Certificate]:
    """A sale's certificates, best first: those lodged by LODGED_AFTER after
    the sale, the latest first, then those lodged after that, the earliest
    first. Certificates without a date are left out."""
    dated = [c for c in certificates if c.lodged_on]
    before = sorted((c for c in dated if c.lodged_on <= sold_on + LODGED_AFTER),
                    key=lambda c: (c.lodged_on, c.certificate_id), reverse=True)
    after = sorted((c for c in dated if c.lodged_on > sold_on + LODGED_AFTER),
                   key=lambda c: (c.lodged_on, c.certificate_id))
    return before + after


def certificate_for(sold_on: date, certificates: Iterable[Certificate]) -> Optional[Certificate]:
    """Of a sale's certificates with a floor area, the one that describes
    the house as it sold (in_preference)."""
    return next((c for c in in_preference(sold_on, certificates) if c.floor_m2), None)


def floor_area_of(certificate: dict) -> Optional[float]:
    """The total floor area of a full certificate's data, in m2; None when
    it has none."""
    return _number(certificate.get("total_floor_area"))


# The register's age bands for England and Wales, by the letter RdSAP gives
# each (BRE's RdSAP Table S1; L ended and M began with RdSAP 10).
AGE_BANDS = {"A": "before 1900", "B": "1900-1929", "C": "1930-1949", "D": "1950-1966", "E": "1967-1975",
             "F": "1976-1982", "G": "1983-1990", "H": "1991-1995", "I": "1996-2002", "J": "2003-2006",
             "K": "2007-2011", "L": "2012-2021", "M": "2022 onwards"}
BEFORE = 10                 # "before 1900" stands for 1890
ONWARDS = 2                 # "2007 onwards", an older schema's last band, for 2009


def year_of_band(band) -> Optional[int]:
    """The year an age band stands for: the middle of its years, 1890 for
    "before 1900"; a year is itself. Read from the letter ("K"), the words
    ("England and Wales: 2007-2011", "Pre-1900") or a year ("2010", 2010);
    None for one that names none ("NO DATA!", "NR", "0")."""
    text = str(band if band is not None else "").strip()
    text = AGE_BANDS.get(text.upper(), text)
    years = [int(y) for y in re.findall(r"(?<!\d)(?:1[5-9]|20)\d\d(?!\d)", text)]
    if not years:
        return None
    if len(years) > 1:
        return (years[0] + years[1]) // 2
    if re.search(r"before|pre", text, re.IGNORECASE):
        return years[0] - BEFORE
    if "onward" in text.lower():
        return years[0] + ONWARDS
    return years[0]


def _is_new_dwelling(transaction) -> bool:
    return str(transaction or "").strip().lower() in ("6", "new dwelling")


def built_year_of(certificate: dict) -> Optional[int]:
    """When a full certificate says the house was built (FR-12.20): its main
    building part's construction_year (a new home's certificate) or
    construction_age_band (an existing one's), not an extension's; failing
    both, the year a new home's certificate was lodged. None when it says
    nothing."""
    parts = [p for p in certificate.get("sap_building_parts") or [] if isinstance(p, dict)]
    main = next((p for p in parts if str(p.get("building_part_number")) == "1"), parts[0] if parts else {})
    for source in (main, certificate):
        for name in ("construction_year", "construction_age_band"):
            year = year_of_band(source.get(name))
            if year:
                return year
    if _is_new_dwelling(certificate.get("transaction_type")):
        lodged = _date(str(certificate.get("registration_date") or certificate.get("completion_date") or ""))
        return lodged.year if lodged else None
    return None


@dataclass(frozen=True)
class Details:
    """What a full certificate says of a house's size and form (FR-12.15):
    its floor area, built form and property type as the register writes
    them, the D/S/T/F they make (kind_of), its habitable rooms, and the
    year it was built, or the middle of its age band (FR-12.20)."""
    floor_m2: Optional[float]
    built_form: Optional[str]
    property_type: Optional[str]
    habitable_rooms: Optional[int]
    built_year: Optional[int] = None

    @property
    def kind(self) -> Optional[str]:
        return kind_of(self.built_form, self.property_type)


# The register's codes, as the SAP and RdSAP schemas number them.
_BUILT_FORM_CODES = {"1": "D", "2": "S", "3": "T", "4": "T", "5": "T", "6": "T"}
_PROPERTY_TYPE_CODES = {"0": "house", "1": "bungalow", "2": "flat", "3": "maisonette", "4": "park home"}


def kind_of(built_form: Optional[str], property_type: Optional[str]) -> Optional[str]:
    """D, S, T or F from a certificate's built form and property type, by
    name ("Mid-Terrace", "Semi-Detached", "Flat") or by the schemas' code;
    None when neither says (a park home, "NO DATA!")."""
    kind = str(property_type or "").strip().lower()
    kind = _PROPERTY_TYPE_CODES.get(kind, kind)
    if "flat" in kind or "maisonette" in kind:
        return "F"
    if kind == "park home":
        return None
    form = str(built_form or "").strip().lower()
    if form in _BUILT_FORM_CODES:
        return _BUILT_FORM_CODES[form]
    if "semi" in form:
        return "S"
    if "terrace" in form:
        return "T"
    if "detached" in form:
        return "D"
    return None


def _field(data: dict, *names: str):
    for name in names:
        value = data.get(name)
        if value not in (None, ""):
            return value
    return None


def details_of(certificate: dict) -> Details:
    """The size and form of a full certificate's data, by the names the
    register has used for them."""
    rooms = _number(_field(certificate, "number_habitable_rooms", "habitable_room_count", "numberHabitableRooms",
                           "habitable_rooms"))
    built = _field(certificate, "built_form", "builtForm")
    kind = _field(certificate, "property_type", "propertyType", "dwelling_type", "dwellingType")
    return Details(floor_m2=floor_area_of(certificate),
                   built_form=None if built is None else str(built),
                   property_type=None if kind is None else str(kind),
                   habitable_rooms=int(rooms) if rooms else None,
                   built_year=built_year_of(certificate))


# A bulk file's columns, by the names the register has used for them.
_COLUMNS = {
    "certificate_id": ("LMK_KEY", "CERTIFICATE_NUMBER", "RRN", "REPORT_REFERENCE_NUMBER"),
    "postcode": ("POSTCODE",),
    "address1": ("ADDRESS1", "ADDRESS_LINE_1"),
    "address2": ("ADDRESS2", "ADDRESS_LINE_2"),
    "address3": ("ADDRESS3", "ADDRESS_LINE_3"),
    "address4": ("ADDRESS4", "ADDRESS_LINE_4"),
    "uprn": ("UPRN",),
    "floor_m2": ("TOTAL_FLOOR_AREA",),
    "lodged_on": ("LODGEMENT_DATE", "REGISTRATION_DATE", "LODGEMENT_DATETIME"),
    "built": ("CONSTRUCTION_AGE_BAND", "CONSTRUCTION_YEAR"),
    "transaction": ("TRANSACTION_TYPE",),
}
_REQUIRED = ("certificate_id", "postcode", "address1", "floor_m2", "lodged_on")


def _column_map(header: Sequence[str]) -> Dict[str, int]:
    upper = [h.strip().upper().replace("-", "_").replace(" ", "_") for h in header]
    found = {}
    for field, names in _COLUMNS.items():
        for name in names:
            if name in upper:
                found[field] = upper.index(name)
                break
    missing = [f for f in _REQUIRED if f not in found]
    if missing:
        raise ValueError(f"No column for {', '.join(missing)} among {', '.join(header[:40])}")
    return found


def _number(value) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _date(value: str) -> Optional[date]:
    try:
        return date.fromisoformat(value.strip()[:10])
    except (AttributeError, ValueError):
        return None


def certificates_in(rows: Iterable[Sequence[str]]) -> Iterator[Certificate]:
    """The certificates of a bulk file's rows, its header first."""
    rows = iter(rows)
    columns = _column_map(next(rows))

    def cell(row, field):
        i = columns.get(field)
        value = row[i].strip() if i is not None and i < len(row) else ""
        return value or None

    for row in rows:
        if not row or not cell(row, "certificate_id") or not cell(row, "postcode"):
            continue
        lodged_on = _date(cell(row, "lodged_on"))
        built = year_of_band(cell(row, "built"))
        if built is None and lodged_on and _is_new_dwelling(cell(row, "transaction")):
            built = lodged_on.year
        yield Certificate(
            certificate_id=cell(row, "certificate_id"),
            postcode=" ".join(cell(row, "postcode").upper().split()),
            address1=cell(row, "address1"), address2=cell(row, "address2"), address3=cell(row, "address3"),
            address4=cell(row, "address4"), uprn=cell(row, "uprn"), floor_m2=_number(cell(row, "floor_m2")),
            lodged_on=lodged_on, built_year=built)


def certificates_from_file(path: str) -> Iterator[Certificate]:
    """The domestic certificates of a bulk download: a CSV file, or a zip
    holding one (certificates.csv, or the only CSV in it)."""
    if path.lower().endswith(".zip"):
        with zipfile.ZipFile(path) as archive:
            names = [n for n in archive.namelist() if n.lower().endswith(".csv")]
            chosen = [n for n in names if n.rsplit("/", 1)[-1].lower() == "certificates.csv"] or names
            if not chosen:
                raise ValueError(f"No CSV file in {path}")
            with archive.open(chosen[0]) as raw:
                yield from certificates_in(csv.reader(io.TextIOWrapper(raw, encoding="utf-8", errors="replace")))
        return
    with open(path, encoding="utf-8", errors="replace", newline="") as f:
        yield from certificates_in(csv.reader(f))
