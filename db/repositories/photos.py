"""
listing_image_hashes: one perceptual hash per stored photo, with its share
of near-white pixels (FR-7.1 to FR-7.4, FR-7.13).

Image keys are positional (properties/<id>/0.jpg, 1.jpg and so on), so a
later scrape can store a different picture under the same key. Storing a
listing's photos therefore replaces the rows of the keys it stored and
removes the rows of every other key of that listing.

The thresholds of photo matching live here too (NFR-8).
"""
import json
import logging
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

import asyncpg

logger = logging.getLogger(__name__)

# FR-7.13: photo matching after the image task starts only once the
# white-canvas share has been set from the plans the backfill finds.
# Until then photos are hashed, and manage_photos.py compares and matches
# by hand.
PHOTO_MATCHING_ON = False

MAX_HASH_DISTANCE = 8           # FR-7.4: two photos match within 8 of 64 bits
MIN_PHOTO_PAIRS = 2             # FR-7.4: two listings match on 2 photo pairs
FREQUENT_HASH_DWELLINGS = 5     # FR-7.3: a hash in more dwellings is ignored
WHITE_CANVAS_SHARE = 0.50       # FR-7.13: from this share an image is white canvas
WIDE_CANDIDATE_METRES = 200     # FR-7.7: pins this far apart, same street

# (image_key, phash, white_ratio)
HashRow = Tuple[str, int, float]

_UPSERT_SQL = """
    INSERT INTO listing_image_hashes (listing_id, image_key, phash, white_ratio)
    SELECT $1, k, p, w FROM unnest($2::text[], $3::bigint[], $4::real[]) AS t(k, p, w)
    ON CONFLICT (listing_id, image_key) DO UPDATE
       SET phash = EXCLUDED.phash, white_ratio = EXCLUDED.white_ratio, created_at = now()
"""

_REMOVE_OTHERS_SQL = """
    DELETE FROM listing_image_hashes
    WHERE listing_id = $1 AND NOT (image_key = ANY($2::text[]))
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

# FR-7.2: each listing's stored image keys, from its latest snapshot that
# has any. $1 = listing IDs to limit to, or NULL for all.
STORED_IMAGES_SQL = """
    SELECT DISTINCT ON (listing_id) listing_id, minio_images
    FROM listing_snapshots
    WHERE minio_images IS NOT NULL
      AND ($1::text[] IS NULL OR listing_id = ANY($1::text[]))
    ORDER BY listing_id, created_at DESC
"""

HASHED_KEYS_SQL = """
    SELECT listing_id, array_agg(image_key) AS keys
    FROM listing_image_hashes
    WHERE $1::text[] IS NULL OR listing_id = ANY($1::text[])
    GROUP BY listing_id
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


def image_keys(minio_images) -> List[str]:
    """The keys in a snapshot's minio_images value: {"keys": [...]} as the
    image task writes it, or a bare list."""
    value = json.loads(minio_images) if isinstance(minio_images, str) else minio_images
    if isinstance(value, dict):
        value = value.get("keys")
    return [k for k in (value or []) if isinstance(k, str)]


async def store_hashes(conn: asyncpg.Connection, listing_id: str, rows: Sequence[HashRow]) -> Tuple[int, int]:
    """Replace the listing's hash rows with `rows`, in one transaction:
    the keys given are inserted or replaced, every other key of the
    listing is removed. Returns (stored, removed)."""
    keys = [r[0] for r in rows]
    async with conn.transaction():
        if rows:
            await conn.execute(_UPSERT_SQL, listing_id, keys, [r[1] for r in rows], [r[2] for r in rows])
        removed = await conn.execute(_REMOVE_OTHERS_SQL, listing_id, keys)
    return len(rows), int(removed.split()[-1])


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

    async def store(self, listing_id: str, rows: Sequence[HashRow]) -> Tuple[int, int]:
        async with self.pool.acquire() as conn:
            return await store_hashes(conn, listing_id, rows)

    async def hashes_for(self, listing_ids: Iterable[str]) -> Dict[str, List[Dict]]:
        async with self.pool.acquire() as conn:
            return await hashes_for(conn, listing_ids)

    async def stored_images(self, listing_ids: Optional[Sequence[str]] = None) -> Dict[str, List[str]]:
        """{listing_id: [image key, ...]} from each listing's latest snapshot
        with stored images."""
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(STORED_IMAGES_SQL, list(listing_ids) if listing_ids else None)
        return {r["listing_id"]: image_keys(r["minio_images"]) for r in rows}

    async def hashed_keys(self, listing_ids: Optional[Sequence[str]] = None) -> Dict[str, Set[str]]:
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(HASHED_KEYS_SQL, list(listing_ids) if listing_ids else None)
        return {r["listing_id"]: set(r["keys"]) for r in rows}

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
