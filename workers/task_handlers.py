"""
Task handlers for PostgreSQL worker system

These functions replace Celery @app.task decorated functions.
Each handler is an async function that processes a specific task type.

Automatic Task Chaining:
- Scraper completes → Pushes changes to watched houses (workers/push),
  then auto-triggers geocoding task
- Geocoding completes → Auto-triggers email notification task (24-hour window)

This ensures that after scraping, properties are automatically geocoded and
users receive email notifications about new listings without manual intervention.
"""
import asyncio
import logging
from typing import Dict, Any, List, Optional

import asyncpg
from db.config import DB_CONFIG
from db.repositories.watchlist import DEACTIVATE_STALE_WATCHES_SQL, WATCH_INACTIVE_AFTER_DAYS


logger = logging.getLogger(__name__)


def _parse_listing_ids(value: Any) -> Optional[List[str]]:
    """The listing_ids of a targeted scrape (FR-2.9) as strings, or None for
    the daily scrape. An empty list is a targeted scrape of nothing, never
    a full run."""
    if value is None:
        return None
    if not isinstance(value, list):
        raise ValueError(f"listing_ids must be a list, got {type(value).__name__}")
    ids = []
    for item in value:
        text = str(item).strip()
        if isinstance(item, bool) or not text.isdigit():
            raise ValueError(f"listing_ids holds a value that is not a listing ID: {item!r}")
        ids.append(text)
    return list(dict.fromkeys(ids))


async def _push_after_scrape(task_id: Optional[int]) -> Dict[str, Any]:
    """Run the push step (workers/push) and swallow any error: the scrape
    has already succeeded, and unsent events wait for the next step."""
    try:
        from workers.push import run_push_step
        return await run_push_step()
    except Exception as e:
        logger.warning(
            "Push step failed; the scrape is not affected and the next push step retries",
            extra={"task_id": task_id, "error": f"{type(e).__name__}: {e}"},
            exc_info=True,
        )
        return {'error': f"{type(e).__name__}: {e}"}


async def scraper_handler(payload: Dict[str, Any], task_id: Optional[int] = None) -> Dict[str, Any]:
    """
    Handle scraper tasks

    Replaces: workers.scraper_tasks.run_scraper

    Args:
        payload: Task payload
            - auto_trigger_geocoding: If true, manually trigger geocoding (default: false when task_id provided)
            - listing_ids: Scrape exactly these listings and skip URL discovery
              (a targeted scrape, FR-2.9). A targeted scrape never triggers
              geocoding or a task chain (FR-2.10); its next step will be the
              push of phase 4.
        task_id: Optional task ID (used for task chains)

    Returns:
        Dict with status and message
    """
    listing_ids = _parse_listing_ids(payload.get('listing_ids'))
    targeted = listing_ids is not None
    logger.info(
        "Starting Rightmove scraper",
        extra={
            "task_id": task_id,
            "targeted": targeted,
            "listing_ids": ",".join(listing_ids) if targeted else None,
        },
    )

    try:
        # Import here to avoid circular dependencies
        from scraper.run_v2_pom import main as scraper_main

        # Optional per-run property cap to prevent OOM kills in memory-constrained
        # environments. Set 'max_properties' in the task payload to limit how many
        # properties are scraped per invocation (e.g. 50). The remainder will be
        # picked up on the next run via the normal retry/recheck mechanism.
        max_properties = payload.get('max_properties')

        # Run the POM scraper (crash-safe with hash-based change detection)
        scrape_stats = await scraper_main(max_properties=max_properties, listing_ids=listing_ids)

        logger.info(
            "Scraping completed successfully",
            extra={"task_id": task_id, "max_properties": max_properties, "targeted": targeted},
        )

        # FR-5.1: push every new change to a watched house, after every
        # scrape. A push failure never fails the scrape (FR-5.9).
        push_stats = await _push_after_scrape(task_id)

        if targeted:
            # FR-2.10: no geocoding and no chain after a targeted scrape.
            return {
                'status': 'success',
                'message': 'Targeted scrape completed',
                'targeted': True,
                'push': push_stats,
                **(scrape_stats or {})
            }

        # Auto-trigger geocoding ONLY if not part of a task chain
        auto_trigger = payload.get('auto_trigger_geocoding', task_id is None)

        if auto_trigger:
            from workers.task_queue import enqueue_task
            geocoding_task_id = await enqueue_task('geocoding', {'auto_trigger_email': True})
            logger.info(
                "Triggered geocoding task",
                extra={"task_id": task_id, "geocoding_task_id": geocoding_task_id},
            )

            return {
                'status': 'success',
                'message': 'Scraping completed, geocoding queued',
                'geocoding_task_id': geocoding_task_id,
                'push': push_stats,
                **(scrape_stats or {})
            }
        else:
            # Part of task chain - trigger next task via scheduler
            if task_id:
                from workers.scheduler import handle_task_completion
                await handle_task_completion(task_id)

            return {
                'status': 'success',
                'message': 'Scraping completed',
                'push': push_stats,
                **(scrape_stats or {})
            }

    except Exception:
        # logger.exception captures the traceback automatically and the
        # outer worker handler then sees the re-raised exception for
        # retry-count bookkeeping.
        logger.exception("Scraping failed", extra={"task_id": task_id})
        raise


