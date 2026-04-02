"""
Task handlers for PostgreSQL worker system

These functions replace Celery @app.task decorated functions.
Each handler is an async function that processes a specific task type.

Automatic Task Chaining:
- Scraper completes → Auto-triggers geocoding task
- Geocoding completes → Auto-triggers email notification task (24-hour window)

This ensures that after scraping, properties are automatically geocoded and
users receive email notifications about new listings without manual intervention.
"""
import asyncio
from typing import Dict, Any, Optional


async def scraper_handler(payload: Dict[str, Any], task_id: Optional[int] = None) -> Dict[str, Any]:
    """
    Handle scraper tasks

    Replaces: workers.scraper_tasks.run_scraper

    Args:
        payload: Task payload
            - auto_trigger_geocoding: If true, manually trigger geocoding (default: false when task_id provided)
        task_id: Optional task ID (used for task chains)

    Returns:
        Dict with status and message
    """
    print("[SCRAPER HANDLER] Starting Rightmove scraper...")

    try:
        # Import here to avoid circular dependencies
        from scraper.run_v2_pom import main as scraper_main

        # Run the POM scraper (crash-safe with hash-based change detection)
        await scraper_main()

        print("[SCRAPER HANDLER] ✓ Scraping completed successfully")

        # Auto-trigger geocoding ONLY if not part of a task chain
        auto_trigger = payload.get('auto_trigger_geocoding', task_id is None)

        if auto_trigger:
            from workers.task_queue import enqueue_task
            geocoding_task_id = await enqueue_task('geocoding', {'auto_trigger_email': True})
            print(f"[SCRAPER HANDLER] ✓ Triggered geocoding task #{geocoding_task_id}")

            return {
                'status': 'success',
                'message': 'Scraping completed, geocoding queued',
                'geocoding_task_id': geocoding_task_id
            }
        else:
            # Part of task chain - trigger next task via scheduler
            if task_id:
                from workers.scheduler import handle_task_completion
                await handle_task_completion(task_id)

            return {
                'status': 'success',
                'message': 'Scraping completed'
            }

    except Exception as e:
        print(f"[SCRAPER HANDLER] ✗ Scraping failed: {e}")
        import traceback
        traceback.print_exc()
        raise  # Re-raise for worker to handle retry logic


async def geocoding_handler(payload: Dict[str, Any], task_id: Optional[int] = None) -> Dict[str, Any]:
    """
    Handle geocoding tasks

    Replaces: workers.geocoding.reverse_geocode_missing_postcodes

    Args:
        payload: Task payload (currently empty dict for geocoding)
        task_id: Optional task ID (used for task chains)

    Returns:
        Dict with geocoded count and updated properties
    """
    print("[GEOCODING HANDLER] Starting reverse geocoding...")

    try:
        # Import geocoding function
        # Note: The original function is synchronous and uses asyncio.run()
        # We need to call it in a way that works with our async context

        async def _run_geocoding():
            """Wrapper to run the geocoding function"""
            from workers.geocoding import reverse_geocode_missing_postcodes

            # The function internally uses asyncio.run(), which might conflict
            # We'll need to refactor it or use run_in_executor

            # For now, try direct import of the async internal function
            # This requires accessing the internal _reverse_geocode function
            import asyncpg
            from db.config import DB_CONFIG

            conn = await asyncpg.connect(**DB_CONFIG)

            try:
                # Import the actual reverse geocoding logic
                # (This is a simplified version - in production you'd import the actual function)
                from workers import geocoding

                # Get the internal async function
                # Since reverse_geocode_missing_postcodes wraps an async function,
                # we can call it but need to handle the asyncio.run() issue

                # Temporary solution: Call the sync function in executor
                loop = asyncio.get_event_loop()
                result = await loop.run_in_executor(
                    None,
                    reverse_geocode_missing_postcodes
                )

                return result

            finally:
                await conn.close()

        result = await _run_geocoding()

        print(f"[GEOCODING HANDLER] ✓ Geocoding completed")

        # Auto-trigger email notification ONLY if not part of a task chain
        auto_trigger = payload.get('auto_trigger_email', task_id is None)

        if auto_trigger:
            from workers.task_queue import enqueue_task
            email_task_id = await enqueue_task('email', {'minutes': 1440}, priority=5)
            print(f"[GEOCODING HANDLER] ✓ Triggered email notification task #{email_task_id}")

            return {
                'status': 'success',
                'geocoded': result.get('geocoded', 0),
                'updated_addresses': result.get('updated_addresses', 0),
                'email_task_id': email_task_id
            }

        # Trigger next task in chain if exists
        if task_id:
            from workers.scheduler import handle_task_completion
            await handle_task_completion(task_id)

        return {
            'status': 'success',
            'geocoded': result.get('geocoded', 0),
            'updated_addresses': result.get('updated_addresses', 0)
        }

    except Exception as e:
        print(f"[GEOCODING HANDLER] ✗ Geocoding failed: {e}")
        import traceback
        traceback.print_exc()
        raise


