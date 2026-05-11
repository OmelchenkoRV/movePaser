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

        # Optional per-run property cap to prevent OOM kills in memory-constrained
        # environments. Set 'max_properties' in the task payload to limit how many
        # properties are scraped per invocation (e.g. 50). The remainder will be
        # picked up on the next run via the normal retry/recheck mechanism.
        max_properties = payload.get('max_properties')

        # Run the POM scraper (crash-safe with hash-based change detection)
        scrape_stats = await scraper_main(max_properties=max_properties)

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
                'geocoding_task_id': geocoding_task_id,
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
                **(scrape_stats or {})
            }

    except Exception as e:
        print(f"[SCRAPER HANDLER] ✗ Scraping failed: {e}")
        import traceback
        traceback.print_exc()
        raise  # Re-raise for worker to handle retry logic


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
    print("[GEOCODING HANDLER] Starting reverse geocoding...")

    try:
        # Import the underlying async function directly.
        # geocoding_run.reverse_geocode_missing_postcodes is a sync wrapper that
        # calls asyncio.run() internally - that raises
        # "asyncio.run() cannot be called from a running event loop" when invoked
        # from inside the PostgreSQL worker event loop.
        # Calling the async function from workers.geocoding directly avoids this.
        from workers.geocoding.geocoding import reverse_geocode_missing_postcodes

        result = await reverse_geocode_missing_postcodes()

        print(
            f"[GEOCODING HANDLER] ✓ Geocoding completed: "
            f"{result['successfully_geocoded']}/{result['total_processed']} addresses "
            f"({result['success_rate']:.1f}% success)"
        )

        # Auto-trigger email notification ONLY if not part of a task chain
        auto_trigger = payload.get('auto_trigger_email', task_id is None)

        if auto_trigger:
            from workers.task_queue import enqueue_task
            email_task_id = await enqueue_task('email', {'minutes': 1440}, priority=5)
            print(f"[GEOCODING HANDLER] ✓ Triggered email notification task #{email_task_id}")

            result['email_task_id'] = email_task_id

        # Trigger next task in chain if exists
        if task_id:
            from workers.scheduler import handle_task_completion
            await handle_task_completion(task_id)

        result['status'] = 'success'
        return result

    except Exception as e:
        print(f"[GEOCODING HANDLER] ✗ Geocoding failed: {e}")
        import traceback
        traceback.print_exc()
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
    print(f"[EMAIL HANDLER] Sending email for properties from last {minutes} minutes...")

    try:
        # Import email function from new email package
        from workers.email import send_new_snapshots_notification

        # Call in executor since it's a synchronous function
        loop = asyncio.get_event_loop()
        result = await loop.run_in_executor(
            None,
            lambda: send_new_snapshots_notification(minutes=minutes)
        )

        print("[EMAIL HANDLER] ✓ Email sent")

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

        print("[IMAGE HANDLER] ✓ Images downloaded")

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
