"""
listing_image_hashes: one perceptual hash per stored photo, with its share
of near-white pixels (FR-7.1 to FR-7.4, FR-7.13).

Image keys are positional (properties/<id>/0.jpg, 1.jpg and so on), so a
later scrape can store a different picture under the same key. Storing a
listing's photos therefore replaces the rows of the keys it stored, and
keeps the rows of its other keys: those objects are still in MinIO and
still show the same house, from an earlier gallery (FR-7.1). Only the
backfill removes rows, for objects that are no longer in MinIO.

The thresholds of photo matching live here too (NFR-8).
"""
import json
import logging
from datetime import datetime
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

import asyncpg

logger = logging.getLogger(__name__)

# FR-7.5: photo matching runs after each image task. Off until the
# white-canvas share had been checked against real images (FR-7.13).
PHOTO_MATCHING_ON = True

MAX_HASH_DISTANCE = 8           # FR-7.4: two photos match within 8 of 64 bits
MIN_PHOTO_PAIRS = 2             # FR-7.4: two listings match on 2 photo pairs
FREQUENT_HASH_DWELLINGS = 5     # FR-7.3: a hash in more dwellings is ignored
# FR-7.13: from this share an image is white canvas. Checked in November
# 2026 on the 400 whitest of 52,900 stored images (white share 0.38 to
# 0.87): the galleries hold Google map screenshots, broadband and local
# area cards, floorplans and planning drawings, and no single share
# separates them from bright photos. Of the 327 images from 0.50, 302 are
# maps, cards or drawings and 25 are bright rooms; of the 73 from 0.38 to
# 0.49, 26 are maps or drawings. A higher share lets more drawings in to
# save a few photos, a lower one loses more photos than it removes
# drawings, so 0.50 stays.
WHITE_CANVAS_SHARE = 0.50
WIDE_CANDIDATE_METRES = 200     # FR-7.7: pins this far apart, same street
# FR-7.6: below this share of matching photos (of those compared on the
# smaller side) a photo match is stored as POSSIBLE for review and merges
# nothing, until tier 2 checks the rooms (FR-7.20). Wide shots of a street
# are reused across neighbours: two terraced houses two doors apart shared two
# identical aerial photos and nothing else, 2 of 19, and merged.
MERGE_MIN_SHARE = 0.5

# (image_key, phash, white_ratio)
HashRow = Tuple[str, int, float]

_UPSERT_SQL = """
    INSERT INTO listing_image_hashes (listing_id, image_key, phash, white_ratio)
    SELECT $1, k, p, w FROM unnest($2::text[], $3::bigint[], $4::real[]) AS t(k, p, w)
    ON CONFLICT (listing_id, image_key) DO UPDATE
       SET phash = EXCLUDED.phash, white_ratio = EXCLUDED.white_ratio, created_at = now()
"""

_REMOVE_SQL = """
    DELETE FROM listing_image_hashes
    WHERE listing_id = $1 AND image_key = ANY($2::text[])
"""

HASHES_FOR_LISTINGS_SQL = """
    SELECT listing_id, image_key, phash, white_ratio
    FROM listing_image_hashes
    WHERE listing_id = ANY($1::text[])
    ORDER BY listing_id, image_key
"""

# FR-7.3: of the hashes in $1, those that appear in more than $2 dwellings.
# Exact equality, so the index on phash serves it.
FREQUENT_HASHES_SQL = """
    SELECT h.phash
    FROM listing_image_hashes h
    JOIN listings l ON l.listing_id = h.listing_id
    WHERE h.phash = ANY($1::bigint[])
    GROUP BY h.phash
    HAVING count(DISTINCT l.dwelling_id) > $2
"""

# What the listing's last image task stored: the minio_images of its
# latest snapshot that has any. The scraper compares the gallery size with
# the gallery it sees, to fetch the photos again when it has grown.
LAST_STORED_IMAGES_SQL = """
    SELECT minio_images
    FROM listing_snapshots
    WHERE listing_id = $1 AND minio_images IS NOT NULL
    ORDER BY created_at DESC
    LIMIT 1
"""

# FR-7.2: when each hash row was written, to hash an object again after a
# later image task stored a new picture under its key. $1 = listing IDs
# to limit to, or NULL for all.
HASHED_AT_SQL = """
    SELECT listing_id, image_key, created_at
    FROM listing_image_hashes
    WHERE $1::text[] IS NULL OR listing_id = ANY($1::text[])
"""

WHITEST_SQL = """
    SELECT listing_id, image_key, white_ratio
    FROM listing_image_hashes
    ORDER BY white_ratio DESC, listing_id, image_key
    LIMIT $1
"""

WHITE_SHARE_BANDS_SQL = """
    SELECT count(*)                                   AS images,
           count(*) FILTER (WHERE white_ratio >= 0.3) AS from_30,
           count(*) FILTER (WHERE white_ratio >= 0.5) AS from_50,
           count(*) FILTER (WHERE white_ratio >= 0.7) AS from_70,
           count(*) FILTER (WHERE white_ratio >= 0.9) AS from_90
    FROM listing_image_hashes
"""


