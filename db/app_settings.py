"""
The cross-cutting tunables (FR-10.4, FR-10.5): the settings no single task
owns, stored in app_settings (Alembic 031) when changed.

    photo.max_hash_distance        bits two photos may differ by to match (FR-7.4)
    photo.min_pairs                matching photo pairs two listings need (FR-7.4)
    photo.frequent_hash_dwellings  a hash in more dwellings than this is ignored (FR-7.3)
    photo.white_canvas_share       white share from which an image is left out (FR-7.13)
    photo.wide_candidate_metres    pin distance of a photo candidate on the same street (FR-7.7)
    photo.merge_min_share          share of matching photos a merge needs; below it, review (FR-7.6)
    floorplan.min_overlay          wall-line overlay of two plans that is a floorplan match (FR-7.17)
    embedding.min_similarity       tier 2 similarity at which the photos of rooms agree (FR-7.10, FR-7.11, FR-7.20)
    location.latitude_tolerance    degrees of latitude of a location match (FR-4.3)
    location.longitude_tolerance   degrees of longitude of a location match (FR-4.3)
    flags.phrases                  the flag phrases of a description (FR-3.5)
    push.look_back_days            days a change stays pushable (FR-5.7)
    valuation.calibration          × an estimate from sales, from the backtest (FR-12.12)
    valuation.sale_weight          the model's weight in the expected sale price, from the backtest (FR-12.14)
    valuation.sale_shift           × the asking price in the expected sale price, likewise
    valuation.works_inflation      a year's rise in building costs, for the works priced (FR-12.15)

The defaults stay in the code, next to the code that uses them, and a
missing row means the default. A value is checked when it is read
(resolve()): one the rules refuse, or a key the code does not know, is
ignored with a warning, so a bad row cannot stop a run. The API checks a
value before it writes one too (parse()).

A run reads the table when it starts (db/repositories/app_settings.py),
so a change takes effect at the next run, with no restart: the scrape
when it connects, each image task's photo matching, each floorplan
task's floorplan matching, each push step, each email run.

Secrets and connection settings stay in the environment. The settings of
one task stay in its task_payload in scheduled_tasks: the watchlist
check's are in workers/watchlist.py (CheckSettings).
"""
import logging
import math
from dataclasses import dataclass
from typing import Any, Callable, Dict, Mapping, Optional, Tuple

SALE_WEIGHT, SALE_WEIGHT_RANGE = 0.0, (0.0, 1.0)    # none stored: the asking price, unmoved by the model
SALE_SHIFT, SALE_SHIFT_RANGE = 1.0, (0.8, 1.2)      # more than the first, at most the second
WORKS_INFLATION = 0.05                              # building costs a year: the works' prices rise by it

from db.repositories.backtest import CALIBRATION
from db.repositories.embeddings import MIN_SIMILARITY
from db.repositories.floorplans import MIN_OVERLAY
from db.repositories.matches import LATITUDE_TOLERANCE, LONGITUDE_TOLERANCE
from db.repositories.photos import (
    FREQUENT_HASH_DWELLINGS, MAX_HASH_DISTANCE, MERGE_MIN_SHARE, MIN_PHOTO_PAIRS, WHITE_CANVAS_SHARE,
    WIDE_CANDIDATE_METRES,
)
from db.repositories.push_log import EVENT_WINDOW_DAYS
from utils.description_flags import DEFAULT_FLAGS, FlagPhrases

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AppSettings:
    """The values a run uses: each the table's, or the default."""
    max_hash_distance: int = MAX_HASH_DISTANCE
    min_photo_pairs: int = MIN_PHOTO_PAIRS
    frequent_hash_dwellings: int = FREQUENT_HASH_DWELLINGS
    white_canvas_share: float = WHITE_CANVAS_SHARE
    wide_candidate_metres: float = WIDE_CANDIDATE_METRES
    merge_min_share: float = MERGE_MIN_SHARE
    min_floorplan_overlay: float = MIN_OVERLAY
    min_embedding_similarity: float = MIN_SIMILARITY
    latitude_tolerance: float = LATITUDE_TOLERANCE
    longitude_tolerance: float = LONGITUDE_TOLERANCE
    flag_phrases: FlagPhrases = DEFAULT_FLAGS
    push_look_back_days: int = EVENT_WINDOW_DAYS
    valuation_calibration: float = CALIBRATION
    valuation_sale_weight: float = SALE_WEIGHT
    valuation_sale_shift: float = SALE_SHIFT
    valuation_works_inflation: float = WORKS_INFLATION


