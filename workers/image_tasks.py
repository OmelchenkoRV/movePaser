"""
Image download and storage tasks for PostgreSQL worker system

Replaced Celery tasks with regular functions for PostgreSQL task queue.
"""
import asyncio
import io
import json
import logging

import asyncpg
import httpx
from db.config import DB_CONFIG
from workers.minio_config import get_minio_client, ensure_bucket_exists, MINIO_BUCKET


logger = logging.getLogger(__name__)


def download_property_images(property_id: str, image_urls: list):
    """
    Download images from source URLs and upload to MinIO

    Args:
        property_id: The property ID (e.g., "166323035")
        image_urls: List of image URLs to download

    Returns:
        dict with property_id and number of images saved
    """
    logger.info(
        "Processing images for property",
        extra={
            "property_id": property_id,
            "image_count": len(image_urls),
        },
    )

    # Ensure MinIO bucket exists
    ensure_bucket_exists()

    # Get MinIO client
    minio_client = get_minio_client()

    # Download and upload each image
    minio_keys = []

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
            object_key = f"properties/{property_id}/{idx}.{ext}"

            # Upload to MinIO
            minio_client.put_object(
                MINIO_BUCKET,
                object_key,
                io.BytesIO(image_data),
                length=len(image_data),
                content_type=content_type
            )

            minio_keys.append(object_key)
            logger.info(
                "Uploaded image to MinIO",
                extra={
                    "property_id": property_id,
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
                    "property_id": property_id,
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
                    "property_id": property_id,
                    "image_index": idx,
                    "url": url,
                },
                exc_info=True,
            )
            continue

    # If no images were successfully uploaded, raise exception
    if not minio_keys and image_urls:
        raise Exception(f"Failed to upload any images for property {property_id}")

    # Update database with MinIO keys
    asyncio.run(update_property_images_in_db(property_id, minio_keys))

    logger.info(
        "Image batch complete",
        extra={
            "property_id": property_id,
            "images_saved": len(minio_keys),
            "images_attempted": len(image_urls),
        },
    )

    return {
        "property_id": property_id,
        "images_saved": len(minio_keys),
        "images_attempted": len(image_urls),
        "minio_keys": minio_keys
    }


async def update_property_images_in_db(property_id: str, minio_keys: list):
    """
    Update the database with MinIO keys for a property

    Args:
        property_id: The property ID
        minio_keys: List of MinIO object keys
    """
    conn = None
    try:
        # Create database connection
        conn = await asyncpg.connect(
            host=DB_CONFIG.get('host', 'localhost'),
            port=DB_CONFIG.get('port', 5432),
            database=DB_CONFIG.get('database', 'rightmove_scraper'),
            user=DB_CONFIG.get('user', 'postgres'),
            password=DB_CONFIG.get('password', '12345')
        )

        # Prepare JSONB data
        # Convert dict to JSON string - asyncpg will store it in JSONB column
        images_data = json.dumps({
            "keys": minio_keys,
            "count": len(minio_keys)
        })

        # Update the most recent snapshot for this property via the
        # v_property_latest view (Alembic 014). The view encapsulates
        # the DISTINCT ON (property_id) ORDER BY created_at DESC shape,
        # so this site shares the single "latest snapshot per property"
        # contract with db/database.py and workers/freshness_audit.py
        # instead of re-spelling the same subquery.
        await conn.execute("""
            UPDATE properties
            SET minio_images = $1
            WHERE id = (
                SELECT id FROM v_property_latest WHERE property_id = $2
            )
        """, images_data, property_id)

        logger.info(
            "Updated property with MinIO keys",
            extra={
                "property_id": property_id,
                "minio_key_count": len(minio_keys),
            },
        )

    except Exception:
        # Re-raised so the outer scraper service surfaces the failure
        # via the audit feed (property_scrapes / processed_events).
        # logger.exception attaches the traceback automatically.
        logger.exception(
            "Failed to update database with MinIO keys",
            extra={
                "property_id": property_id,
                "minio_key_count": len(minio_keys),
            },
        )
        raise
    finally:
        if conn:
            await conn.close()