async def geocoding_handler(payload: Dict[str, Any], task_id: Optional[int] = None) -> Dict[str, Any]:
    """
    Handle geocoding tasks

    Uses refactored geocoding module with clean architecture.
    Replaces: workers.geocoding.reverse_geocode_missing_postcodes

    Args:
        payload: Task payload (currently empty dict for geocoding)
        task_id: Optional task ID (used for task chains)

    Returns:
        Dict with statistics:
            - status: 'success'
            - total_processed: Number of addresses attempted
            - successfully_geocoded: Successfully updated addresses
            - api_failures: Failed API calls
            - database_errors: Database operation failures
            - duplicates_merged: Duplicate addresses merged
            - success_rate: Success percentage
    """
    logger.info("Starting reverse geocoding", extra={"task_id": task_id})

    try:
        # Import the underlying async function directly.
        # geocoding_run.reverse_geocode_missing_postcodes is a sync wrapper that
        # calls asyncio.run() internally - that raises
        # "asyncio.run() cannot be called from a running event loop" when invoked
        # from inside the PostgreSQL worker event loop.
        # Calling the async function from workers.geocoding directly avoids this.
        from workers.geocoding.geocoding import reverse_geocode_missing_postcodes

        result = await reverse_geocode_missing_postcodes()

        logger.info(
            "Geocoding completed",
            extra={
                "task_id": task_id,
                "successfully_geocoded": result["successfully_geocoded"],
                "total_processed": result["total_processed"],
                "success_rate": result["success_rate"],
            },
        )

        # Auto-trigger email notification ONLY if not part of a task chain
        auto_trigger = payload.get('auto_trigger_email', task_id is None)

        if auto_trigger:
            from workers.task_queue import enqueue_task
            email_task_id = await enqueue_task('email', {'minutes': 1440}, priority=5)
            logger.info(
                "Triggered email notification task",
                extra={"task_id": task_id, "email_task_id": email_task_id},
            )

            result['email_task_id'] = email_task_id

        # Trigger next task in chain if exists
        if task_id:
            from workers.scheduler import handle_task_completion
            await handle_task_completion(task_id)

        result['status'] = 'success'
        return result

    except Exception:
        logger.exception("Geocoding failed", extra={"task_id": task_id})
        raise


