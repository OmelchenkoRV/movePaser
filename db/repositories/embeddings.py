"""
Photo embeddings for tier 2 (FR-7.8, FR-7.9): listing_image_embeddings,
one 384-dimension unit vector per stored photo and model (Alembic 038),
made by the embedding task (workers/task_handlers.py). The photos are
those tier 1 hashed (listing_image_hashes), less white-canvas images
such as plans, maps and cards, which FR-7.13 leaves out of both tiers.
Two photos compare by the cosine similarity of their vectors, which
pgvector computes (similarities(), db/embedding_matching.py).
"""
from typing import Dict, List, Optional, Sequence, Set, Tuple

import asyncpg

# embedding.min_similarity (FR-7.10, FR-7.20): the cosine similarity the
# second pair of two listings' photos that tier 1 did not pair must reach
# for the photos of their rooms to agree, with plans whose rooms agree.
# Measured on 27 November 2026: of 13 one-house pairs tier 1 could not
# merge, 11 reached 0.85 (0.80 to 0.97); terraced neighbours sharing two
# aerial shots reached 0.72 on their other photos, and mirror-image
# semi-detached neighbours 0.90, which their plans hold back. Few
# different houses are labelled yet, so it stays a setting.
MIN_SIMILARITY = 0.85

# The photos of a listing still to embed with $2, the model: hashed,
# below the white-canvas share ($3), not embedded with it yet.
_TO_EMBED_SQL = """
    SELECT h.image_key FROM listing_image_hashes h
    WHERE h.listing_id = $1 AND h.white_ratio < $3
      AND NOT EXISTS (SELECT 1 FROM listing_image_embeddings e
                      WHERE e.listing_id = h.listing_id AND e.image_key = h.image_key AND e.model = $2)
    ORDER BY h.image_key
"""

# The listings with photos still to embed, those with the most first.
_LISTINGS_TO_EMBED_SQL = """
    SELECT h.listing_id, count(*) AS photos FROM listing_image_hashes h
    WHERE h.white_ratio < $2
      AND NOT EXISTS (SELECT 1 FROM listing_image_embeddings e
                      WHERE e.listing_id = h.listing_id AND e.image_key = h.image_key AND e.model = $1)
    GROUP BY h.listing_id
    ORDER BY count(*) DESC, h.listing_id
    LIMIT $3
"""


def vector_text(vector: Sequence[float]) -> str:
    """A vector as pgvector reads it: '[0.1,0.2,...]'."""
    return "[" + ",".join(repr(float(x)) for x in vector) + "]"


def parse_vector(text: str) -> List[float]:
    return [float(x) for x in text.strip("[]").split(",")] if text.strip("[]") else []


async def to_embed(conn: asyncpg.Connection, listing_id: str, model: str, white_share: float) -> List[str]:
    return [r["image_key"] for r in await conn.fetch(_TO_EMBED_SQL, listing_id, model, white_share)]


async def listings_to_embed(conn: asyncpg.Connection, model: str, white_share: float,
                            limit: Optional[int] = None) -> List[Tuple[str, int]]:
    """(listing_id, photos to embed) of the listings with any."""
    rows = await conn.fetch(_LISTINGS_TO_EMBED_SQL, model, white_share, limit)
    return [(r["listing_id"], r["photos"]) for r in rows]


async def record(conn: asyncpg.Connection, listing_id: str, model: str,
                 rows: Sequence[Tuple[str, Sequence[float]]]) -> int:
    """Store (image_key, vector) rows; a photo embedded before gets its new
    vector. Returns the rows written."""
    for key, vector in rows:
        await conn.execute(
            """INSERT INTO listing_image_embeddings (listing_id, image_key, model, embedding)
               VALUES ($1, $2, $3, $4::vector)
               ON CONFLICT (listing_id, image_key, model) DO UPDATE
                  SET embedding = EXCLUDED.embedding, created_at = now()""",
            listing_id, key, model, vector_text(vector),
        )
    return len(rows)


async def vectors_for(conn: asyncpg.Connection, listing_ids: Sequence[str],
                      model: str) -> Dict[str, List[Tuple[str, List[float]]]]:
    """{listing_id: [(image_key, vector), ...]} in key order."""
    rows = await conn.fetch(
        """SELECT listing_id, image_key, embedding::text AS embedding FROM listing_image_embeddings
           WHERE listing_id = ANY($1::text[]) AND model = $2 ORDER BY listing_id, image_key""",
        list(listing_ids), model,
    )
    result: Dict[str, List[Tuple[str, List[float]]]] = {}
    for r in rows:
        result.setdefault(r["listing_id"], []).append((r["image_key"], parse_vector(r["embedding"])))
    return result


