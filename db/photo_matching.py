"""
Photo matching, tier 1 (FR-7.1 to FR-7.7, FR-7.13) and tier 2's matches
for review (FR-7.11): agents describe one
house differently but often reuse its photos, and a perceptual hash finds
the same photo at another size or quality.

match_photos() runs after the image task has stored a listing's photos
(FR-7.5). It compares them with the photos of the listing's candidates
only, never with every listing:

- candidates (FR-7.7): bedrooms at most one apart, the same property
  type, and the same address, or the same street with pins up to 200 m
  apart. This widens the location rule of FR-4.3, and a wider candidate
  without a photo match stores nothing. Agents disagree about a box room,
  one calling it a fourth bedroom and the next an office, so a relisted
  house can change its count; a pair whose counts differ never merges on
  photos and is stored as POSSIBLE for review (bedrooms_differ);
- left out (FR-7.13, FR-7.3): white-canvas images (floorplans, sketches,
  EPC charts, brochure pages), whose hashes resemble one another, and any
  hash that appears in more than 5 dwellings (logos, placeholders);
- two photos match within 8 of 64 bits, each photo in at most one pair,
  and two listings match on at least 2 pairs (FR-7.4). The 8 bits were
  confirmed on the production photos: at 10, 12, 14 and 16 bits 2, 6, 19
  and 65 pairs of different houses would match, at 8 none;
- a photo match is stored as MATCH with basis PHOTO_HASH, the number of
  pairs and the photos compared on the smaller side, so the share can be
  shown, and merges the dwellings (FR-7.6). Two listings with different
  known house numbers are neighbours whose agent reused a photo, or an
  error: their photo match is stored as POSSIBLE for review and nothing
  merges. Two live listings of one agent never merge either (FR-4.4),
  but shared photos are evidence of a relist the agent left up, so they
  are stored as POSSIBLE for review too;
- a pair whose matching photos are fewer than half of those compared is
  stored as POSSIBLE for review too, until tier 2 checks the rooms
  (FR-7.6, FR-7.20). Wide shots of a street are reused across
  neighbours, and the share alone cannot tell them from one house whose
  photos were taken again: both cases have matched 2 of 19;
- then tier 2 (FR-7.10, FR-7.11): a pair the location rule proposes that
  tier 1 does not match is stored as POSSIBLE by PHOTO_EMBEDDING, with
  its score, when the second pair of the photos tier 1 did not pair
  reaches embedding.min_similarity. It merges nothing on its own.

The numbers above are the defaults. They are settings (photo.* and
location.* in db/app_settings.py, FR-10.4): match_photos() and
compare_listings() read the table each time they are called without
settings, so a change takes effect at the next image task.
"""
import logging
import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Set, Tuple

import asyncpg

from db.matching import address_match, bedrooms_near, blocked, held_for_review, location_match
from db.merge_check import LOW_SHARE, MIRRORED_PLANS, ROOMS_DIFFER, decide, rooms_between  # noqa: F401 (re-exported)
from db.repositories.app_settings import load_app_settings
from db.repositories.dwellings import DwellingRepository, MergeRefused
from db.repositories.embeddings import MIN_SIMILARITY
from db.repositories.floorplans import rooms_for
from db.repositories.matches import LATITUDE_TOLERANCE, LONGITUDE_TOLERANCE, MATCH, POSSIBLE, MatchRepository
from db.repositories.photos import (
    FREQUENT_HASH_DWELLINGS, MAX_HASH_DISTANCE, MERGE_MIN_SHARE, MIN_PHOTO_PAIRS, WHITE_CANVAS_SHARE,
    WIDE_CANDIDATE_METRES, frequent_hashes, hashes_for,
)
from db.repositories.watchlist import WatchlistRepository
from utils.address_parts import normalise_street
from utils.photo_fingerprint import hash_distance
from utils.room_comparison import RoomComparison

logger = logging.getLogger(__name__)

PHOTO_HASH = "PHOTO_HASH"
PHOTO_EMBEDDING = "PHOTO_EMBEDDING"
_METRES_PER_DEGREE = 111_320

# Distance bands of a candidate pair, for manage_photos.py match: within
# the FR-4.3 box (about 35 m) or the same address, and the wider reach of
# FR-7.7 on the same street.
NEAR, WIDE = "near", "wide"