# Listings with a listings row and at least one stored hash: what
# manage_photos.py match compares.
HASHED_LISTINGS_SQL = """
    SELECT DISTINCT h.listing_id
    FROM listing_image_hashes h
    JOIN listings l ON l.listing_id = h.listing_id
    ORDER BY h.listing_id
"""

# FR-7 measurement (phase 7): every active matched pair, for the share
# that photos confirm.
LINKED_PAIRS_SQL = """
    SELECT listing_id_a, listing_id_b, confidence, match_basis
    FROM listing_matches
    WHERE status = 'active'
    ORDER BY listing_id_a, listing_id_b
"""


def share_text(matches: int, compared: Optional[int]) -> str:
    """'4 of 8 photos match (50%)', or '4 matching photos' when the number
    compared is not known (a match stored before revision 024)."""
    if not compared:
        return f"{matches} matching photo{'s' if matches != 1 else ''}"
    return f"{matches} of {compared} photos match ({matches / compared:.0%})"


def image_keys(minio_images) -> List[str]:
    """The keys in a snapshot's minio_images value: {"keys": [...]} as the
    image task writes it, or a bare list."""
    value = json.loads(minio_images) if isinstance(minio_images, str) else minio_images
    if isinstance(value, dict):
        value = value.get("keys")
    return [k for k in (value or []) if isinstance(k, str)]


async def store_hashes(conn: asyncpg.Connection, listing_id: str, rows: Sequence[HashRow],
                       remove: Sequence[str] = ()) -> Tuple[int, int]:
    """Insert or replace the hash rows of the keys in `rows`, and delete the
    rows of the keys in `remove`, in one transaction. The listing's other
    rows are kept. Returns (stored, removed)."""
    removed = 0
    async with conn.transaction():
        if rows:
            await conn.execute(_UPSERT_SQL, listing_id, [r[0] for r in rows], [r[1] for r in rows],
                               [r[2] for r in rows])
        if remove:
            removed = int((await conn.execute(_REMOVE_SQL, listing_id, list(remove))).split()[-1])
    return len(rows), removed


def gallery_size(minio_images) -> int:
    """The gallery size an image task saw: the photos it tried, or, for
    values written before it recorded that, the photos it stored."""
    value = json.loads(minio_images) if isinstance(minio_images, str) else minio_images
    stored = len(image_keys(value))
    attempted = value.get("attempted") if isinstance(value, dict) else None
    return max(stored, attempted) if isinstance(attempted, int) else stored


async def last_gallery_size(conn: asyncpg.Connection, listing_id: str) -> Optional[int]:
    """The gallery size the listing's last image task saw, or None when
    none has stored anything."""
    value = await conn.fetchval(LAST_STORED_IMAGES_SQL, listing_id)
    return None if value is None else gallery_size(value)


async def hashes_for(conn: asyncpg.Connection, listing_ids: Iterable[str]) -> Dict[str, List[Dict]]:
    """{listing_id: [{image_key, phash, white_ratio}, ...]}."""
    ids = sorted(set(listing_ids))
    result: Dict[str, List[Dict]] = {}
    if not ids:
        return result
    for row in await conn.fetch(HASHES_FOR_LISTINGS_SQL, ids):
        result.setdefault(row["listing_id"], []).append(dict(row))
    return result


async def frequent_hashes(conn: asyncpg.Connection, phashes: Iterable[int],
                          more_than: int = FREQUENT_HASH_DWELLINGS) -> Set[int]:
    values = sorted(set(phashes))
    if not values:
        return set()
    return {r["phash"] for r in await conn.fetch(FREQUENT_HASHES_SQL, values, more_than)}


class PhotoRepository:
    def __init__(self, pool: asyncpg.Pool):
        self.pool = pool

    async def store(self, listing_id: str, rows: Sequence[HashRow], remove: Sequence[str] = ()) -> Tuple[int, int]:
        async with self.pool.acquire() as conn:
            return await store_hashes(conn, listing_id, rows, remove)

    async def hashes_for(self, listing_ids: Iterable[str]) -> Dict[str, List[Dict]]:
        async with self.pool.acquire() as conn:
            return await hashes_for(conn, listing_ids)

    async def hashed_at(self, listing_ids: Optional[Sequence[str]] = None) -> Dict[str, Dict[str, datetime]]:
        """{listing_id: {image_key: when its hash was written}}."""
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(HASHED_AT_SQL, list(listing_ids) if listing_ids else None)
        result: Dict[str, Dict[str, datetime]] = {}
        for row in rows:
            result.setdefault(row["listing_id"], {})[row["image_key"]] = row["created_at"]
        return result

    async def hashed_listings(self) -> List[str]:
        async with self.pool.acquire() as conn:
            return [r["listing_id"] for r in await conn.fetch(HASHED_LISTINGS_SQL)]

    async def linked_pairs(self) -> List[Dict]:
        async with self.pool.acquire() as conn:
            return [dict(r) for r in await conn.fetch(LINKED_PAIRS_SQL)]

    async def whitest(self, limit: int) -> List[Dict]:
        async with self.pool.acquire() as conn:
            return [dict(r) for r in await conn.fetch(WHITEST_SQL, limit)]

    async def white_share_bands(self) -> Dict:
        async with self.pool.acquire() as conn:
            return dict(await conn.fetchrow(WHITE_SHARE_BANDS_SQL))
