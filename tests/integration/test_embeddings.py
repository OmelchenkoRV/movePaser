"""
Photo embeddings against the test database (FR-7.8, FR-7.9, FR-7.12): the
table of revision 038, the embedding task, its queueing from the image
task, the repository and manage_photos.py embed. The model is the tiny
one of tests/fixtures/embedding_model.py, run in child processes as in
production; MinIO is stood in for.
"""
from unittest.mock import AsyncMock

import asyncpg
import pytest

import manage_photos as cli
import utils.image_embedding as image_embedding
import workers.embedding_tasks as embedding_tasks
from db.config import DB_CONFIG
from db.repositories.embeddings import counts, listings_to_embed, to_embed, vectors_for
from db.repositories.photos import store_hashes
from tests.fixtures.embedding_model import build
from tests.fixtures.floorplans import encoded, plan
from tests.fixtures.photos import jpeg, photo
from utils.photo_fingerprint import fingerprint

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.asyncio]

IDS = [f"996000{n:02d}" for n in range(1, 6)]
MODEL = "dinov2_vits14"
OBJECTS = {}


@pytest.fixture
async def pool(tmp_path, monkeypatch):
    model = str(build(tmp_path / "tiny.onnx"))
    monkeypatch.setattr(image_embedding, "MODEL_PATH", model)
    monkeypatch.setenv("EMBEDDING_MODEL", model)                    # for the child processes
    monkeypatch.setattr(embedding_tasks, "read_photos",
                        lambda keys: ({k: OBJECTS[k] for k in keys if k in OBJECTS},
                                      [k for k in keys if k not in OBJECTS]))
    pool = await asyncpg.create_pool(**DB_CONFIG, min_size=1, max_size=3)
    try:
        yield pool
    finally:
        async with pool.acquire() as conn:
            await conn.execute("DELETE FROM listing_image_embeddings WHERE listing_id = ANY($1::text[])", IDS)
            await conn.execute("DELETE FROM listing_image_hashes WHERE listing_id = ANY($1::text[])", IDS)
            await conn.execute("DELETE FROM task_queue WHERE task_type = 'embedding' "
                               "AND task_payload->>'listing_id' = ANY($1::text[])", IDS)
        OBJECTS.clear()
        await pool.close()


async def _photos(pool, listing_id, images):
    """Store photos as the image task does: bytes in 'MinIO', fingerprints
    in listing_image_hashes."""
    rows = []
    for index, data in enumerate(images):
        key = f"properties/{listing_id}/{index}.jpg"
        OBJECTS[key] = data
        result = fingerprint(data) if data[:4] != b"junk" else None
        rows.append((key, result.phash if result else 1, result.white_ratio if result else 0.0))
    async with pool.acquire() as conn:
        await store_hashes(conn, listing_id, rows)
    return [key for key, _, _ in rows]


async def test_the_table_holds_one_384_dimension_vector_per_photo_and_model(pool):
    async with pool.acquire() as conn:
        kind = await conn.fetchval(
            """SELECT format_type(atttypid, atttypmod) FROM pg_attribute
               WHERE attrelid = 'listing_image_embeddings'::regclass AND attname = 'embedding'""")
        key = await conn.fetchval(
            """SELECT pg_get_constraintdef(oid) FROM pg_constraint
               WHERE conrelid = 'listing_image_embeddings'::regclass AND contype = 'p'""")
    assert kind == "vector(384)"
    assert key == "PRIMARY KEY (listing_id, image_key, model)"


async def test_fr78_the_task_embeds_a_listing_s_photos_but_not_its_white_canvas(pool):
    from workers.task_handlers import embedding_handler
    keys = await _photos(pool, IDS[0], [jpeg(photo(1)), jpeg(photo(2)), encoded(plan(colour=False))])  # a plan in the gallery

    result = await embedding_handler({"listing_id": IDS[0]})
    assert (result["status"], result["embedded"], result["not_images"], result["unread"]) == ("success", 2, 0, 0)
    async with pool.acquire() as conn:
        rows = await conn.fetch("""SELECT image_key, model, vector_norm(embedding) AS norm FROM listing_image_embeddings
                                   WHERE listing_id = $1 ORDER BY image_key""", IDS[0])
        assert [(r["image_key"], r["model"]) for r in rows] == [(keys[0], MODEL), (keys[1], MODEL)]
        assert all(r["norm"] == pytest.approx(1.0, abs=1e-5) for r in rows)
        assert await to_embed(conn, IDS[0], MODEL, 0.5) == []

    again = await embedding_handler({"listing_id": IDS[0]})                  # queued twice: embedded once
    assert again["embedded"] == 0


async def test_a_photo_that_is_no_image_or_cannot_be_read_is_left_out(pool):
    from workers.task_handlers import embedding_handler
    keys = await _photos(pool, IDS[1], [jpeg(photo(1)), b"junk, not a picture", jpeg(photo(3))])
    del OBJECTS[keys[2]]                                                     # gone from MinIO
    result = await embedding_handler({"listing_id": IDS[1]})
    assert (result["embedded"], result["not_images"], result["unread"]) == (1, 1, 1)


async def test_without_the_model_the_task_skips(pool, tmp_path, monkeypatch):
    from workers.task_handlers import embedding_handler
    monkeypatch.setattr(image_embedding, "MODEL_PATH", str(tmp_path / "missing.onnx"))
    await _photos(pool, IDS[2], [jpeg(photo(1))])
    assert await embedding_handler({"listing_id": IDS[2]}) == {
        "status": "skipped", "listing_id": IDS[2], "reason": "no_model"}


