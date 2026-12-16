"""
Photo comparison, tier 2 (FR-7.9, FR-7.10): agents take a house's photos
again from other angles, move the furniture or edit the pictures, and
tier 1's hashes then match too few of them. An embedding recognises the
same room or frontage all the same.

compare_embeddings() compares the photos of a listing with those of other
listings, by the vectors the embedding task stored (FR-7.8):

- the photos compared are those tier 1 compares (db/photo_matching.py,
  usable_photos()): white-canvas images and hashes found in more than 5
  dwellings are left out, under the settings the next image task uses;
  and only photos with a vector take part;
- two photos' similarity is the cosine of their vectors, computed by
  pgvector: 1.00 for the same photo (FR-7.9);
- photos are paired most similar first, each photo in at most one pair,
  as tier 1 pairs its hashes (FR-7.4), so that near-identical photos
  within one listing cannot count twice;
- a pair of listings scores the similarity of its second photo pair:
  two listings match on embeddings when at least 2 photo pairs pass the
  threshold (FR-7.10), which they do exactly when the second pair does.
  The score is also given for the photos tier 1 did not pair, those taken
  again or edited, which tier 2 is for (FR-7.8).

Nothing is stored here. The threshold is set from labelled pairs in the
project's own data before embedding matches are stored (FR-7.10):
manage_photos.py embed-report scores them.
"""
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

import asyncpg

from db.app_settings import AppSettings
from db.floorplan_matching import candidates
from db.matching import held_for_review
from db.photo_matching import PhotoSettings, photo_pairs, photo_settings, usable_photos
from db.repositories.embeddings import embedded_keys, similarities
from db.repositories.matches import MatchRepository
from db.repositories.photos import frequent_hashes, hashes_for
from db.repositories.watchlist import WatchlistRepository
from utils.image_embedding import MODEL

Similar = Tuple[str, str, float]        # (key, other key, cosine similarity)
Pair = Tuple[str, str]                  # two listings, in ID order


def embedding_pairs(similar: Iterable[Similar]) -> List[Similar]:
    """Photo pairs, most similar first, each photo in at most one pair."""
    used_a: Set[str] = set()
    used_b: Set[str] = set()
    pairs: List[Similar] = []
    for key_a, key_b, value in sorted(similar, key=lambda s: (-s[2], s[0], s[1])):
        if key_a in used_a or key_b in used_b:
            continue
        used_a.add(key_a)
        used_b.add(key_b)
        pairs.append((key_a, key_b, value))
    return pairs


def pair_score(pairs: Sequence[Similar], min_pairs: int) -> Optional[float]:
    """The similarity of the min_pairs-th photo pair, the lowest threshold
    at which the listings would match (FR-7.10); None with fewer pairs."""
    return pairs[min_pairs - 1][2] if min_pairs >= 1 and len(pairs) >= min_pairs else None


@dataclass
class EmbeddingComparison:
    listing_id: str
    other_listing_id: str
    pairs: List[Similar]                    # all photos compared, most similar first
    fresh: List[Similar]                    # the photos tier 1 did not pair, most similar first
    tier1: List[Tuple[str, str, int]]       # tier 1's matching pairs (key, other key, bits)
    photos: Tuple[int, int]                 # photos compared on each side
    tier1_compared: int = 0                 # photos tier 1 compares on the smaller side
    min_pairs: int = 2                      # FR-7.10: photo pairs two listings match on

    @property
    def compared(self) -> int:
        """Photos compared on the smaller side."""
        return min(self.photos)

    @property
    def score(self) -> Optional[float]:
        return pair_score(self.pairs, self.min_pairs)

    @property
    def fresh_score(self) -> Optional[float]:
        return pair_score(self.fresh, self.min_pairs)


async def compare_embeddings(pool: asyncpg.Pool, listing_id: str, others: Sequence[str],
                             settings: Optional[PhotoSettings] = None,
                             model: str = MODEL) -> Dict[str, EmbeddingComparison]:
    """{other listing: its comparison with listing_id}, for each other
    listing with photos to compare on both sides. Stores nothing. Without
    settings, the table's apply."""
    settings = settings if settings is not None else await photo_settings(pool)
    others = [x for x in dict.fromkeys(others) if x != listing_id]
    if not others:
        return {}
    ids = [listing_id, *others]
    async with pool.acquire() as conn:
        hashes = await hashes_for(conn, ids)
        frequent = await frequent_hashes(
            conn, [p["phash"] for photos in hashes.values() for p in photos], settings.frequent_after)
        embedded = await embedded_keys(conn, ids, model)
        similar = await similarities(conn, listing_id, others, model)
    usable = {x: usable_photos(hashes.get(x, []), frequent, settings).photos for x in ids}
    keys = {x: {p["image_key"] for p in usable[x]} & embedded.get(x, set()) for x in ids}

    result: Dict[str, EmbeddingComparison] = {}
    mine = keys[listing_id]
    for other in others:
        theirs = keys[other]
        if not mine or not theirs:
            continue
        tier1 = photo_pairs(usable[listing_id], usable[other], settings.max_distance)
        paired_a, paired_b = {p[0] for p in tier1}, {p[1] for p in tier1}
        rows = [s for s in similar.get(other, []) if s[0] in mine and s[1] in theirs]
        result[other] = EmbeddingComparison(
            listing_id, other, embedding_pairs(rows),
            embedding_pairs(s for s in rows if s[0] not in paired_a and s[1] not in paired_b),
            tier1, (len(mine), len(theirs)), min(len(usable[listing_id]), len(usable[other])), settings.min_pairs)
    return result


async def compare_pairs(pool: asyncpg.Pool, pairs: Iterable[Pair], settings: Optional[PhotoSettings] = None,
                        model: str = MODEL) -> Dict[Pair, EmbeddingComparison]:
    """{pair: comparison} for each pair, in ID order, with photos to
    compare on both sides; each listing is compared with all its partners
    at once."""
    settings = settings if settings is not None else await photo_settings(pool)
    partners: Dict[str, List[str]] = {}
    for a, b in {tuple(sorted(p)) for p in pairs}:
        partners.setdefault(a, []).append(b)
    result: Dict[Pair, EmbeddingComparison] = {}
    for a in sorted(partners):
        for b, c in (await compare_embeddings(pool, a, sorted(partners[a]), settings, model)).items():
            result[(a, b)] = c
    return result


async def candidate_pairs(pool: asyncpg.Pool, listing_ids: Sequence[str],
                          settings: AppSettings) -> Dict[Pair, Optional[str]]:
    """{pair: why it must not merge (held_for_review), or None} for the
    candidates of the location rule and of photo matching (FR-4.3, FR-7.7)
    of each listing, among the given listings, as floorplan matching
    proposes them (db/floorplan_matching.py). A pair is found from either
    side."""
    wanted = set(listing_ids)
    matches = MatchRepository(pool)
    watched = await WatchlistRepository(pool).watched_dwelling_ids()
    result: Dict[Pair, Optional[str]] = {}
    for listing_id in listing_ids:
        target = await matches.features(listing_id)
        if target is None:
            continue
        for c in await candidates(matches, target, watched, settings):
            if c["listing_id"] in wanted:
                result.setdefault(tuple(sorted((listing_id, c["listing_id"]))), held_for_review(target, c))
    return result
