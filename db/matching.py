"""
The matcher (FR-4.2 to FR-4.6, FR-8.5): runs once for each new listing,
when its listings row is created at its first live scrape.

Candidates are live listings, listings off the market for at most 90
days, and every listing of a watched house (FR-4.2). For each candidate:

- never matched: two live listings from the same known agent (FR-4.4),
  and two listings with different known house numbers (FR-8.5), which
  are neighbours, not one house;
- MATCH on ADDRESS: the same house number, street and postcode (FR-8.5);
- POSSIBLE on LOCATION: the same bedrooms, property type and street,
  positions within 0.0003° of latitude and 0.0005° of longitude, and
  sizes within 5% when both are known and plausible for the bedrooms
  (FR-4.14), the floor area printed on a listing's floorplan preferred to
  the agent's size (FR-7.19); a shared address row counts as the same
  street and position (FR-4.3). A location match alone is never
  more than POSSIBLE, because neighbouring houses of one type pass it
  (FR-4.6).

A MATCH merges the two dwellings; a POSSIBLE only stores the evidence.
A pair rejected or marked as neighbours by hand is never matched again by
the matcher, and no MATCH merges two houses marked as neighbours (FR-4.13).

The two position tolerances are settings (location.latitude_tolerance
and location.longitude_tolerance, db/app_settings.py, FR-10.4): the
scrape reads them when it connects and passes them in, and a call without
them reads the table.
"""
import logging
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Dict, List, Optional

import asyncpg

from db.app_settings import AppSettings
from db.repositories.app_settings import load_app_settings
from db.repositories.dwellings import DwellingRepository, MergeRefused
from db.repositories.matches import (
    LATITUDE_TOLERANCE, LONGITUDE_TOLERANCE, MATCH, POSSIBLE, MatchRepository,
)
from db.repositories.watchlist import WatchlistRepository
from utils.address_parts import (
    normalise_house_number, normalise_postcode, normalise_street, split_house_number,
)
from utils.sizes import listing_sizes, sizes_agree

logger = logging.getLogger(__name__)

SIZE_TOLERANCE = 0.05       # FR-4.3: sizes within 5%
LOCATION = "LOCATION"
ADDRESS = "ADDRESS"


BEDROOMS_DIFFER = "bedrooms_differ"     # photo or floorplan candidates whose bedroom counts differ


def _is_live(features: Dict[str, Any]) -> bool:
    return (features.get("status") or "").strip().upper() != "OFF THE MARKET"


def house_number(features: Dict[str, Any]) -> Optional[str]:
    """The dwelling's house number, or the one at the start of the
    listing's street text."""
    return normalise_house_number(features.get("paon")) or split_house_number(features.get("building"))[0]


def postcode(features: Dict[str, Any]) -> Optional[str]:
    return normalise_postcode(features.get("dwelling_postcode") or features.get("address_postcode"))


def bedroom_count(value: Any) -> Optional[int]:
    """A listing's bedrooms as a number ("3" is 3), or None."""
    digits = re.sub(r"[^0-9]", "", str(value or ""))
    return int(digits) if digits else None