async def test_the_image_task_queues_the_embedding_task(pool, tmp_path, monkeypatch):
    from workers import task_handlers
    queued = await task_handlers._queue_embedding(IDS[3])
    async with pool.acquire() as conn:
        task = await conn.fetchrow("SELECT task_type, task_payload->>'listing_id' AS listing_id, status FROM task_queue "
                                   "WHERE id = $1", queued["task_id"])
    assert dict(task) == {"task_type": "embedding", "listing_id": IDS[3], "status": "pending"}

    monkeypatch.setattr(image_embedding, "MODEL_PATH", str(tmp_path / "missing.onnx"))
    assert await task_handlers._queue_embedding(IDS[3]) == {"skipped": "no_model"}


async def test_the_image_task_queues_it_only_when_photos_were_hashed(pool, monkeypatch):
    from workers import image_tasks, task_handlers
    queue = AsyncMock(return_value={"task_id": 1})
    monkeypatch.setattr(task_handlers, "_queue_embedding", queue)
    monkeypatch.setattr(task_handlers, "_match_photos_after_images", AsyncMock(return_value={}))
    monkeypatch.setattr(image_tasks, "download_property_images",
                        lambda listing_id, urls: {"images_saved": 2, "images_hashed": 2})
    assert (await task_handlers.image_handler({"listing_id": IDS[3], "image_urls": ["a", "b"]}))["embedding"] == {
        "task_id": 1}
    monkeypatch.setattr(image_tasks, "download_property_images",
                        lambda listing_id, urls: {"images_saved": 0, "images_hashed": 0})
    assert (await task_handlers.image_handler({"listing_id": IDS[3], "image_urls": []}))["embedding"] == {
        "skipped": "nothing_hashed"}
    assert queue.await_count == 1


async def test_the_repository_reads_vectors_and_counts(pool):
    from workers.task_handlers import embedding_handler
    await _photos(pool, IDS[0], [jpeg(photo(1)), jpeg(photo(1, (480, 360)))])      # one photo at two sizes
    await _photos(pool, IDS[1], [jpeg(photo(2))])
    async with pool.acquire() as conn:
        assert [x for x in await listings_to_embed(conn, MODEL, 0.5) if x[0] in IDS] == [(IDS[0], 2), (IDS[1], 1)]
    await embedding_handler({"listing_id": IDS[0]})
    async with pool.acquire() as conn:
        vectors = await vectors_for(conn, [IDS[0]], MODEL)
        assert [len(v) for _, v in vectors[IDS[0]]] == [384, 384]
        (_, a), (_, b) = vectors[IDS[0]]
        assert sum(x * y for x, y in zip(a, b)) > 0.99
        # cosine distance in the database agrees (FR-7.9)
        distance = await conn.fetchval(
            """SELECT a.embedding <=> b.embedding FROM listing_image_embeddings a, listing_image_embeddings b
               WHERE a.listing_id = $1 AND b.listing_id = $1 AND a.image_key < b.image_key""", IDS[0])
        assert distance < 0.01
        assert (await counts(conn, MODEL, 0.5))["waiting"] >= 1


async def test_embed_backfills_the_photos_the_task_has_not(pool, monkeypatch, capsys):
    await _photos(pool, IDS[0], [jpeg(photo(1)), jpeg(photo(2))])
    await _photos(pool, IDS[1], [jpeg(photo(3)), b"junk, not a picture"])
    monkeypatch.setattr(cli, "_minio", lambda: (None, "bucket"))
    monkeypatch.setattr(cli, "_read_object", lambda client, bucket, key: OBJECTS[key])
    monkeypatch.setattr(embedding_tasks, "CHILD_BATCH", 3)                  # a batch spans the two listings

    assert await cli.embed(pool, IDS[:2], None, dry_run=True) == 0
    assert "This run: 4 photo(s) of 2 listing(s)." in capsys.readouterr().out

    assert await cli.embed(pool, IDS[:2], None, dry_run=False) == 0
    assert "Embedded 3 photo(s); 1 were not images, 0 could not be read." in capsys.readouterr().out
    async with pool.acquire() as conn:
        assert len((await vectors_for(conn, IDS[:2], MODEL)).get(IDS[0], [])) == 2

    assert await cli.embed(pool, [IDS[0]], None, dry_run=False) == 0
    assert "Nothing to embed." in capsys.readouterr().out


async def test_fr720_new_vectors_run_photo_and_floorplan_matching_again(pool, monkeypatch):
    """The final check before a merge asks tier 2, so the listing is matched
    again once its photos have their vectors; not when nothing was new."""
    from workers import task_handlers
    photos_again = AsyncMock(return_value={"photo_matches": 0})
    plans_again = AsyncMock(return_value={"floorplan_matches": 1, "merged": 1})
    monkeypatch.setattr(task_handlers, "_match_photos_after_images", photos_again)
    monkeypatch.setattr(task_handlers, "_match_floorplans_after_plans", plans_again)
    await _photos(pool, IDS[4], [jpeg(photo(1)), jpeg(photo(2))])

    result = await task_handlers.embedding_handler({"listing_id": IDS[4]})
    assert result["embedded"] == 2
    assert (result["photo_matching"], result["floorplan_matching"]) == (
        {"photo_matches": 0}, {"floorplan_matches": 1, "merged": 1})
    photos_again.assert_awaited_once_with(IDS[4], None)
    plans_again.assert_awaited_once_with(IDS[4], None)

    again = await task_handlers.embedding_handler({"listing_id": IDS[4]})
    assert "floorplan_matching" not in again and plans_again.await_count == 1