async def email_handler(payload: Dict[str, Any], task_id: Optional[int] = None) -> Dict[str, Any]:
    """
    Handle email notification tasks

    Uses: workers.email.send_new_snapshots_notification

    Args:
        payload: Task payload with 'minutes' key (time window for new properties)
        task_id: Optional task ID (used for task chains)

    Returns:
        Dict with status and recipients count
    """
    minutes = payload.get('minutes', 1440)  # Default 24 hours
    logger.info(
        "Sending email for new properties",
        extra={"task_id": task_id, "window_minutes": minutes},
    )

    try:
        # Import email function from new email package
        from workers.email import send_new_snapshots_notification

        # Call in executor since it's a synchronous function
        loop = asyncio.get_event_loop()
        result = await loop.run_in_executor(
            None,
            lambda: send_new_snapshots_notification(minutes=minutes)
        )

        if not isinstance(result, dict):
            result = {}

        if result.get('status') == 'error':
            raise RuntimeError(result.get('message', 'Email task failed'))

        # A failed recipient must fail the task so the queue's
        # retry/backoff machinery engages and error_message is recorded -
        # otherwise the job shows completed while sends silently failed.
        # The retry is idempotent: snapshots for successfully-notified
        # users are already marked, so only failed recipients are
        # re-attempted.
        failed = result.get('failed_recipients', 0)
        if failed:
            raise RuntimeError(
                f"SMTP send failed for {failed} of "
                f"{result.get('total_recipients', '?')} recipients"
            )

        recipients = result.get('recipients_sent', 0)
        logger.info(
            "Email sent",
            extra={"task_id": task_id, "recipients": recipients},
        )

        # Trigger next task in chain if exists
        if task_id:
            from workers.scheduler import handle_task_completion
            await handle_task_completion(task_id)

        return {
            'status': 'success',
            'recipients': recipients,
        }

    except Exception:
        logger.exception("Email failed", extra={"task_id": task_id, "window_minutes": minutes})
        raise


async def _match_photos_after_images(listing_id: str, task_id: Optional[int]) -> Dict[str, Any]:
    """FR-7.5: compare the listing's freshly stored photos with its
    candidates' (db/photo_matching.py), then run the push step when a
    match was stored, so a match with a watched house is pushed now rather
    than after the next scrape (AC-4). Never raises: the images are stored
    already, and the next image task of either listing compares again.
    Does nothing while PHOTO_MATCHING_ON (db/repositories/photos.py) is off."""
    from db.repositories.photos import PHOTO_MATCHING_ON
    if not PHOTO_MATCHING_ON:
        return {'skipped': 'photo_matching_off'}
    try:
        from db.photo_matching import match_photos
        pool = await asyncpg.create_pool(**DB_CONFIG, min_size=1, max_size=2)
        try:
            found = await match_photos(pool, listing_id)
        finally:
            await pool.close()
        stored = [m for m in found if m.stored]
        result: Dict[str, Any] = {
            'photo_matches': len(stored),
            'merged': sum(1 for m in stored if m.dwelling_id is not None),
        }
        if stored:
            result['push'] = await _push_after_scrape(task_id)
        return result
    except Exception as e:
        logger.warning(
            "Photo matching failed; the images are stored and the next image task compares again",
            extra={"task_id": task_id, "listing_id": listing_id, "error": f"{type(e).__name__}: {e}"},
            exc_info=True,
        )
        return {'error': f"{type(e).__name__}: {e}"}


async def _queue_embedding(listing_id: str) -> Dict[str, Any]:
    """FR-7.8: queue the embedding task for the listing's new photos, when
    the model is in place (the worker's image has it; a development
    machine may not). Never raises: the photos are stored, and
    manage_photos.py embed reaches any left out."""
    try:
        from utils.image_embedding import model_available
        if not model_available():
            return {'skipped': 'no_model'}
        from workers.task_queue import trigger_embedding
        return {'task_id': await trigger_embedding(listing_id)}
    except Exception as e:
        logger.warning("Could not queue the embedding task",
                       extra={"listing_id": listing_id, "error": f"{type(e).__name__}: {e}"}, exc_info=True)
        return {'error': f"{type(e).__name__}: {e}"}