@dataclass(frozen=True)
class PhotoSettings:
    max_distance: int = MAX_HASH_DISTANCE
    min_pairs: int = MIN_PHOTO_PAIRS
    frequent_after: int = FREQUENT_HASH_DWELLINGS
    white_canvas: float = WHITE_CANVAS_SHARE
    wide_metres: float = WIDE_CANDIDATE_METRES
    merge_min_share: float = MERGE_MIN_SHARE            # FR-7.6
    min_similarity: float = MIN_SIMILARITY              # FR-7.10, FR-7.20: tier 2, photos of rooms
    latitude_tolerance: float = LATITUDE_TOLERANCE      # the NEAR band, as in FR-4.3
    longitude_tolerance: float = LONGITUDE_TOLERANCE

    @classmethod
    def from_app(cls, values) -> "PhotoSettings":
        """From db/app_settings.AppSettings."""
        return cls(
            max_distance=values.max_hash_distance, min_pairs=values.min_photo_pairs,
            frequent_after=values.frequent_hash_dwellings, white_canvas=values.white_canvas_share,
            wide_metres=values.wide_candidate_metres, merge_min_share=values.merge_min_share,
            min_similarity=values.min_embedding_similarity, latitude_tolerance=values.latitude_tolerance,
            longitude_tolerance=values.longitude_tolerance,
        )


async def photo_settings(pool: asyncpg.Pool) -> PhotoSettings:
    """The settings the next match uses: the table's, or the defaults."""
    return PhotoSettings.from_app(await load_app_settings(pool))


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
    confidence: str                         # MATCH, or POSSIBLE when the pair is blocked
    compared: int = 0                       # usable photos on the smaller side
    stored: bool = False                    # False on a dry run, or for a rejected pair
    dwelling_id: Optional[int] = None       # the surviving dwelling after a merge
    reason: Optional[str] = None            # why it is POSSIBLE: same_agent, different_house_numbers, low_share,
                                            # rooms_differ or mirrored (db/merge_check.py)
    rooms: Optional[RoomComparison] = None  # the plans compared by their rooms, when both have one (FR-7.22)
    room_photos: Optional[float] = None     # tier 2's score of the photos tier 1 did not pair, when asked
    basis: str = PHOTO_HASH                 # PHOTO_EMBEDDING for a tier 2 match (FR-7.11)

    @property
    def share(self) -> float:
        return len(self.pairs) / self.compared if self.compared else 0.0


def held_back(blocked_reason: Optional[str], pairs: int, compared: int, settings: PhotoSettings) -> Optional[str]:
    """Why a photo match of `pairs` matching photos, of `compared` on the
    smaller side, is stored as POSSIBLE rather than merged, or None to
    merge. A blocked pair keeps its own reason; otherwise a share below
    settings.merge_min_share holds it back (FR-7.6)."""
    if blocked_reason:
        return blocked_reason
    if not compared or pairs / compared < settings.merge_min_share:
        return LOW_SHARE
    return None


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


def closest_misses(a: Sequence[Dict], b: Sequence[Dict],
                   pairs: Sequence[Tuple[str, str, int]]) -> List[Tuple[str, Optional[str], int]]:
    """For each photo of `a` outside `pairs`: the closest photo of `b` and
    the bits between them, closest first. Shows how near a photo taken
    from another angle, or processed, comes to the limit."""
    paired = {p[0] for p in pairs}
    result = []
    for x in a:
        if x["image_key"] in paired:
            continue
        best = min(((hash_distance(x["phash"], y["phash"]), y["image_key"]) for y in b), default=(64, None))
        result.append((x["image_key"], best[1], best[0]))
    return sorted(result, key=lambda r: (r[2], r[0]))


def distance_band(a: Dict, b: Dict, settings: PhotoSettings = PhotoSettings()) -> str:
    """NEAR when the pair shares an address or its pins fall within the
    FR-4.3 box, else WIDE."""
    if a.get("address_id") is not None and a["address_id"] == b.get("address_id"):
        return NEAR
    coords = (a.get("latitude"), a.get("longitude"), b.get("latitude"), b.get("longitude"))
    if any(c is None for c in coords):
        return WIDE
    lat_a, lon_a, lat_b, lon_b = (float(c) for c in coords)
    near = abs(lat_a - lat_b) < settings.latitude_tolerance and abs(lon_a - lon_b) < settings.longitude_tolerance
    return NEAR if near else WIDE