def bedrooms_near(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    """FR-7.7: both bedroom counts known and at most one apart, as photo and
    floorplan matching compare listings: agents disagree about a box room,
    one calling it a fourth bedroom and the next an office."""
    count_a, count_b = bedroom_count(a.get("bedrooms")), bedroom_count(b.get("bedrooms"))
    return count_a is not None and count_b is not None and abs(count_a - count_b) <= 1


def held_for_review(a: Dict[str, Any], b: Dict[str, Any]) -> Optional[str]:
    """Why photo or floorplan matching must not merge a pair of its
    candidates, however well they match, or None: blocked()'s reasons, or
    bedroom counts that differ (BEDROOMS_DIFFER; the candidates allow them
    one apart). Such a pair is stored as POSSIBLE for review."""
    reason = blocked(a, b)
    if reason:
        return reason
    if bedroom_count(a.get("bedrooms")) != bedroom_count(b.get("bedrooms")):
        return BEDROOMS_DIFFER
    return None


def blocked(a: Dict[str, Any], b: Dict[str, Any]) -> Optional[str]:
    """Why two listings must never match, or None."""
    if a.get("agent_id") and a.get("agent_id") == b.get("agent_id") and _is_live(a) and _is_live(b):
        return "same_agent"                                 # FR-4.4
    number_a, number_b = house_number(a), house_number(b)
    if number_a and number_b and number_a != number_b:
        return "different_house_numbers"                    # FR-8.5
    return None


def address_match(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    """FR-8.5: same house number, street and postcode, all known."""
    number = house_number(a)
    street = normalise_street(a.get("building"))
    code = postcode(a)
    return bool(number and street and code
                and number == house_number(b)
                and street == normalise_street(b.get("building"))
                and code == postcode(b))


def location_match(a: Dict[str, Any], b: Dict[str, Any],
                   latitude_tolerance: float = LATITUDE_TOLERANCE,
                   longitude_tolerance: float = LONGITUDE_TOLERANCE) -> bool:
    """FR-4.3: same bedrooms, type and street, close positions, similar
    size."""
    if not a.get("bedrooms") or str(a["bedrooms"]).strip() != str(b.get("bedrooms") or "").strip():
        return False
    if a.get("property_type_id") is None or a["property_type_id"] != b.get("property_type_id"):
        return False
    same_address = a.get("address_id") is not None and a["address_id"] == b.get("address_id")
    if not same_address:
        street = normalise_street(a.get("building"))
        if not street or street != normalise_street(b.get("building")):
            return False
        coords = (a.get("latitude"), a.get("longitude"), b.get("latitude"), b.get("longitude"))
        if any(c is None for c in coords):
            return False
        # Decimal, as stored (numeric), so the tolerance edge is exact.
        lat_a, lon_a, lat_b, lon_b = (Decimal(str(c)) for c in coords)
        if abs(lat_a - lat_b) >= Decimal(str(latitude_tolerance)):
            return False
        if abs(lon_a - lon_b) >= Decimal(str(longitude_tolerance)):
            return False
    # FR-4.14: only sizes plausible for the bedrooms count, the floorplan's
    # printed area, its living area or its area with the garage, before the
    # agent's figure (FR-7.19).
    sizes_a = listing_sizes(a.get("measured_size"), a.get("measured_living"), a.get("size"), a.get("bedrooms"),
                            a.get("measured_gross"))
    sizes_b = listing_sizes(b.get("measured_size"), b.get("measured_living"), b.get("size"), b.get("bedrooms"),
                            b.get("measured_gross"))
    return sizes_agree(sizes_a, sizes_b, SIZE_TOLERANCE)


def judge(a: Dict[str, Any], b: Dict[str, Any], settings: AppSettings = AppSettings()) -> Optional[tuple]:
    """(confidence, basis) for a pair, or None when they do not match."""
    if blocked(a, b):
        return None
    if address_match(a, b):
        return MATCH, ADDRESS
    if location_match(a, b, settings.latitude_tolerance, settings.longitude_tolerance):
        return POSSIBLE, LOCATION
    return None


@dataclass
class MatchResult:
    listing_id: str
    other_listing_id: str
    confidence: str
    basis: str
    inserted: bool
    dwelling_id: Optional[int] = None       # the surviving dwelling after a merge


async def match_new_listing(pool: asyncpg.Pool, listing_id: str,
                            settings: Optional[AppSettings] = None) -> List[MatchResult]:
    """Compare a new listing with its candidates, store the matches and
    merge on MATCH. Returns what was stored. Without settings, the
    table's apply."""
    matches = MatchRepository(pool)
    target = await matches.features(listing_id)
    if target is None:
        return []
    settings = settings if settings is not None else await load_app_settings(pool)
    watched = await WatchlistRepository(pool).watched_dwelling_ids()

    candidates = {c["listing_id"]: c for c in await matches.location_candidates(
        target, watched, settings.latitude_tolerance, settings.longitude_tolerance)}
    number, code = house_number(target), postcode(target)
    if number and code:
        regex = r"^\s*" + re.escape(number) + r"\M"
        for c in await matches.address_candidates(target, code, number, regex, watched):
            candidates.setdefault(c["listing_id"], c)

    results: List[MatchResult] = []
    dwellings = DwellingRepository(pool)
    for other_id in sorted(candidates):
        candidate = candidates[other_id]
        reason = blocked(target, candidate)
        if reason:
            logger.debug("Listings not matched", extra={"listing_id": listing_id,
                                                        "other_listing_id": other_id, "reason": reason})
            continue
        verdict = judge(target, candidate, settings)
        if verdict is None:
            continue
        confidence, basis = verdict
        stored = await matches.record(listing_id, other_id, confidence, basis)
        if stored is None:
            logger.info("Listing match left as set by hand",
                        extra={"listing_id": listing_id, "other_listing_id": other_id})
            continue
        result = MatchResult(listing_id, other_id, stored["confidence"], stored["match_basis"], stored["inserted"])
        if stored["confidence"] == MATCH:
            try:
                result.dwelling_id = await dwellings.merge_listings(listing_id, other_id)
            except MergeRefused as e:
                logger.warning("Match not merged",
                               extra={"listing_id": listing_id, "other_listing_id": other_id, "error": str(e)})
        results.append(result)
        logger.info(
            "Listing match stored",
            extra={"listing_id": listing_id, "other_listing_id": other_id, "confidence": result.confidence,
                   "match_basis": result.basis, "dwelling_id": result.dwelling_id},
        )
    return results