async def embedding_handler(payload: Dict[str, Any], task_id: Optional[int] = None) -> Dict[str, Any]:
    """FR-7.8, FR-7.12, NFR-12: embed a listing's stored photos for tier 2
    and record them in listing_image_embeddings. Payload: listing_id. The
    photos are those tier 1 hashed, less white-canvas images (FR-7.13);
    photos embedded before are skipped, so a task queued twice embeds each
    once. The model runs in a child process (workers/embedding_tasks.py),
    never in this one, which also runs the browser. Skips, without
    failing, when the model file is missing; raises when the child fails,
    so the task is retried. With new vectors, photo and floorplan matching
    run again for the listing: the final check before a merge asks tier 2
    about the photos of rooms (FR-7.20, db/merge_check.py)."""
    listing_id = payload.get('listing_id')
    from utils.image_embedding import MODEL, model_available
    if not model_available():
        logger.warning("Embedding skipped: the model file is missing",
                       extra={"task_id": task_id, "listing_id": listing_id})
        return {'status': 'skipped', 'listing_id': listing_id, 'reason': 'no_model'}

    from db.repositories.app_settings import load_app_settings
    from db.repositories.embeddings import record, to_embed
    from workers.embedding_tasks import embed_images, read_photos

    conn = await asyncpg.connect(**DB_CONFIG)
    try:
        settings = await load_app_settings(conn)
        keys = await to_embed(conn, listing_id, MODEL, settings.white_canvas_share)
        photos: Dict[str, bytes] = {}
        missing: List[str] = []
        rows: List[Any] = []
        if keys:
            loop = asyncio.get_event_loop()
            photos, missing = await loop.run_in_executor(None, lambda: read_photos(keys))
            order = [key for key in keys if key in photos]
            vectors = await embed_images([photos[key] for key in order])
            rows = [(key, vector) for key, vector in zip(order, vectors) if vector is not None]
            await record(conn, listing_id, MODEL, rows)
    finally:
        await conn.close()

    if task_id:
        from workers.scheduler import handle_task_completion
        await handle_task_completion(task_id)

    result = {
        'status': 'success',
        'listing_id': listing_id,
        'embedded': len(rows),
        'not_images': len(photos) - len(rows),
        'unread': len(missing),
    }
    logger.info("Photos embedded", extra={"task_id": task_id, **result})
    if rows:
        result['photo_matching'] = await _match_photos_after_images(listing_id, task_id)
        result['floorplan_matching'] = await _match_floorplans_after_plans(listing_id, task_id)
    return result


async def image_handler(payload: Dict[str, Any], task_id: Optional[int] = None) -> Dict[str, Any]:
    """
    Handle image download tasks

    Replaces: workers.image_tasks.download_property_images

    After the images are stored, the listing's photos are matched against
    its candidates (FR-7.5); the result is under 'photos'. When any were
    hashed, the embedding task is queued for them (FR-7.8); its id is
    under 'embedding'.

    Args:
        payload: Task payload with 'listing_id' and 'image_urls' keys
        task_id: Optional task ID (used for task chains)

    Returns:
        Dict with status and images saved count
    """
    listing_id = payload.get('listing_id')
    image_urls = payload.get('image_urls', [])

    logger.info(
        "Downloading images for property",
        extra={
            "task_id": task_id,
            "listing_id": listing_id,
            "image_count": len(image_urls),
        },
    )

    try:
        # Import image download function
        from workers.image_tasks import download_property_images

        # Call in executor since it's a synchronous Celery task
        loop = asyncio.get_event_loop()
        result = await loop.run_in_executor(
            None,
            lambda: download_property_images(listing_id, image_urls)
        )

        images_saved = (
            result.get('images_saved', 0) if isinstance(result, dict) else 0
        )
        logger.info(
            "Images downloaded",
            extra={
                "task_id": task_id,
                "listing_id": listing_id,
                "images_saved": images_saved,
            },
        )

        photos = await _match_photos_after_images(listing_id, task_id)
        hashed = result.get('images_hashed', 0) if isinstance(result, dict) else 0
        embedding = await _queue_embedding(listing_id) if hashed else {'skipped': 'nothing_hashed'}

        # Trigger next task in chain if exists
        if task_id:
            from workers.scheduler import handle_task_completion
            await handle_task_completion(task_id)

        return {
            'status': 'success',
            'listing_id': listing_id,
            'images_saved': images_saved,
            'images_hashed': hashed,
            'photos': photos,
            'embedding': embedding,
        }

    except Exception:
        logger.exception(
            "Image download failed",
            extra={"task_id": task_id, "listing_id": listing_id},
        )
        raise