# FR-7.9: every photo of $1 against every photo of each listing in $2, by
# the cosine similarity of their vectors under model $3, 1.00 for the same
# photo. pgvector's <=> is the cosine distance.
_SIMILARITIES_SQL = """
    SELECT b.listing_id, a.image_key AS key_a, b.image_key AS key_b,
           1 - (a.embedding <=> b.embedding) AS similarity
    FROM listing_image_embeddings a
    JOIN listing_image_embeddings b ON b.model = a.model AND b.listing_id = ANY($2::text[])
    WHERE a.listing_id = $1 AND a.model = $3
"""

# Pairs of listings with vectors under model $1 on both sides, in ID order:
# those known to be one house, because they are in one dwelling...
_SAME_HOUSE_PAIRS_SQL = """
    SELECT a.listing_id AS listing_id_a, b.listing_id AS listing_id_b
    FROM listings a
    JOIN listings b ON b.dwelling_id = a.dwelling_id AND b.listing_id > a.listing_id
    WHERE EXISTS (SELECT 1 FROM listing_image_embeddings e WHERE e.listing_id = a.listing_id AND e.model = $1)
      AND EXISTS (SELECT 1 FROM listing_image_embeddings e WHERE e.listing_id = b.listing_id AND e.model = $1)
    ORDER BY 1, 2
"""

# ...and those rejected or marked as neighbours by hand: different houses.
_MARKED_APART_SQL = """
    SELECT m.listing_id_a, m.listing_id_b, m.status
    FROM listing_matches m
    WHERE m.status <> 'active'
      AND EXISTS (SELECT 1 FROM listing_image_embeddings e WHERE e.listing_id = m.listing_id_a AND e.model = $1)
      AND EXISTS (SELECT 1 FROM listing_image_embeddings e WHERE e.listing_id = m.listing_id_b AND e.model = $1)
    ORDER BY 1, 2
"""


async def similarities(conn: asyncpg.Connection, listing_id: str, others: Sequence[str],
                       model: str) -> Dict[str, List[Tuple[str, str, float]]]:
    """{other listing: [(key, other key, similarity), ...]}: each photo of
    listing_id with a vector against each photo of the other listing."""
    result: Dict[str, List[Tuple[str, str, float]]] = {}
    if not others:
        return result
    for r in await conn.fetch(_SIMILARITIES_SQL, listing_id, list(others), model):
        result.setdefault(r["listing_id"], []).append((r["key_a"], r["key_b"], float(r["similarity"])))
    return result


async def embedded_keys(conn: asyncpg.Connection, listing_ids: Sequence[str], model: str) -> Dict[str, Set[str]]:
    """{listing_id: the keys of its photos with a vector under the model}."""
    rows = await conn.fetch(
        "SELECT listing_id, image_key FROM listing_image_embeddings WHERE listing_id = ANY($1::text[]) AND model = $2",
        list(listing_ids), model)
    result: Dict[str, Set[str]] = {}
    for r in rows:
        result.setdefault(r["listing_id"], set()).add(r["image_key"])
    return result


async def embedded_listings(conn: asyncpg.Connection, model: str) -> List[str]:
    """The listings with at least one photo embedded with the model."""
    rows = await conn.fetch(
        "SELECT DISTINCT listing_id FROM listing_image_embeddings WHERE model = $1 ORDER BY listing_id", model)
    return [r["listing_id"] for r in rows]


async def same_house_pairs(conn: asyncpg.Connection, model: str) -> List[Tuple[str, str]]:
    """Pairs of one dwelling's listings, each with vectors under the model."""
    return [(r["listing_id_a"], r["listing_id_b"]) for r in await conn.fetch(_SAME_HOUSE_PAIRS_SQL, model)]


async def marked_apart(conn: asyncpg.Connection, model: str) -> Dict[Tuple[str, str], str]:
    """{(listing, listing): 'rejected' or 'neighbour'} for pairs set apart
    by hand, each listing with vectors under the model."""
    return {(r["listing_id_a"], r["listing_id_b"]): r["status"] for r in await conn.fetch(_MARKED_APART_SQL, model)}


async def counts(conn: asyncpg.Connection, model: str, white_share: float) -> Dict[str, int]:
    """Photos embedded with the model, and photos still to embed."""
    row = await conn.fetchrow(
        """SELECT (SELECT count(*) FROM listing_image_embeddings WHERE model = $1) AS embedded,
                  (SELECT count(*) FROM listing_image_hashes h WHERE h.white_ratio < $2
                     AND NOT EXISTS (SELECT 1 FROM listing_image_embeddings e WHERE e.listing_id = h.listing_id
                                     AND e.image_key = h.image_key AND e.model = $1)) AS waiting""",
        model, white_share,
    )
    return {"embedded": row["embedded"], "waiting": row["waiting"]}
