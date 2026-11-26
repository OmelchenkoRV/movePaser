"""
pgvector in the database (NFR-12, #167): tier 2 photo matching stores one
384-dimension embedding per image and compares them by cosine similarity
(FR-7.9), so the test database, like production, must offer the vector
extension with HNSW indexes (pgvector 0.5.0 or later). CI runs its
PostgreSQL from the pgvector image for this.

Everything runs in a transaction that is rolled back, so the extension is
neither left behind nor dropped when a revision has created it.
"""
import math

import pytest

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.asyncio]

MIN_VERSION = (0, 5, 0)     # HNSW indexes


async def test_the_vector_extension_compares_384_dimension_embeddings(db_connection):
    conn = db_connection
    transaction = conn.transaction()
    await transaction.start()
    try:
        await conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
        version = await conn.fetchval("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
        assert tuple(int(x) for x in version.split(".")[:3]) >= MIN_VERSION, version

        # Cosine distance, as FR-7.9 compares: vectors 45° apart.
        distance = await conn.fetchval("SELECT '[1,0,0]'::vector <=> '[1,1,0]'::vector")
        assert distance == pytest.approx(1 - 1 / math.sqrt(2))

        await conn.execute("CREATE TEMP TABLE itest_embeddings (image_key text PRIMARY KEY, embedding vector(384))")
        await conn.execute("CREATE INDEX ON itest_embeddings USING hnsw (embedding vector_cosine_ops)")
        near, far = [1.0] + [0.0] * 383, [0.0, 1.0] + [0.0] * 382
        await conn.executemany(
            "INSERT INTO itest_embeddings VALUES ($1, $2::vector)",
            [("near", str(near)), ("far", str(far))],
        )
        nearest = await conn.fetchval(
            "SELECT image_key FROM itest_embeddings ORDER BY embedding <=> $1::vector LIMIT 1",
            str([0.9, 0.1] + [0.0] * 382),
        )
        assert nearest == "near"
    finally:
        await transaction.rollback()
