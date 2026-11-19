"""
Image download and storage tasks for PostgreSQL worker system

Replaced Celery tasks with regular functions for PostgreSQL task queue.

Each stored photo is also fingerprinted from the same bytes (FR-7.1,
FR-7.13): a 64-bit perceptual hash and its share of near-white pixels,
kept in listing_image_hashes for photo matching. A photo that cannot be
fingerprinted is still stored; a failure to save the fingerprints never
fails the task.
"""
import asyncio
import io
import json
import logging

import asyncpg
import httpx
from db.config import DB_CONFIG
from db.repositories.photos import store_hashes
from workers.minio_config import get_minio_client, ensure_bucket_exists, MINIO_BUCKET


logger = logging.getLogger(__name__)


def download_property_images(listing_id: str, image_urls: list):
    """
    Download images from source URLs and upload to MinIO

    Args:
        listing_id: The property ID (e.g., "166323035")
        image_urls: List of image URLs to download

    Returns:
        dict with listing_id and number of images saved
    """
    logger.info(
        "Processing images for property",
        extra={
            "listing_id": listing_id,
            "image_count": len(image_urls),
        },
    )

    # Ensure MinIO bucket exists
    ensure_bucket_exists()

    # Get MinIO client
    minio_client = get_minio_client()

    # Download and upload each image
    minio_keys = []
    hash_rows = []      # (object_key, phash, white_ratio)

    for idx, url in enumerate(image_urls):
        try:
            # Download image
            with httpx.Client(timeout=30.0) as client:
                response = client.get(url)
                response.raise_for_status()
                image_data = response.content

            # Determine file extension
            if url.endswith('.png'):
                ext = 'png'
                content_type = 'image/png'
            elif url.endswith('.jpg') or url.endswith('.jpeg'):
                ext = 'jpg'
                content_type = 'image/jpeg'
            else:
                ext = 'jpg'  # Default to jpg
                content_type = 'image/jpeg'

            # Create object key
            object_key = f"properties/{listing_id}/{idx}.{ext}"

            # Upload to MinIO
            minio_client.put_object(
                MINIO_BUCKET,
                object_key,
                io.BytesIO(image_data),
                length=len(image_data),
                content_type=content_type
            )

            minio_keys.append(object_key)
            row = _fingerprint_row(listing_id, object_key, image_data)
            if row is not None:
                hash_rows.append(row)
            logger.info(
                "Uploaded image to MinIO",
                extra={
                    "listing_id": listing_id,
                    "object_key": object_key,
                    "bytes": len(image_data),
                },
            )

        except httpx.HTTPStatusError:
            # Continue with other images even if one fails. Warning
            # (not error) because the run as a whole can still succeed
            # if at least one upload lands.
            logger.warning(
                "HTTP error downloading image",
                extra={
                    "listing_id": listing_id,
                    "image_index": idx,
                    "url": url,
                },
                exc_info=True,
            )
            continue
        except Exception:
            logger.warning(
                "Error processing image",
                extra={
                    "listing_id": listing_id,
                    "image_index": idx,
                    "url": url,
                },
                exc_info=True,
            )
            continue

    # If no images were successfully uploaded, raise exception
    if not minio_keys and image_urls:
        raise Exception(f"Failed to upload any images for property {listing_id}")

    # Update database with MinIO keys, then the photos' fingerprints
    asyncio.run(_save_images(listing_id, minio_keys, hash_rows, attempted=len(image_urls)))

    logger.info(
        "Image batch complete",
        extra={
            "listing_id": listing_id,
            "images_saved": len(minio_keys),
            "images_attempted": len(image_urls),
        },
    )

    return {
        "listing_id": listing_id,
        "images_saved": len(minio_keys),
        "images_attempted": len(image_urls),
        "images_hashed": len(hash_rows),
        "minio_keys": minio_keys
    }


def _fingerprint_row(listing_id: str, object_key: str, image_data: bytes):
    """(object_key, phash, white_ratio) for photo matching, or None when
    the bytes cannot be read as an image."""
    try:
        from utils.photo_fingerprint import fingerprint
        result = fingerprint(image_data)
        return object_key, result.phash, result.white_ratio
    except Exception:
        logger.warning(
            "Could not fingerprint image; it is left out of photo matching",
            extra={"listing_id": listing_id, "object_key": object_key},
            exc_info=True,
        )
        return None


async def _save_images(listing_id: str, minio_keys: list, hash_rows: list, attempted: int = None):
    """Store the keys on the latest snapshot, then the photos' fingerprints
    (FR-7.1). The rows of keys stored now are replaced, since keys are
    positional and a key may now hold another picture; a key stored now
    that could not be fingerprinted loses its old row for that reason.
    The rows of the listing's other keys are kept: those objects stay in
    MinIO, from an earlier and larger gallery of the same house."""
    await update_property_images_in_db(listing_id, minio_keys, attempted)
    hashed = {row[0] for row in hash_rows}
    conn = None
    try:
        conn = await asyncpg.connect(**DB_CONFIG)
        stored, removed = await store_hashes(conn, listing_id, hash_rows,
                                             remove=[k for k in minio_keys if k not in hashed])
        logger.info(
            "Stored photo fingerprints",
            extra={"listing_id": listing_id, "hashes_stored": stored, "hashes_removed": removed},
        )
    except Exception:
        logger.warning(
            "Could not store photo fingerprints; photo matching skips this listing until its next image task",
            extra={"listing_id": listing_id},
            exc_info=True,
        )
    finally:
        if conn:
            await conn.close()


async def update_property_images_in_db(listing_id: str, minio_keys: list, attempted: int = None):
    """
    Update the database with MinIO keys for a property

    Args:
        listing_id: The property ID
        minio_keys: List of MinIO object keys
        attempted: How many photos the gallery had. The scraper fetches
            the photos again when the gallery it sees is larger (FR-7.1),
            and a photo that failed to download must not count as growth.
    """
    conn = None
    try:
        conn = await asyncpg.connect(**DB_CONFIG)

        # Prepare JSONB data
        # Convert dict to JSON string - asyncpg will store it in JSONB column
        value = {"keys": minio_keys, "count": len(minio_keys)}
        if attempted is not None:
            value["attempted"] = attempted
        images_data = json.dumps(value)

        # Update the most recent snapshot for this property via the
        # v_listing_latest view (Alembic 014). The view encapsulates
        # the DISTINCT ON (listing_id) ORDER BY created_at DESC shape,
        # so this site shares the single "latest snapshot per property"
        # contract with db/database.py and workers/freshness_audit.py
        # instead of re-spelling the same subquery.
        await conn.execute("""
            UPDATE listing_snapshots
            SET minio_images = $1
            WHERE id = (
                SELECT id FROM v_listing_latest WHERE listing_id = $2
            )
        """, images_data, listing_id)

        logger.info(
            "Updated property with MinIO keys",
            extra={
                "listing_id": listing_id,
                "minio_key_count": len(minio_keys),
            },
        )

    except Exception:
        # Re-raised so the outer scraper service surfaces the failure
        # via the audit feed (listing_scrapes / processed_events).
        # logger.exception attaches the traceback automatically.
        logger.exception(
            "Failed to update database with MinIO keys",
            extra={
                "listing_id": listing_id,
                "minio_key_count": len(minio_keys),
            },
        )
        raise
    finally:
        if conn:
            await conn.close()
