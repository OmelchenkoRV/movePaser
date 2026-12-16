"""
Floorplan matching (FR-7.17, FR-7.18): agents retake, edit and stage a
house's photos, but they reuse the drawing of its plan.

match_floorplans() runs after the floorplan task has stored a listing's
plans (workers/task_handlers.py). It compares the plans' wall-line maps
(FR-7.16, utils/floorplan_walls.py) with those of the listing's
candidates only, never with every listing:

- candidates (FR-7.17): those of the location rule (FR-4.3: the same
  type, and the same address or pins within about 35 m) and those of
  photo matching (FR-7.7: the same street, with pins up to 200 m apart),
  their bedrooms at most one apart, as photo matching allows: a pair
  whose counts differ is held for review and never merges
  (bedrooms_differ). Both listings need a plan with a wall map;
- a pair's score is the best overlay of any plan of one listing with any
  plan of the other: 1.00 for the same drawing. A score of at least the
  setting floorplan.min_overlay is a floorplan match;
- the two listings' plans are also compared by their rooms (FR-7.22,
  utils/room_comparison.py): rooms of one kind and floor with the same
  dimensions, and how they lie. Rooms that agree, laid out the same way,
  make a floorplan match too, whatever the overlay: a plan drawn again by
  another firm keeps its rooms but not its lines. Rooms that agree laid
  out as a mirror image are the house next door built as its mirror
  image; the pair is stored for review as likely neighbours (reason
  "mirrored") and never merges;
- a floorplan match is stored as POSSIBLE with basis FLOORPLAN and its
  score, for review, together with the matching photo pairs that tier 1
  finds for the pair, however few. Nothing merges (FR-7.18): a MATCH
  needs at least one matching photo pair and the rooms checked by tier 2
  (FR-7.20), which is not built yet, and a floorplan alone merges no
  houses until identical neighbouring houses drawn by one firm have been
  measured (AC-43). Two listings with different known house numbers, or
  two live listings of one agent, are stored the same way, with the
  reason in the log;
- a pair stored before keeps its confidence and basis and gains the
  score, except that a POSSIBLE by LOCATION becomes one by FLOORPLAN
  (db/repositories/matches.py). A pair rejected or marked as neighbours
  by hand is left alone.

The threshold is a setting (floorplan.min_overlay, db/app_settings.py,
FR-10.4), read each time match_floorplans() is called without settings.
Its default, 0.5, lies between the 0.38 that no pair of different houses
exceeded and the 1.00 of a shared drawing, as measured on 24 November
2026. manage_photos.py floorplan-report measures the labelled pairs again.
"""
import logging
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

import asyncpg

from db.app_settings import AppSettings
from db.matching import bedrooms_near, held_for_review
from db.photo_matching import NEAR, PhotoSettings, box_degrees, distance_band, photo_pairs, usable_photos, wide_candidate
from db.repositories.app_settings import load_app_settings
from db.repositories.floorplans import rooms_for, walls_for
from db.repositories.matches import MatchRepository
from db.repositories.photos import frequent_hashes, hashes_for
from db.repositories.watchlist import WatchlistRepository
from utils.floorplan_walls import overlay
from db.merge_check import MIRRORED_PLANS as _MIRRORED_PLANS, decide, rooms_between
from db.repositories.dwellings import DwellingRepository, MergeRefused
from db.repositories.matches import MATCH, POSSIBLE
from utils.room_comparison import MIRRORED, SAME, RoomComparison

logger = logging.getLogger(__name__)

FLOORPLAN = "FLOORPLAN"
# FR-7.22: the reason a pair whose plans' rooms are mirror images is held
# for review as likely neighbours (db/merge_check.py).
MIRRORED_PLANS = _MIRRORED_PLANS

Plans = Sequence[Tuple[str, bytes]]     # (image_key, walls) of one listing


