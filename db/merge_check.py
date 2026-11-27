"""
The final check before photos or a floorplan merge two houses (FR-7.20).

Photos alone can mislead: neighbours share a street or aerial shot, and
houses built to one specification look alike room by room, mirror-image
semi-detached houses as much as one house photographed again (measured
on 27 November 2026). A house's plan keeps its rooms, so where both
listings have plans whose rooms can be compared (utils/room_comparison.py,
FR-7.22), the rooms take part:

1. a blocked pair is held back for its own reason: one agent's two live
   listings, or different known house numbers (FR-4.4, FR-8.5);
2. plans whose rooms differ hold the pair back (ROOMS_DIFFER), however
   many photos match: plots of one development share their marketing
   photos but not their plans;
3. tier 1 matching at least photo.merge_min_share of the photos compared
   merges, as FR-7.6 has it. A plan can be drawn wrong, so plans whose
   rooms agree only mirrored do not hold this back: one house's photos of
   its rooms are not its neighbour's;
4. plans whose rooms agree only mirrored hold back anything less
   (MIRRORED_PLANS): the house next door, built as its mirror image, is
   held for review as likely neighbours;
5. plans whose rooms agree, laid out the same way, merge when the photos
   of the rooms agree too: the second pair of the photos tier 1 did not
   pair, those taken again or edited, reaches embedding.min_similarity
   (FR-7.10). This is where FR-7.6 is relaxed for pairs with plans on
   both sides: 90700293 and 95066502, one house with no photo within 8
   bits, merge on their rooms and tier 2. Shared street or aerial shots
   are identical copies, which tier 1 pairs, so they never count here;
6. anything else is held back: LOW_SHARE when tier 1 found photo pairs,
   else nothing more than the floorplan match itself.

Without plans on both sides, or with plans whose rooms cannot be compared
(no dimensions printed), rules 1, 3 and 6 decide, as FR-7.6 did, and a
match by embeddings alone is held for review (FR-7.11).

Photo matching (db/photo_matching.py) and floorplan matching
(db/floorplan_matching.py) both decide by final_check(); the embedding
task runs both again once a listing's photos have their vectors, since
rule 5 needs them.
"""
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

import asyncpg

from utils.room_comparison import DIFFERENT, MIRRORED, SAME, RoomComparison, compare_rooms

LOW_SHARE = "low_share"             # tier 1 matched too few of the photos compared (FR-7.6)
ROOMS_DIFFER = "rooms_differ"       # the plans' rooms differ (FR-7.20)
MIRRORED_PLANS = "mirrored"         # the plans' rooms agree only mirrored: likely neighbours (FR-7.22)


@dataclass(frozen=True)
class Decision:
    merge: bool
    reason: Optional[str] = None            # why it is held back; None with merge False: a floorplan match alone
    room_photos: Optional[float] = None     # tier 2's second pair of the photos tier 1 did not pair, when needed


def rooms_between(rooms: Dict[str, List[Tuple[str, Any]]], listing_id: str, other_id: str) -> Optional[RoomComparison]:
    """The two listings' plans compared by their rooms, from rooms_for()
    (db/repositories/floorplans.py); None unless both have a plan."""
    if not rooms.get(listing_id) or not rooms.get(other_id):
        return None
    return compare_rooms([plan for _, plan in rooms[listing_id]], [plan for _, plan in rooms[other_id]])


def tier1_merges(pairs: int, compared: int, settings) -> bool:
    """Whether tier 1 alone carries the merge (FR-7.6)."""
    return pairs >= settings.min_pairs and bool(compared) and pairs / compared >= settings.merge_min_share


def needs_room_photos(blocked: Optional[str], pairs: int, compared: int, rooms: Optional[RoomComparison],
                      settings) -> bool:
    """Whether rule 5 decides, so tier 2 must be asked."""
    return not blocked and rooms is not None and rooms.verdict == SAME and not tier1_merges(pairs, compared, settings)


def final_check(blocked: Optional[str], pairs: int, compared: int, rooms: Optional[RoomComparison],
                room_photos: Optional[float], settings) -> Decision:
    """The rules of the module docstring. settings: PhotoSettings
    (db/photo_matching.py), for min_pairs, merge_min_share and
    min_similarity."""
    if blocked:
        return Decision(False, blocked, room_photos)
    verdict = rooms.verdict if rooms is not None else None
    if verdict == DIFFERENT:
        return Decision(False, ROOMS_DIFFER, room_photos)
    if tier1_merges(pairs, compared, settings):
        return Decision(True, None, room_photos)
    if verdict == MIRRORED:
        return Decision(False, MIRRORED_PLANS, room_photos)
    if verdict == SAME and room_photos is not None and room_photos >= settings.min_similarity:
        return Decision(True, None, room_photos)
    return Decision(False, LOW_SHARE if pairs >= settings.min_pairs else None, room_photos)


async def decide(pool: asyncpg.Pool, listing_id: str, other_id: str, blocked: Optional[str], pairs: int,
                 compared: int, rooms: Optional[RoomComparison], settings) -> Decision:
    """final_check(), asking tier 2 about the two listings' photos only
    when rule 5 needs it."""
    score = None
    if needs_room_photos(blocked, pairs, compared, rooms, settings):
        from db.embedding_matching import compare_embeddings
        found = (await compare_embeddings(pool, listing_id, [other_id], settings)).get(other_id)
        score = found.fresh_score if found else None
    return final_check(blocked, pairs, compared, rooms, score, settings)