async def email_handler(payload: Dict[str, Any], task_id: Optional[int] = None) -> Dict[str, Any]:
    """
    Handle email notification tasks

    Replaces: workers.email_tasks.send_new_snapshots_notification

    Args:
        payload: Task payload with 'minutes' key (time window for new properties)
        task_id: Optional task ID (used for task chains)

    Returns:
        Dict with status and recipients count
    """
    minutes = payload.get('minutes', 1440)  # Default 24 hours
    print(f"[EMAIL HANDLER] Sending email for properties from last {minutes} minutes...")

    try:
        # Import email function
        from workers.email_tasks import send_new_snapshots_notification

        # Call in executor since it's a synchronous Celery task
        loop = asyncio.get_event_loop()
        result = await loop.run_in_executor(
            None,
            lambda: send_new_snapshots_notification(minutes=minutes)
        )

        print(f"[EMAIL HANDLER] ✓ Email sent")

        # Trigger next task in chain if exists
        if task_id:
            from workers.scheduler import handle_task_completion
            await handle_task_completion(task_id)

        return {
            'status': 'success',
            'recipients': result.get('recipients', 0) if isinstance(result, dict) else 0
        }

    except Exception as e:
        print(f"[EMAIL HANDLER] ✗ Email failed: {e}")
        import traceback
        traceback.print_exc()
        raise


async def image_handler(payload: Dict[str, Any], task_id: Optional[int] = None) -> Dict[str, Any]:
    """
    Handle image download tasks

    Replaces: workers.image_tasks.download_property_images

    Args:
        payload: Task payload with 'property_id' and 'image_urls' keys
        task_id: Optional task ID (used for task chains)

    Returns:
        Dict with status and images saved count
    """
    property_id = payload.get('property_id')
    image_urls = payload.get('image_urls', [])

    print(f"[IMAGE HANDLER] Downloading {len(image_urls)} images for property {property_id}...")

    try:
        # Import image download function
        from workers.image_tasks import download_property_images

        # Call in executor since it's a synchronous Celery task
        loop = asyncio.get_event_loop()
        result = await loop.run_in_executor(
            None,
            lambda: download_property_images(property_id, image_urls)
        )

        print(f"[IMAGE HANDLER] ✓ Images downloaded")

        # Trigger next task in chain if exists
        if task_id:
            from workers.scheduler import handle_task_completion
            await handle_task_completion(task_id)

        return {
            'status': 'success',
            'property_id': property_id,
            'images_saved': result.get('images_saved', 0) if isinstance(result, dict) else 0
        }

    except Exception as e:
        print(f"[IMAGE HANDLER] ✗ Image download failed: {e}")
        import traceback
        traceback.print_exc()
        raise


# Export all handlers as a dict for easy registration
TASK_HANDLERS = {
    'scraper': scraper_handler,
    'geocoding': geocoding_handler,
    'email': email_handler,
    'image': image_handler,
}