def best_overlay(mine: Plans, theirs: Plans) -> Optional[Tuple[float, str, str]]:
    """(score, key, other key) of the two plans that overlay best, one of
    each listing, or None when either listing has none."""
    best = None
    for key_a, walls_a in mine:
        for key_b, walls_b in theirs:
            score = overlay(walls_a, walls_b)
            if best is None or score > best[0]:
                best = (score, key_a, key_b)
    return best


@dataclass
class Scored:
    """A candidate pair with plans on both sides, matched or not."""
    score: float
    plans: Dict[str, str]               # listing -> its plan that overlays best
    reason: Optional[str] = None        # held for review: same_agent, different_house_numbers, bedrooms_differ
    rooms: Optional[RoomComparison] = None      # the plans compared by their rooms (FR-7.22)


@dataclass
class FloorplanMatch:
    listing_id: str
    other_listing_id: str
    score: float
    plans: Tuple[str, str]              # (key, other key): the plans that overlay best
    photo_matches: int = 0              # matching photo pairs from tier 1, however few
    photos_compared: int = 0            # usable photos on the smaller side
    reason: Optional[str] = None        # why it is held back (db/merge_check.py): the block, low_share,
                                        # rooms_differ or mirrored; None for a floorplan match alone
    rooms: Optional[RoomComparison] = None      # the plans compared by their rooms (FR-7.22)
    merge: bool = False                 # the final check merges the pair (FR-7.20)
    room_photos: Optional[float] = None         # tier 2's score of the photos tier 1 did not pair, when asked
    dwelling_id: Optional[int] = None   # the dwelling both are in, once merged
    stored: bool = False                # False on a dry run, or for a pair set apart by hand
    confidence: Optional[str] = None    # as stored: POSSIBLE, or MATCH when it was one before
    basis: Optional[str] = None         # as stored


def _close(a: Dict, b: Dict, photo: PhotoSettings) -> bool:
    """The same address, pins within the FR-4.3 box, or the same street
    with pins up to photo.wide_metres apart."""
    return wide_candidate(a, b, photo.wide_metres) or distance_band(a, b, photo) == NEAR


def is_candidate(a: Dict, b: Dict, settings: AppSettings = AppSettings()) -> bool:
    """FR-7.17: whether two listings' features (MatchRepository.features)
    make them a candidate pair of the location rule or of photo matching."""
    same_kind = (bedrooms_near(a, b)
                 and a.get("property_type_id") is not None and a["property_type_id"] == b.get("property_type_id"))
    return same_kind and _close(a, b, PhotoSettings.from_app(settings))


async def candidates(matches: MatchRepository, target: Dict, watched: Sequence[int],
                     settings: AppSettings) -> List[Dict]:
    """FR-7.17: the candidates of the location rule (FR-4.3) and of photo
    matching (FR-7.7)."""
    photo = PhotoSettings.from_app(settings)
    lat_deg, lon_deg = box_degrees(target.get("latitude"), photo.wide_metres)
    rows = await matches.wide_candidates(target, watched, max(lat_deg, settings.latitude_tolerance),
                                         max(lon_deg, settings.longitude_tolerance))
    return [c for c in rows if _close(target, c, photo)]


async def _count_photo_pairs(pool: asyncpg.Pool, listing_id: str, found: List[FloorplanMatch],
                             settings: AppSettings) -> None:
    """Tier 1's matching photo pairs for each floorplan match, as photo
    matching counts them (FR-7.4), however few."""
    photo = PhotoSettings.from_app(settings)
    async with pool.acquire() as conn:
        hashes = await hashes_for(conn, [listing_id] + [m.other_listing_id for m in found])
        frequent = await frequent_hashes(
            conn, [p["phash"] for photos in hashes.values() for p in photos], photo.frequent_after)
    mine = usable_photos(hashes.get(listing_id, []), frequent, photo).photos
    for m in found:
        theirs = usable_photos(hashes.get(m.other_listing_id, []), frequent, photo).photos
        m.photo_matches = len(photo_pairs(mine, theirs, photo.max_distance))
        m.photos_compared = min(len(mine), len(theirs))


