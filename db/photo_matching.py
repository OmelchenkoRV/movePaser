"""
Photo matching, tier 1 (FR-7.1 to FR-7.7, FR-7.13): agents describe one
house differently but often reuse its photos, and a perceptual hash finds
the same photo at another size or quality.

match_photos() runs after the image task has stored a listing's photos
(FR-7.5). It compares them with the photos of the listing's candidates
only, never with every listing:

- candidates (FR-7.7): the same bedrooms and property type, and the same
  address, or the same street with pins up to 200 m apart. This widens
  the location rule of FR-4.3, and a wider candidate without a photo
  match stores nothing;
- left out (FR-7.13, FR-7.3): white-canvas images (floorplans, sketches,
  EPC charts, brochure pages), whose hashes resemble one another, and any
  hash that appears in more than 5 dwellings (logos, placeholders);
- two photos match within 8 of 64 bits, each photo in at most one pair,
  and two listings match on at least 2 pairs (FR-7.4);
- a photo match is stored as MATCH with basis PHOTO_HASH and the number
  of pairs, and merges the dwellings (FR-7.6). Two listings with
  different known house numbers are neighbours whose agent reused a
  photo, or an error: their photo match is stored as POSSIBLE for review
  and nothing merges. Two live listings of one agent are never matched
  (FR-4.4).
"""
import logging
import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Set, Tuple

import asyncpg

from db.matching import blocked
from db.repositories.dwellings import DwellingRepository, HouseNumbersDiffer
from db.repositories.matches import MATCH, POSSIBLE, MatchRepository
from db.repositories.photos import (
    FREQUENT_HASH_DWELLINGS, MAX_HASH_DISTANCE, MIN_PHOTO_PAIRS, WHITE_CANVAS_SHARE, WIDE_CANDIDATE_METRES,
    frequent_hashes, hashes_for,
)
from db.repositories.watchlist import WatchlistRepository
from utils.address_parts import normalise_street
from utils.photo_fingerprint import hash_distance

logger = logging.getLogger(__name__)

PHOTO_HASH = "PHOTO_HASH"
_METRES_PER_DEGREE = 111_320


@dataclass(frozen=True)
class PhotoSettings:
    max_distance: int = MAX_HASH_DISTANCE
    min_pairs: int = MIN_PHOTO_PAIRS
    frequent_after: int = FREQUENT_HASH_DWELLINGS
    white_canvas: float = WHITE_CANVAS_SHARE
    wide_metres: float = WIDE_CANDIDATE_METRES


@dataclass
class Usable:
    """A listing's photos that take part in matching, and what was left out."""
    photos: List[Dict] = field(default_factory=list)
    white_canvas: int = 0
    frequent: int = 0


@dataclass
class PhotoMatch:
    listing_id: str
    other_listing_id: str
    pairs: List[Tuple[str, str, int]]       # (key, other key, distance)
    confidence: str                         # MATCH, or POSSIBLE for different house numbers
    stored: bool = False                    # False on a dry run, or for a rejected pair
    dwelling_id: Optional[int] = None       # the surviving dwelling after a merge
    reason: Optional[str] = None


def usable_photos(hashes: Sequence[Dict], frequent: Set[int], settings: PhotoSettings) -> Usable:
    usable = Usable()
    for photo in hashes:
        if photo["white_ratio"] is not None and photo["white_ratio"] >= settings.white_canvas:
            usable.white_canvas += 1
        elif photo["phash"] in frequent:
            usable.frequent += 1
        else:
            usable.photos.append(photo)
    return usable


def photo_pairs(a: Sequence[Dict], b: Sequence[Dict], max_distance: int) -> List[Tuple[str, str, int]]:
    """Matching photo pairs within max_distance bits, closest first, each
    photo in at most one pair (FR-7.4). Near-identical photos within one
    listing therefore cannot count twice."""
    close = sorted(
        (hash_distance(x["phash"], y["phash"]), x["image_key"], y["image_key"])
        for x in a for y in b
    )
    used_a, used_b, pairs = set(), set(), []
    for distance, key_a, key_b in close:
        if distance > max_distance:
            break
        if key_a in used_a or key_b in used_b:
            continue
        used_a.add(key_a)
        used_b.add(key_b)
        pairs.append((key_a, key_b, distance))
    return pairs


def metres_apart(a: Dict, b: Dict) -> Optional[float]:
    """Distance between two pins, or None when either is missing. An
    equirectangular approximation: exact enough at a few hundred metres."""
    coords = (a.get("latitude"), a.get("longitude"), b.get("latitude"), b.get("longitude"))
    if any(c is None for c in coords):
        return None
    lat_a, lon_a, lat_b, lon_b = (float(c) for c in coords)
    dy = (lat_b - lat_a) * _METRES_PER_DEGREE
    dx = (lon_b - lon_a) * _METRES_PER_DEGREE * math.cos(math.radians((lat_a + lat_b) / 2))
    return math.hypot(dx, dy)


def wide_candidate(a: Dict, b: Dict, metres: float) -> bool:
    """FR-7.7: the same bedrooms and type (the query checks those), and the
    same address, or the same street with pins at most `metres` apart."""
    if a.get("address_id") is not None and a["address_id"] == b.get("address_id"):
        return True
    street = normalise_street(a.get("building"))
    if not street or street != normalise_street(b.get("building")):
        return False
    distance = metres_apart(a, b)
    return distance is not None and distance <= metres