# ---------------------------------------------------------------------------
# Rules
# ---------------------------------------------------------------------------

def _number(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("must be a number")
    if not math.isfinite(value):
        raise ValueError("must be a finite number")
    return value


def whole(low: int, high: int) -> Callable[[Any], int]:
    """A whole number from low to high."""
    def parse(value: Any) -> int:
        number = _number(value)
        if number != int(number):
            raise ValueError("must be a whole number")
        if not low <= number <= high:
            raise ValueError(f"must be from {low} to {high}")
        return int(number)
    return parse


def above(low: float, high: float) -> Callable[[Any], float]:
    """A number more than low and at most high."""
    def parse(value: Any) -> float:
        number = _number(value)
        if not low < number <= high:
            raise ValueError(f"must be more than {low:g} and at most {high:g}")
        return float(number)
    return parse


def between(low: float, high: float) -> Callable[[Any], float]:
    """A number from low to high, both taken."""
    def parse(value: Any) -> float:
        number = _number(value)
        if not low <= number <= high:
            raise ValueError(f"must be from {low:g} to {high:g}")
        return float(number)
    return parse


def _phrases(value: Any) -> FlagPhrases:
    return FlagPhrases.parse(value)


def _dump(value: Any) -> Any:
    """A value as JSON: phrases as a list, whole floats as whole numbers."""
    if isinstance(value, FlagPhrases):
        return list(value.phrases)
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


@dataclass(frozen=True)
class Setting:
    key: str            # group.name, the row's key and the API's
    field: str          # its AppSettings field
    description: str
    parse: Callable[[Any], Any]     # JSON -> the typed value; ValueError when refused

    @property
    def default(self) -> Any:
        return getattr(AppSettings(), self.field)

    def check(self, value: Any) -> Any:
        """The value as it is stored: parsed, then written back as JSON.
        Raises ValueError with the rule it breaks."""
        return _dump(self.parse(value))


SETTINGS: Dict[str, Setting] = {s.key: s for s in (
    Setting("photo.max_hash_distance", "max_hash_distance",
            "Bits of 64 two photos may differ by and still match (FR-7.4). Above 8, photos of "
            "different houses start to match.", whole(0, 16)),
    Setting("photo.min_pairs", "min_photo_pairs",
            "Matching photo pairs two listings need for a photo match (FR-7.4).", whole(1, 10)),
    Setting("photo.frequent_hash_dwellings", "frequent_hash_dwellings",
            "A photo hash found in more dwellings than this is ignored: logos and placeholders "
            "(FR-7.3).", whole(2, 100)),
    Setting("photo.white_canvas_share", "white_canvas_share",
            "Share of near-white pixels from which an image is left out of photo matching: "
            "floorplans, maps, cards (FR-7.13).", above(0, 1)),
    Setting("photo.wide_candidate_metres", "wide_candidate_metres",
            "Metres two pins on the same street may be apart for a photo candidate (FR-7.7).",
            above(0, 1000)),
    Setting("photo.merge_min_share", "merge_min_share",
            "Share of matching photos, of those compared on the smaller side, that a photo match needs to "
            "merge two houses on its own. Below it the pair is stored as POSSIBLE for review (FR-7.6).",
            above(0, 1)),
    Setting("floorplan.min_overlay", "min_floorplan_overlay",
            "How well the wall lines of two candidates' floorplans must overlay, 1 being the same drawing, "
            "for a floorplan match. A floorplan match is stored as POSSIBLE for review (FR-7.17, FR-7.18).",
            above(0, 1)),
    Setting("embedding.min_similarity", "min_embedding_similarity",
            "Cosine similarity, 1 being the same photo, that the second pair of two listings' photos tier 1 "
            "did not pair must reach for tier 2 to say the photos of their rooms agree. It stores the pair as "
            "POSSIBLE for review; with plans whose rooms agree, it merges the two houses (FR-7.10, FR-7.11, "
            "FR-7.20).", above(0, 1)),
    Setting("location.latitude_tolerance", "latitude_tolerance",
            "Degrees of latitude within which two pins count as one position for a location "
            "match: 0.0003 is about 33 m (FR-4.3).", above(0, 0.005)),
    Setting("location.longitude_tolerance", "longitude_tolerance",
            "Degrees of longitude within which two pins count as one position for a location "
            "match: 0.0005 is about 35 m (FR-4.3).", above(0, 0.01)),
    Setting("flags.phrases", "flag_phrases",
            "Phrases in a description that write a snapshot when they appear or go, and are named "
            "in the email and the push (FR-3.5, FR-3.6). An empty list turns them off.", _phrases),
    Setting("push.look_back_days", "push_look_back_days",
            "Days a change stays pushable: an older one is not pushed, and an unsent push gives up "
            "after this long (FR-5.7).", whole(1, 30)),
    Setting("valuation.calibration", "valuation_calibration",
            "What estimate_price multiplies an estimate from sales by: the median of what houses sold for "
            "over their estimates, which manage_sold_prices.py backtest --calibrate measures and stores "
            "(FR-12.12). 1 is none. db/estimate_price.sql reads it at each valuation.", above(0.5, 1.5)),
    Setting("valuation.sale_weight", "valuation_sale_weight",
            "The expected sale price is the asking price × valuation.sale_shift × (estimate / asking "
            "price)^this: how far the model moves it from the asking price, 0 not at all. "
            "manage_sold_prices.py backtest --calibrate fits both on what houses sold for and stores them "
            "(FR-12.14); db/estimate_price.sql reads them at each valuation.", between(*SALE_WEIGHT_RANGE)),
    Setting("valuation.sale_shift", "valuation_sale_shift",
            "What the expected sale price multiplies the asking price by besides the model's pull "
            "(valuation.sale_weight): below 1 where houses sell under their asking prices (FR-12.14).",
            above(*SALE_SHIFT_RANGE)),
    Setting("valuation.works_inflation", "valuation_works_inflation",
            "How much building costs rise in a year: a condition's works per m² in house_condition_levels "
            "rise by it from the day they were priced (priced_on) to the day valued (FR-12.15). "
            "db/estimate_price.sql reads it at each valuation.", between(0, 0.3)),
)}


def parse(key: str, value: Any) -> Any:
    """The value of `key` as it would be stored. KeyError for an unknown
    key, ValueError with the rule for a value the rules refuse."""
    return SETTINGS[key].check(value)


@dataclass(frozen=True)
class Resolved:
    """One setting as a run sees it: the value it uses, the stored one,
    and why a stored one is ignored."""
    setting: Setting
    value: Any                      # typed
    stored: Any = None              # JSON, None without a row
    problem: Optional[str] = None


def resolve_one(setting: Setting, stored: Any, present: bool) -> Resolved:
    if not present:
        return Resolved(setting, setting.default)
    try:
        return Resolved(setting, setting.parse(stored), stored)
    except ValueError as e:
        return Resolved(setting, setting.default, stored, f"{e}: the default applies")


def resolve(stored: Mapping[str, Any]) -> Tuple[AppSettings, Dict[str, Resolved]]:
    """AppSettings from the table's values by key. A refused value or an
    unknown key is logged and ignored."""
    for key in sorted(set(stored) - set(SETTINGS)):
        logger.warning("Unknown setting in app_settings ignored", extra={"setting": key})
    resolved = {key: resolve_one(s, stored.get(key), key in stored) for key, s in SETTINGS.items()}
    for key, r in resolved.items():
        if r.problem:
            logger.warning("Setting in app_settings ignored: the default applies",
                           extra={"setting": key, "value": r.stored, "error": r.problem})
    values = AppSettings(**{r.setting.field: r.value for r in resolved.values()})
    return values, resolved


def as_json(value: Any) -> Any:
    return _dump(value)