async def _match_floorplans_after_plans(listing_id: str, task_id: Optional[int]) -> Dict[str, Any]:
    """FR-7.17, FR-7.18: compare the listing's freshly stored floorplans
    with its candidates' (db/floorplan_matching.py), then run the push
    step when a match was stored, so a floorplan match with a watched house
    is pushed now. Never raises: the plans are stored already, and the next
    floorplan task of either listing compares again."""
    try:
        from db.floorplan_matching import match_floorplans
        pool = await asyncpg.create_pool(**DB_CONFIG, min_size=1, max_size=2)
        try:
            found = await match_floorplans(pool, listing_id)
        finally:
            await pool.close()
        stored = [m for m in found if m.stored]
        result: Dict[str, Any] = {'floorplan_matches': len(stored),
                                  'merged': sum(1 for m in stored if m.dwelling_id is not None)}
        if stored:
            result['push'] = await _push_after_scrape(task_id)
        return result
    except Exception as e:
        logger.warning(
            "Floorplan matching failed; the plans are stored and the next floorplan task compares again",
            extra={"task_id": task_id, "listing_id": listing_id, "error": f"{type(e).__name__}: {e}"},
            exc_info=True,
        )
        return {'error': f"{type(e).__name__}: {e}"}


async def floorplans_handler(payload: Dict[str, Any], task_id: Optional[int] = None) -> Dict[str, Any]:
    """FR-7.15: store a listing's floorplans in MinIO and record them in
    listing_floorplans, with their wall maps, floor areas and rooms
    (FR-7.16, FR-7.19, FR-7.21). Payload: listing_id and floorplan_urls. URLs whose
    plan is stored already are skipped, so a task queued twice stores each
    plan once. Raises when none of the new plans could be stored, so the
    task is retried. When a plan with a wall map was added, the listing's
    plans are matched against its candidates' (FR-7.17); the result is
    under 'matching'."""
    from db.repositories.floorplans import new_urls, record
    from utils.floorplans import StoredPlan
    from workers.floorplan_tasks import download_floorplans

    listing_id = payload.get('listing_id')
    urls = payload.get('floorplan_urls') or []
    conn = await asyncpg.connect(**DB_CONFIG)
    try:
        todo = await new_urls(conn, listing_id, urls)
        rows, failed, added = [], 0, 0
        if todo:
            loop = asyncio.get_event_loop()
            rows, failed = await loop.run_in_executor(None, lambda: download_floorplans(listing_id, todo))
            rows = [StoredPlan(*row) for row in rows]
            added = await record(conn, listing_id, rows)
    finally:
        await conn.close()

    logger.info(
        "Floorplans stored",
        extra={"task_id": task_id, "listing_id": listing_id, "floorplans_stored": added,
               "floor_areas_read": sum(1 for plan in rows if plan.area_sqft is not None),
               "rooms_read": sum(len(plan.rooms or []) for plan in rows),
               "floorplans_failed": failed, "already_stored": len(urls) - len(todo)},
    )
    if todo and not rows:
        raise RuntimeError(f"Could not store any of the {len(todo)} floorplans of listing {listing_id}")

    mapped = added and any(plan.walls is not None for plan in rows)
    matching = await _match_floorplans_after_plans(listing_id, task_id) if mapped else {'skipped': 'no_new_wall_map'}

    if task_id:
        from workers.scheduler import handle_task_completion
        await handle_task_completion(task_id)

    return {
        'status': 'success',
        'listing_id': listing_id,
        'floorplans_stored': added,
        'floor_areas_read': sum(1 for plan in rows if plan.area_sqft is not None),
        'rooms_read': sum(len(plan.rooms or []) for plan in rows),
        'floorplans_failed': failed,
        'already_stored': len(urls) - len(todo),
        'matching': matching,
    }