def box_degrees(latitude, metres: float) -> Tuple[float, float]:
    """Half-height and half-width in degrees of a box `metres` around a
    latitude, with a 10% margin for the prefilter."""
    lat = float(latitude) if latitude is not None else 51.5
    reach = metres * 1.1
    return reach / _METRES_PER_DEGREE, reach / (_METRES_PER_DEGREE * math.cos(math.radians(lat)))


async def _candidates(matches: MatchRepository, target: Dict, watched: Sequence[int],
                      settings: PhotoSettings) -> List[Dict]:
    lat_deg, lon_deg = box_degrees(target.get("latitude"), settings.wide_metres)
    rows = await matches.wide_candidates(target, watched, lat_deg, lon_deg)
    return [c for c in rows if wide_candidate(target, c, settings.wide_metres)]


async def match_photos(
    pool: asyncpg.Pool,
    listing_id: str,
    settings: PhotoSettings = PhotoSettings(),
    apply: bool = True,
    stats: Optional[Dict[str, int]] = None,
) -> List[PhotoMatch]:
    """Compare a listing's stored photos with its candidates' and, unless
    apply is False, store the photo matches and merge on MATCH. Returns the
    photo matches found. stats, when given, counts the candidates and
    those with usable photos on both sides."""
    stats = stats if stats is not None else {}
    matches = MatchRepository(pool)
    target = await matches.features(listing_id)
    if target is None:
        return []
    watched = await WatchlistRepository(pool).watched_dwelling_ids()
    candidates = await _candidates(matches, target, watched, settings)
    stats["candidates"] = stats.get("candidates", 0) + len(candidates)
    if not candidates:
        return []

    async with pool.acquire() as conn:
        hashes = await hashes_for(conn, [listing_id] + [c["listing_id"] for c in candidates])
        if not hashes.get(listing_id):
            return []
        frequent = await frequent_hashes(
            conn, [p["phash"] for photos in hashes.values() for p in photos], settings.frequent_after)
    mine = usable_photos(hashes[listing_id], frequent, settings)

    found: List[PhotoMatch] = []
    dwellings = DwellingRepository(pool)
    for candidate in sorted(candidates, key=lambda c: c["listing_id"]):
        other_id = candidate["listing_id"]
        reason = blocked(target, candidate)
        if reason == "same_agent":
            continue
        theirs = usable_photos(hashes.get(other_id, []), frequent, settings)
        if mine.photos and theirs.photos:
            stats["with_photos"] = stats.get("with_photos", 0) + 1
        pairs = photo_pairs(mine.photos, theirs.photos, settings.max_distance)
        if len(pairs) < settings.min_pairs:
            continue
        result = PhotoMatch(listing_id, other_id, pairs, POSSIBLE if reason else MATCH, reason=reason)
        found.append(result)
        if not apply:
            continue

        stored = await matches.record(listing_id, other_id, result.confidence, PHOTO_HASH, len(pairs))
        if stored is None:
            logger.info("Photo match left rejected", extra={"listing_id": listing_id, "other_listing_id": other_id})
            continue
        result.stored = True
        if stored["confidence"] == MATCH and not reason:
            try:
                result.dwelling_id = await dwellings.merge_listings(listing_id, other_id)
            except HouseNumbersDiffer as e:
                logger.warning("Photo match not merged: different house numbers",
                               extra={"listing_id": listing_id, "other_listing_id": other_id, "error": str(e)})
        logger.info(
            "Photo match stored",
            extra={"listing_id": listing_id, "other_listing_id": other_id, "confidence": stored["confidence"],
                   "match_basis": stored["match_basis"], "photo_matches": len(pairs),
                   "reason": reason, "dwelling_id": result.dwelling_id},
        )
    return found


@dataclass
class Comparison:
    """What compare_listings() found, for manage_photos.py compare."""
    listing_id: str
    other_listing_id: str
    candidate: bool
    blocked: Optional[str]
    distance_metres: Optional[float]
    photos: Tuple[int, int]
    white_canvas: Tuple[int, int]
    frequent: Tuple[int, int]
    pairs: List[Tuple[str, str, int]]
    would_store: Optional[str]          # MATCH, POSSIBLE, or None


async def compare_listings(pool: asyncpg.Pool, listing_id: str, other_id: str,
                           settings: PhotoSettings = PhotoSettings()) -> Optional[Comparison]:
    """Compare two listings' photos whatever their candidate status, and say
    what match_photos() would do with the pair. Stores nothing."""
    matches = MatchRepository(pool)
    a, b = await matches.features(listing_id), await matches.features(other_id)
    if a is None or b is None:
        return None
    async with pool.acquire() as conn:
        hashes = await hashes_for(conn, [listing_id, other_id])
        frequent = await frequent_hashes(
            conn, [p["phash"] for photos in hashes.values() for p in photos], settings.frequent_after)
    mine = usable_photos(hashes.get(listing_id, []), frequent, settings)
    theirs = usable_photos(hashes.get(other_id, []), frequent, settings)
    pairs = photo_pairs(mine.photos, theirs.photos, settings.max_distance)
    same_kind = a["bedrooms"] == b["bedrooms"] and a["property_type_id"] == b["property_type_id"]
    candidate = same_kind and wide_candidate(a, b, settings.wide_metres)
    reason = blocked(a, b)
    would = None
    if candidate and reason != "same_agent" and len(pairs) >= settings.min_pairs:
        would = POSSIBLE if reason else MATCH
    return Comparison(
        listing_id, other_id, candidate, reason, metres_apart(a, b),
        (len(hashes.get(listing_id, [])), len(hashes.get(other_id, []))),
        (mine.white_canvas, theirs.white_canvas), (mine.frequent, theirs.frequent), pairs, would,
    )