async def match_floorplans(
    pool: asyncpg.Pool,
    listing_id: str,
    settings: Optional[AppSettings] = None,
    apply: bool = True,
    stats: Optional[Dict] = None,
) -> List[FloorplanMatch]:
    """Compare a listing's floorplans with its candidates' and, unless
    apply is False, store the floorplan matches as POSSIBLE. Returns the
    floorplan matches found. Without settings, the table's apply. stats,
    when given, collects stats["scores"]: {(listing, listing): Scored} for
    every candidate pair with plans on both sides, the pair in ID order."""
    settings = settings if settings is not None else await load_app_settings(pool)
    scores = (stats if stats is not None else {}).setdefault("scores", {})
    matches = MatchRepository(pool)
    target = await matches.features(listing_id)
    if target is None:
        return []
    watched = await WatchlistRepository(pool).watched_dwelling_ids()
    others = await candidates(matches, target, watched, settings)
    if not others:
        return []
    async with pool.acquire() as conn:
        plans = await walls_for(conn, [listing_id] + [c["listing_id"] for c in others])
        rooms = await rooms_for(conn, [listing_id] + [c["listing_id"] for c in others])
    mine = plans.get(listing_id)
    if not mine:
        return []

    found: List[FloorplanMatch] = []
    for candidate in sorted(others, key=lambda c: c["listing_id"]):
        other_id = candidate["listing_id"]
        best = best_overlay(mine, plans.get(other_id, []))
        if best is None:
            continue
        score, key, other_key = best
        reason = held_for_review(target, candidate)
        by_rooms = rooms_between(rooms, listing_id, other_id)
        scores[tuple(sorted((listing_id, other_id)))] = Scored(
            score, {listing_id: key, other_id: other_key}, reason, by_rooms)
        verdict = by_rooms.verdict if by_rooms else None
        if score >= settings.min_floorplan_overlay or verdict in (SAME, MIRRORED):
            found.append(FloorplanMatch(listing_id, other_id, score, (key, other_key), reason=reason, rooms=by_rooms))
    if not found:
        return []
    await _count_photo_pairs(pool, listing_id, found, settings)
    photo = PhotoSettings.from_app(settings)
    for m in found:                     # FR-7.20: the final check
        decision = await decide(pool, listing_id, m.other_listing_id, m.reason, m.photo_matches, m.photos_compared,
                                m.rooms, photo)
        m.merge, m.reason, m.room_photos = decision.merge, decision.reason, decision.room_photos
    if not apply:
        return found

    dwellings = DwellingRepository(pool)
    for m in found:
        photos = m.photo_matches or None
        stored = await matches.record_floorplan(listing_id, m.other_listing_id, m.score, photos,
                                                m.photos_compared if photos else None,
                                                m.rooms.rooms if m.rooms else None, m.rooms.verdict if m.rooms else None,
                                                MATCH if m.merge else POSSIBLE)
        if stored is None:
            logger.info("Floorplan match left as set by hand",
                        extra={"listing_id": listing_id, "other_listing_id": m.other_listing_id})
            continue
        m.stored, m.confidence, m.basis = True, stored["confidence"], stored["match_basis"]
        if m.merge and m.confidence == MATCH:
            try:
                m.dwelling_id = await dwellings.merge_listings(listing_id, m.other_listing_id)
            except MergeRefused as e:
                logger.warning("Floorplan match not merged",
                               extra={"listing_id": listing_id, "other_listing_id": m.other_listing_id,
                                      "error": str(e)})
        logger.info(
            "Floorplan match stored",
            extra={"listing_id": listing_id, "other_listing_id": m.other_listing_id, "confidence": m.confidence,
                   "match_basis": m.basis, "floorplan_score": m.score, "photo_matches": m.photo_matches,
                   "floorplan_rooms": m.rooms.rooms if m.rooms else None,
                   "floorplan_rooms_verdict": m.rooms.verdict if m.rooms else None,
                   "room_photos": m.room_photos, "photos_compared": m.photos_compared, "reason": m.reason,
                   "dwelling_id": m.dwelling_id, "inserted": stored["inserted"]},
        )
    return found
