"""
Photo embeddings for tier 2 (FR-7.8, FR-7.9): listing_image_embeddings,
one 384-dimension unit vector per stored photo and model (Alembic 038),
made by the embedding task (workers/task_handlers.py). The photos are
those tier 1 hashed (listing_image_hashes), less white-canvas images
such as plans, maps and cards, which FR-7.13 leaves out of both tiers.
"""
from typing import Dict, List, Optional, Sequence, Tuple

import asyncpg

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