def tier2_reach(a: Dict, b: Dict, settings: PhotoSettings = PhotoSettings()) -> bool:
    """FR-7.11: tier 2 stores a pair tier 1 does not match only where the
    location rule proposes one (db/matching.py): not blocked, and one
    house number, street and postcode, or the same street, bedrooms and
    type, pins within the FR-4.3 box and a similar size."""
    if blocked(a, b):
        return False
    return address_match(a, b) or location_match(a, b, settings.latitude_tolerance, settings.longitude_tolerance)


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
    """FR-7.7: bedrooms at most one apart and the same type (the query
    checks those), and the same address, or the same street with pins at
    most `metres` apart."""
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
    settings: Optional[PhotoSettings] = None,
    apply: bool = True,
    stats: Optional[Dict[str, int]] = None,
) -> List[PhotoMatch]:
    """Compare a listing's stored photos with its candidates' and, unless
    apply is False, store the photo matches and merge on MATCH. Returns the
    photo matches found. Without settings, the table's apply
    (photo_settings()). stats, when given, collects each candidate pair
    once by distance band: stats["candidates"] and stats["with_photos"]
    map (listing, listing) to NEAR or WIDE, the second only for pairs with
    usable photos on both sides."""
    settings = settings if settings is not None else await photo_settings(pool)
    stats = stats if stats is not None else {}
    seen = stats.setdefault("candidates", {})
    with_photos = stats.setdefault("with_photos", {})
    matches = MatchRepository(pool)
    target = await matches.features(listing_id)
    if target is None:
        return []
    watched = await WatchlistRepository(pool).watched_dwelling_ids()
    candidates = await _candidates(matches, target, watched, settings)
    for c in candidates:
        seen[tuple(sorted((listing_id, c["listing_id"])))] = distance_band(target, c, settings)
    if not candidates:
        return []

    async with pool.acquire() as conn:
        hashes = await hashes_for(conn, [listing_id] + [c["listing_id"] for c in candidates])
        if not hashes.get(listing_id):
            return []
        frequent = await frequent_hashes(
            conn, [p["phash"] for photos in hashes.values() for p in photos], settings.frequent_after)
        rooms = await rooms_for(conn, [listing_id] + [c["listing_id"] for c in candidates])
    mine = usable_photos(hashes[listing_id], frequent, settings)

    found: List[PhotoMatch] = []
    tier2: List[Tuple[str, int]] = []      # (candidate, photos compared) tier 1 did not match, for tier 2
    dwellings = DwellingRepository(pool)
    for candidate in sorted(candidates, key=lambda c: c["listing_id"]):
        other_id = candidate["listing_id"]
        reason = held_for_review(target, candidate)
        theirs = usable_photos(hashes.get(other_id, []), frequent, settings)
        if mine.photos and theirs.photos:
            with_photos[tuple(sorted((listing_id, other_id)))] = distance_band(target, candidate, settings)
        pairs = photo_pairs(mine.photos, theirs.photos, settings.max_distance)
        if len(pairs) < settings.min_pairs:
            if mine.photos and theirs.photos and tier2_reach(target, candidate, settings):
                tier2.append((other_id, min(len(mine.photos), len(theirs.photos))))
            continue
        compared = min(len(mine.photos), len(theirs.photos))
        by_rooms = rooms_between(rooms, listing_id, other_id)
        decision = await decide(pool, listing_id, other_id, reason, len(pairs), compared, by_rooms, settings)
        reason = decision.reason
        result = PhotoMatch(listing_id, other_id, pairs, MATCH if decision.merge else POSSIBLE, compared=compared,
                            reason=reason, rooms=by_rooms, room_photos=decision.room_photos)
        found.append(result)
        if not apply:
            continue

        stored = await matches.record(listing_id, other_id, result.confidence, PHOTO_HASH, len(pairs), compared)
        if stored is None:
            logger.info("Photo match left as set by hand", extra={"listing_id": listing_id, "other_listing_id": other_id})
            continue
        result.stored = True
        if stored["confidence"] == MATCH and decision.merge:
            try:
                result.dwelling_id = await dwellings.merge_listings(listing_id, other_id)
            except MergeRefused as e:
                logger.warning("Photo match not merged",
                               extra={"listing_id": listing_id, "other_listing_id": other_id, "error": str(e)})
        logger.info(
            "Photo match stored",
            extra={"listing_id": listing_id, "other_listing_id": other_id, "confidence": stored["confidence"],
                   "match_basis": stored["match_basis"], "photo_matches": len(pairs),
                   "photos_compared": compared, "reason": reason, "dwelling_id": result.dwelling_id,
                   "floorplan_rooms_verdict": by_rooms.verdict if by_rooms else None,
                   "room_photos": decision.room_photos},
        )
    found.extend(await _tier2_matches(pool, matches, listing_id, tier2, settings, apply))
    return found