# ═══════════════════════════════════════════════════════════════
# Cleanup handler
# ═══════════════════════════════════════════════════════════════

# Retention windows per audit table. Edit these to change policy.
# Numbers are days unless otherwise noted.
RETENTION = {
    'task_queue_days': 7,
    'listing_scrapes_days': 90,
    'listing_scrapes_keep_per_listing': 5,
    'processed_events_days': 90,
    'user_notifications_days': 365,
    'email_batches_days': 90,
    # NFR-6: the same period as listing_scrapes. A purged row cannot bring
    # an old change back: the push step only looks at the last 7 days.
    'push_log_days': 90,
}

# Each cleanup step: (key in payload to toggle, label for logs, SQL, bind args).
#
# The SQL is parameterized via make_interval(days => $N) and explicit $N
# binds for the ROW_NUMBER threshold instead of the prior f-string
# interpolation. RETENTION values are trusted module constants today, so
# the old shape wasn't exploitable, but parameterization
#   (a) closes the same SQL-string-interpolation footgun we removed from
#       workers/postgres_worker.py and db/property_state_v2.py,
#   (b) lets asyncpg cache the prepared plan across runs, and
#   (c) keeps the cleanup SQL queryable from psql/DataGrip without
#       hand-substituting the constants.
#
# Keep one DELETE/UPDATE per step so a failure in one doesn't roll back the rest.
_CLEANUP_STEPS = [
    (
        'task_queue', 'task_queue (completed/failed)',
        """DELETE FROM task_queue
            WHERE status IN ('completed', 'failed')
              AND created_at < now() - make_interval(days => $1)""",
        (RETENTION['task_queue_days'],),
    ),
    (
        'expired_tasks', 'task_queue (expired)',
        """UPDATE task_queue
              SET status = 'failed',
                  error_message = 'Task expired (TTL exceeded)'
            WHERE status IN ('pending', 'claimed')
              AND expires_at IS NOT NULL
              AND expires_at < now()""",
        (),
    ),
    (
        'listing_scrapes', 'listing_scrapes',
        """DELETE FROM listing_scrapes
            WHERE id IN (
                SELECT id FROM (
                    SELECT id, scraped_at,
                           ROW_NUMBER() OVER (
                               PARTITION BY listing_id
                               ORDER BY scraped_at DESC
                           ) AS row_num
                    FROM listing_scrapes
                ) ranked
                WHERE scraped_at < now() - make_interval(days => $1)
                  AND row_num > $2
            )""",
        (
            RETENTION['listing_scrapes_days'],
            RETENTION['listing_scrapes_keep_per_listing'],
        ),
    ),
    (
        'processed_events', 'processed_events',
        """DELETE FROM processed_events
            WHERE processed_at < now() - make_interval(days => $1)""",
        (RETENTION['processed_events_days'],),
    ),
    (
        'user_notifications', 'user_notifications',
        """DELETE FROM user_notifications
            WHERE sent_at < now() - make_interval(days => $1)""",
        (RETENTION['user_notifications_days'],),
    ),
    (
        # FR-1.9: watches whose every listing has been off the market for
        # 90 days. The SQL lives in the watchlist repository (NFR-15).
        'stale_watches', 'watchlist (deactivate stale)',
        DEACTIVATE_STALE_WATCHES_SQL,
        (WATCH_INACTIVE_AFTER_DAYS,),
    ),
    (
        'push_log', 'push_log',
        """DELETE FROM push_log
            WHERE created_at < now() - make_interval(days => $1)""",
        (RETENTION['push_log_days'],),
    ),
    (
        # Heaviest grower: full HTML body per notification batch.
        # user_notifications.email_batch_id is ON DELETE SET NULL, so the
        # per-user audit row survives; only the HTML payload drops.
        'email_batches', 'email_batches',
        """DELETE FROM email_batches
            WHERE sent_at < now() - make_interval(days => $1)""",
        (RETENTION['email_batches_days'],),
    ),
]


async def _run_step(
    conn: asyncpg.Connection, label: str, sql: str, args: tuple,
) -> Dict[str, Any]:
    """Run one cleanup step in its own transaction. Returns affected-rows count."""
    try:
        async with conn.transaction():
            result = await conn.execute(sql, *args)
        # asyncpg returns command tags like "DELETE 42" / "UPDATE 5"
        affected = int(result.split()[-1]) if result and result.split()[-1].isdigit() else 0
        logger.info(
            "Cleanup step done",
            extra={"step": label, "affected_rows": affected},
        )
        return {'affected_rows': affected}
    except Exception as e:
        # Caught locally so a failed step doesn't block the rest. Still
        # log the traceback for diagnostics.
        logger.exception("Cleanup step failed", extra={"step": label})
        return {'error': str(e)}


async def cleanup_handler(payload: Dict[str, Any], task_id: Optional[int] = None) -> Dict[str, Any]:
    """
    Nightly database housekeeping.

    Walks the retention policy defined in RETENTION above, running each
    DELETE/UPDATE in its own transaction so one failing step doesn't
    block the rest.

    Args:
        payload: Optional toggles per step. Each key in _CLEANUP_STEPS may
                 be set to False to skip that step. Unspecified keys default
                 to True. Example: {'email_batches': False} skips just that.
        task_id: Optional task ID (used for task chains)

    Returns:
        Dict mapping step key to result ({'affected_rows': N} or {'error': '...'}).
    """
    logger.info("Starting nightly housekeeping", extra={"task_id": task_id})

    results: Dict[str, Any] = {}
    conn = await asyncpg.connect(**DB_CONFIG)
    try:
        for key, label, sql, args in _CLEANUP_STEPS:
            if not payload.get(key, True):
                logger.info(
                    "Cleanup step skipped via payload",
                    extra={"task_id": task_id, "step": label},
                )
                results[key] = {'skipped': True}
                continue
            results[key] = await _run_step(conn, label, sql, args)
    finally:
        await conn.close()

    # Trigger next task in chain if exists
    if task_id:
        from workers.scheduler import handle_task_completion
        await handle_task_completion(task_id)

    total_affected = sum(
        r.get('affected_rows', 0) for r in results.values() if isinstance(r, dict)
    )
    logger.info(
        "Nightly housekeeping done",
        extra={"task_id": task_id, "total_affected": total_affected},
    )

    return {
        'status': 'success',
        'total_affected': total_affected,
        'steps': results,
    }


# ═══════════════════════════════════════════════════════════════
# Freshness audit handler
# ═══════════════════════════════════════════════════════════════