async def _tier2_matches(pool: asyncpg.Pool, matches: MatchRepository, listing_id: str,
                         wanted: Sequence[Tuple[str, int]], settings: PhotoSettings,
                         apply: bool) -> List[PhotoMatch]:
    """FR-7.8, FR-7.10, FR-7.11: the candidates tier 1 did not match that
    the location rule proposes (tier2_reach), whose photos tier 2 pairs:
    the second pair of the photos tier 1 did not pair reaches
    embedding.min_similarity. Each is stored as POSSIBLE by
    PHOTO_EMBEDDING with its score, for review; it merges nothing on its
    own (the final check, db/merge_check.py, uses it with the plans)."""
    if not wanted:
        return []
    from db.embedding_matching import compare_embeddings
    found = await compare_embeddings(pool, listing_id, [other for other, _ in wanted], settings)
    result: List[PhotoMatch] = []
    for other_id, compared in wanted:
        c = found.get(other_id)
        if c is None or c.fresh_score is None or c.fresh_score < settings.min_similarity:
            continue
        match = PhotoMatch(listing_id, other_id, [(a, b, d) for a, b, d in c.tier1], POSSIBLE, compared=compared,
                           room_photos=c.fresh_score, basis=PHOTO_EMBEDDING)
        result.append(match)
        if not apply:
            continue
        stored = await matches.record_embedding(listing_id, other_id, c.fresh_score, compared)
        if stored is None:
            logger.info("Tier 2 match left as set by hand", extra={"listing_id": listing_id, "other_listing_id": other_id})
            continue
        match.stored = True
        logger.info(
            "Tier 2 match stored",
            extra={"listing_id": listing_id, "other_listing_id": other_id, "confidence": stored["confidence"],
                   "match_basis": stored["match_basis"], "embedding_score": c.fresh_score,
                   "photos_compared": compared, "inserted": stored["inserted"]},
        )
    return result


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
    usable: Tuple[int, int] = (0, 0)    # photos that take part, per side
    misses: Tuple[List, List] = ([], [])    # per side: (key, closest other key, bits), see closest_misses
    settings: PhotoSettings = PhotoSettings()   # the settings it was compared with
    reason: Optional[str] = None        # why would_store is POSSIBLE: the block, LOW_SHARE, ROOMS_DIFFER, mirrored
    rooms: Optional[RoomComparison] = None      # the plans compared by their rooms, when both have one
    room_photos: Optional[float] = None         # tier 2's score of the photos tier 1 did not pair, when asked
    tier2: bool = False                 # tier 1 pairs too few, and tier 2 stores the pair if it scores enough
    same_house: bool = False            # both listings are of one house already: matching compares them no more

    @property
    def compared(self) -> int:
        return min(self.usable)


async def compare_listings(pool: asyncpg.Pool, listing_id: str, other_id: str,
                           settings: Optional[PhotoSettings] = None) -> Optional[Comparison]:
    """Compare two listings' photos whatever their candidate status, and say
    what match_photos() would do with the pair. Stores nothing. Without
    settings, the table's apply."""
    settings = settings if settings is not None else await photo_settings(pool)
    matches = MatchRepository(pool)
    a, b = await matches.features(listing_id), await matches.features(other_id)
    if a is None or b is None:
        return None
    async with pool.acquire() as conn:
        hashes = await hashes_for(conn, [listing_id, other_id])
        frequent = await frequent_hashes(
            conn, [p["phash"] for photos in hashes.values() for p in photos], settings.frequent_after)
        rooms = await rooms_for(conn, [listing_id, other_id])
    mine = usable_photos(hashes.get(listing_id, []), frequent, settings)
    theirs = usable_photos(hashes.get(other_id, []), frequent, settings)
    pairs = photo_pairs(mine.photos, theirs.photos, settings.max_distance)
    same_kind = bedrooms_near(a, b) and a["property_type_id"] == b["property_type_id"]
    candidate = same_kind and wide_candidate(a, b, settings.wide_metres)
    block = held_for_review(a, b)
    same_house = a.get("dwelling_id") is not None and a["dwelling_id"] == b.get("dwelling_id")
    would = reason = room_photos = None
    by_rooms = rooms_between(rooms, listing_id, other_id)
    if candidate and not same_house and len(pairs) >= settings.min_pairs:
        decision = await decide(pool, listing_id, other_id, block, len(pairs),
                                min(len(mine.photos), len(theirs.photos)), by_rooms, settings)
        reason, room_photos = decision.reason, decision.room_photos
        would = MATCH if decision.merge else POSSIBLE
    return Comparison(
        listing_id, other_id, candidate, block, metres_apart(a, b),
        (len(hashes.get(listing_id, [])), len(hashes.get(other_id, []))),
        (mine.white_canvas, theirs.white_canvas), (mine.frequent, theirs.frequent), pairs, would,
        (len(mine.photos), len(theirs.photos)),
        (closest_misses(mine.photos, theirs.photos, pairs),
         closest_misses(theirs.photos, mine.photos, [(p[1], p[0], p[2]) for p in pairs])),
        settings, reason, by_rooms, room_photos,
        bool(candidate and not same_house and len(pairs) < settings.min_pairs and mine.photos and theirs.photos
             and tier2_reach(a, b, settings)),
        same_house,
    )