async def freshness_audit_handler(
    payload: Dict[str, Any], task_id: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Run the lightweight freshness audit (workers/freshness_audit.py).

    Picks N oldest 'completed' properties, fetches each over plain HTTP,
    and re-queues for Phase 2 anything that shows a removal banner or
    price/status drift vs the latest snapshot. Closes the
    Phase-1-stopped-seeing-it gap that strands removed and sold-STC
    properties at their last-known-good snapshot forever.

    Args:
        payload: Optional knobs:
            - batch_size: int (default 250) — listings checked per run
            - concurrency: int (default 10) — in-flight HTTP requests cap
        task_id: Optional task ID (used for task chains)

    Returns:
        Dict with keys: status, checked, re_queued_removed,
        re_queued_drift, unchanged, errors, unreadable, agents_recorded,
        sizes_corrected, floorplans_queued.
    """
    batch_size = payload.get('batch_size', 250)
    concurrency = payload.get('concurrency', 10)
    logger.info(
        "Starting freshness audit",
        extra={
            "task_id": task_id,
            "batch_size": batch_size,
            "concurrency": concurrency,
        },
    )

    try:
        from workers.freshness_audit import run_freshness_audit
        stats = await run_freshness_audit(
            batch_size=batch_size, concurrency=concurrency,
        )

        logger.info(
            "Freshness audit complete",
            extra={
                "task_id": task_id,
                "re_queued": stats['re_queued_removed'] + stats['re_queued_drift'],
                "re_queued_removed": stats['re_queued_removed'],
                "re_queued_drift": stats['re_queued_drift'],
                "unchanged": stats['unchanged'],
                "errors": stats['errors'],
                "unreadable": stats.get('unreadable', 0),
                "agents_recorded": stats.get('agents_recorded', 0),
                "sizes_corrected": stats.get('sizes_corrected', 0),
                "floorplans_queued": stats.get('floorplans_queued', 0),
            },
        )

        # Trigger next task in chain if exists
        if task_id:
            from workers.scheduler import handle_task_completion
            await handle_task_completion(task_id)

        return {'status': 'success', **stats}

    except Exception:
        logger.exception("Freshness audit failed", extra={"task_id": task_id})
        raise


# ═══════════════════════════════════════════════════════════════
# Watchlist check handler
# ═══════════════════════════════════════════════════════════════


async def watchlist_check_handler(
    payload: Dict[str, Any], task_id: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Run one watchlist check (workers/watchlist.py, FR-2).

    The schedule row 'watchlist_check_15m' (Alembic 022) enqueues it every
    15 minutes, and the scheduler does not enqueue another while one is
    pending or claimed (FR-2.12). Outside the active hours, for 6 hours
    after Rightmove refused a check, inside the daily scrape's quiet
    window, while a scraper task is in flight or once today's request cap
    is spent, the run returns at once with the reason in `skipped`.

    Args:
        payload: Optional settings, see CheckSettings.from_payload().
        task_id: Optional task ID (used for task chains)

    Returns:
        Dict with keys: status, due, checked, re_queued_removed,
        re_queued_drift, revived, unchanged, errors, unreadable,
        agents_recorded, check_failing_alerts, backoff_alert,
        full_scrapes, targeted, scraper_task_id, skipped, stopped, push.
    """
    try:
        from workers.watchlist import CheckSettings, run_watchlist_check
        settings = CheckSettings.from_payload(payload)
        stats = await run_watchlist_check(settings)

        # Trigger next task in chain if exists
        if task_id:
            from workers.scheduler import handle_task_completion
            await handle_task_completion(task_id)

        return {'status': 'success', **stats}

    except Exception:
        logger.exception("Watchlist check failed", extra={"task_id": task_id})
        raise


# ═══════════════════════════════════════════════════════════════
# Sold prices update handler
# ═══════════════════════════════════════════════════════════════


async def sold_prices_update_handler(
    payload: Dict[str, Any], task_id: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Run the weekly sold-prices update (workers/sold_prices_update.py,
    FR-12.8): the month's Price Paid file, the new sales' coordinates and
    floor areas, the latest House Price Index, and the valuation's
    calibration from the backtest (FR-12.12).

    The schedule row 'sold_prices_update_weekly' (Alembic 052) enqueues it.

    Args:
        payload: Optional 'steps', a list of update, areas, hpi and
                 calibrate; all four by default.
        task_id: Optional task ID (used for task chains)

    Returns:
        Dict with keys: status, and one per step with its exit code or
        error and the lines it printed.
    """
    from workers.sold_prices_update import run_sold_prices_update
    logger.info("Starting sold prices update", extra={"task_id": task_id})
    results = await run_sold_prices_update(payload.get('steps'))

    if task_id:
        from workers.scheduler import handle_task_completion
        await handle_task_completion(task_id)

    failed = [name for name, r in results.items() if 'error' in r]
    logger.info("Sold prices update done", extra={"task_id": task_id, "failed_steps": ",".join(failed)})
    return {'status': 'partial' if failed else 'success', **results}


# Export all handlers as a dict for easy registration
TASK_HANDLERS = {
    'scraper': scraper_handler,
    'geocoding': geocoding_handler,
    'email': email_handler,
    'image': image_handler,
    'floorplans': floorplans_handler,
    'embedding': embedding_handler,
    'cleanup': cleanup_handler,
    'freshness_audit': freshness_audit_handler,
    'watchlist_check': watchlist_check_handler,
    'sold_prices_update': sold_prices_update_handler,
}
