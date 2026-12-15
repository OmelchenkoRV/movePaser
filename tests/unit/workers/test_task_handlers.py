"""
Unit tests for workers/task_handlers.py

All external dependencies are patched — no DB, no network, no filesystem.

Key invariants verified here (the class of bug that caused the production failure):
  - Every handler is a coroutine function (async def), so the worker can await it
  - geocoding_handler imports workers.geocoding.geocoding.reverse_geocode_missing_postcodes
    which IS async — not the sync wrapper in geocoding_run which calls asyncio.run()
  - No handler ever calls asyncio.run() itself (that would explode inside the worker loop)
"""
import asyncio
import inspect
import pytest
from unittest.mock import AsyncMock, MagicMock, patch, call

from workers.task_handlers import (
    scraper_handler,
    geocoding_handler,
    email_handler,
    image_handler,
    cleanup_handler,
    TASK_HANDLERS,
)

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _geocoding_stats(**overrides):
    base = {
        "total_processed": 10,
        "successfully_geocoded": 8,
        "api_failures": 1,
        "database_errors": 1,
        "duplicates_merged": 0,
        "success_rate": 80.0,
    }
    base.update(overrides)
    return base


# ---------------------------------------------------------------------------
# Sync / async boundary guards
# These are the tests that would have caught the production bug.
# ---------------------------------------------------------------------------

class TestHandlerSignatures:
    """Verify every handler is a proper coroutine so the worker can await it."""

    def test_scraper_handler_is_coroutine(self):
        assert inspect.iscoroutinefunction(scraper_handler)

    def test_geocoding_handler_is_coroutine(self):
        assert inspect.iscoroutinefunction(geocoding_handler)

    def test_email_handler_is_coroutine(self):
        assert inspect.iscoroutinefunction(email_handler)

    def test_image_handler_is_coroutine(self):
        assert inspect.iscoroutinefunction(image_handler)

    def test_cleanup_handler_is_coroutine(self):
        assert inspect.iscoroutinefunction(cleanup_handler)

    def test_all_task_handlers_dict_values_are_coroutines(self):
        for name, fn in TASK_HANDLERS.items():
            assert inspect.iscoroutinefunction(fn), (
                f"TASK_HANDLERS['{name}'] is not a coroutine — "
                "the worker cannot await it"
            )


class TestGeocodingImportContract:
    """
    Verify that geocoding_handler uses the *async* geocoding function,
    not the sync asyncio.run() wrapper in geocoding_run.

    This is the exact contract that was violated in production.
    """

    def test_geocoding_function_used_by_handler_is_async(self):
        from workers.geocoding.geocoding import reverse_geocode_missing_postcodes
        assert asyncio.iscoroutinefunction(reverse_geocode_missing_postcodes), (
            "workers.geocoding.geocoding.reverse_geocode_missing_postcodes must be async — "
            "geocoding_handler awaits it inside the worker event loop"
        )

    def test_geocoding_run_wrapper_is_sync(self):
        from workers.geocoding_run import reverse_geocode_missing_postcodes as sync_wrapper
        assert not asyncio.iscoroutinefunction(sync_wrapper), (
            "workers.geocoding_run.reverse_geocode_missing_postcodes must be sync — "
            "it is a CLI/Celery wrapper that calls asyncio.run() internally"
        )

    def test_geocoding_handler_does_not_import_from_geocoding_run(self):
        """
        Ensure geocoding_handler's module does not call asyncio.run().
        A handler running inside the worker event loop must never do so.
        """
        import ast, inspect, workers.task_handlers as mod
        source = inspect.getsource(mod)
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                # asyncio.run(...)
                if (
                    isinstance(node.func, ast.Attribute)
                    and node.func.attr == "run"
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "asyncio"
                ):
                    pytest.fail(
                        "task_handlers.py contains asyncio.run() — "
                        "this will raise RuntimeError inside the worker event loop"
                    )


# ---------------------------------------------------------------------------
# TASK_HANDLERS registry
# ---------------------------------------------------------------------------

class TestTaskHandlersRegistry:
    def test_all_expected_keys_present(self):
        assert set(TASK_HANDLERS.keys()) == {
            "scraper", "geocoding", "email", "image", "floorplans", "embedding", "cleanup",
            "freshness_audit", "watchlist_check", "sold_prices_update",
        }

    def test_scraper_key_points_to_scraper_handler(self):
        assert TASK_HANDLERS["scraper"] is scraper_handler

    def test_geocoding_key_points_to_geocoding_handler(self):
        assert TASK_HANDLERS["geocoding"] is geocoding_handler

    def test_email_key_points_to_email_handler(self):
        assert TASK_HANDLERS["email"] is email_handler

    def test_image_key_points_to_image_handler(self):
        assert TASK_HANDLERS["image"] is image_handler

    def test_cleanup_key_points_to_cleanup_handler(self):
        assert TASK_HANDLERS["cleanup"] is cleanup_handler


# ---------------------------------------------------------------------------
# cleanup_handler
# ---------------------------------------------------------------------------


class TestCleanupHandler:
    """Verify the cleanup handler walks every step, isolates failures, and
    honours per-step skip toggles in the payload."""

    async def test_runs_all_steps_by_default(self):
        # Each step's _run_step call sees the same conn; mock asyncpg.connect
        # to hand back a connection whose execute() always returns "DELETE 3".
        conn = AsyncMock()
        conn.execute = AsyncMock(return_value="DELETE 3")
        # transaction() is used as `async with conn.transaction():`
        tx = AsyncMock()
        tx.__aenter__ = AsyncMock(return_value=None)
        tx.__aexit__ = AsyncMock(return_value=None)
        conn.transaction = MagicMock(return_value=tx)
        conn.close = AsyncMock()

        with patch(
            "workers.task_handlers.asyncpg.connect",
            new_callable=AsyncMock, return_value=conn,
        ):
            result = await cleanup_handler({})

        assert result["status"] == "success"
        # Every step ran and credited 3 rows.
        from workers.task_handlers import _CLEANUP_STEPS
        # _CLEANUP_STEPS are now (key, label, sql, args) 4-tuples after the
        # SQL parameterization (make_interval(days => $N) replaced the
        # f-string intervals). Index by [0] instead of unpacking so this
        # test isn't sensitive to further tuple-shape changes.
        expected_keys = {step[0] for step in _CLEANUP_STEPS}
        assert set(result["steps"].keys()) == expected_keys
        assert result["total_affected"] == 3 * len(expected_keys)
        conn.close.assert_awaited_once()

    async def test_skips_step_when_payload_disables_it(self):
        conn = AsyncMock()
        conn.execute = AsyncMock(return_value="DELETE 1")
        tx = AsyncMock()
        tx.__aenter__ = AsyncMock(return_value=None)
        tx.__aexit__ = AsyncMock(return_value=None)
        conn.transaction = MagicMock(return_value=tx)
        conn.close = AsyncMock()

        with patch(
            "workers.task_handlers.asyncpg.connect",
            new_callable=AsyncMock, return_value=conn,
        ):
            result = await cleanup_handler({"email_batches": False})

        assert result["steps"]["email_batches"] == {"skipped": True}
        # Other steps still recorded affected_rows.
        assert result["steps"]["task_queue"] == {"affected_rows": 1}

    async def test_one_failing_step_does_not_abort_the_rest(self):
        """A step's transaction failure must be caught and surfaced as
        {'error': ...}, then the loop continues. This is the whole point of
        running each step in its own transaction."""
        conn = AsyncMock()
        call_count = {"n": 0}

        async def execute_side_effect(sql, *args):
            # *args accepts the bind parameters that _run_step now passes
            # alongside the SQL (make_interval days value, etc.) after the
            # cleanup-SQL parameterization. Steps with no binds pass none.
            call_count["n"] += 1
            if call_count["n"] == 1:
                raise asyncio.TimeoutError("simulated DB hiccup")
            return "DELETE 2"

        conn.execute = AsyncMock(side_effect=execute_side_effect)
        tx = AsyncMock()
        tx.__aenter__ = AsyncMock(return_value=None)
        tx.__aexit__ = AsyncMock(return_value=None)
        conn.transaction = MagicMock(return_value=tx)
        conn.close = AsyncMock()

        with patch(
            "workers.task_handlers.asyncpg.connect",
            new_callable=AsyncMock, return_value=conn,
        ):
            result = await cleanup_handler({})

        # First step recorded the error, subsequent steps ran normally.
        steps_with_errors = [k for k, v in result["steps"].items() if "error" in v]
        assert len(steps_with_errors) == 1
        steps_succeeded = [k for k, v in result["steps"].items() if v.get("affected_rows") == 2]
        from workers.task_handlers import _CLEANUP_STEPS
        assert len(steps_succeeded) == len(_CLEANUP_STEPS) - 1
        assert result["status"] == "success"


# ---------------------------------------------------------------------------
# scraper_handler
# ---------------------------------------------------------------------------

def _scrape_stats(**overrides):
    base = {
        "inserted": 5,
        "skipped": 1,
        "errors": 0,
        "no_change": 14,
        "total_checked": 20,
    }
    base.update(overrides)
    return base


class TestScraperHandler:
    async def test_returns_success_status(self):
        with patch("scraper.run_v2_pom.main", new_callable=AsyncMock, return_value=_scrape_stats()), \
             patch("workers.task_queue.enqueue_task", new_callable=AsyncMock, return_value=99):
            result = await scraper_handler({"auto_trigger_geocoding": True})
        assert result["status"] == "success"

    async def test_result_includes_scrape_stats(self):
        stats = _scrape_stats(inserted=3, no_change=17)
        with patch("scraper.run_v2_pom.main", new_callable=AsyncMock, return_value=stats), \
             patch("workers.task_queue.enqueue_task", new_callable=AsyncMock, return_value=99):
            result = await scraper_handler({"auto_trigger_geocoding": True})
        assert result["inserted"] == 3
        assert result["no_change"] == 17
        assert result["total_checked"] == 20

    async def test_auto_triggers_geocoding_when_flag_set(self):
        with patch("scraper.run_v2_pom.main", new_callable=AsyncMock, return_value=_scrape_stats()), \
             patch("workers.task_queue.enqueue_task", new_callable=AsyncMock, return_value=7) as mock_enqueue:
            result = await scraper_handler({"auto_trigger_geocoding": True})

        mock_enqueue.assert_awaited_once_with("geocoding", {"auto_trigger_email": True})
        assert result["geocoding_task_id"] == 7

    async def test_no_geocoding_trigger_when_flag_false_and_no_task_id(self):
        with patch("scraper.run_v2_pom.main", new_callable=AsyncMock, return_value=_scrape_stats()), \
             patch("workers.task_queue.enqueue_task", new_callable=AsyncMock) as mock_enqueue:
            result = await scraper_handler({"auto_trigger_geocoding": False})

        mock_enqueue.assert_not_awaited()
        assert result["status"] == "success"

    async def test_calls_task_chain_completion_when_task_id_given(self):
        with patch("scraper.run_v2_pom.main", new_callable=AsyncMock, return_value=_scrape_stats()), \
             patch("workers.scheduler.handle_task_completion", new_callable=AsyncMock) as mock_chain:
            await scraper_handler({"auto_trigger_geocoding": False}, task_id=42)

        mock_chain.assert_awaited_once_with(42)

    async def test_propagates_scraper_exception(self):
        with patch("scraper.run_v2_pom.main", new_callable=AsyncMock,
                   side_effect=RuntimeError("browser crashed")):
            with pytest.raises(RuntimeError, match="browser crashed"):
                await scraper_handler({})

    async def test_default_payload_triggers_geocoding_without_task_id(self):
        """When no task_id is given, auto_trigger defaults to True."""
        with patch("scraper.run_v2_pom.main", new_callable=AsyncMock, return_value=_scrape_stats()), \
             patch("workers.task_queue.enqueue_task", new_callable=AsyncMock, return_value=1) as mock_enqueue:
            await scraper_handler({})

        mock_enqueue.assert_awaited_once()

    async def test_handles_none_scrape_stats_gracefully(self):
        """main() returning None (e.g. early return on no search URLs) must not crash."""
        with patch("scraper.run_v2_pom.main", new_callable=AsyncMock, return_value=None), \
             patch("workers.task_queue.enqueue_task", new_callable=AsyncMock, return_value=1):
            result = await scraper_handler({"auto_trigger_geocoding": True})
        assert result["status"] == "success"


# ---------------------------------------------------------------------------
# geocoding_handler
# ---------------------------------------------------------------------------

class TestGeocodingHandler:
    async def test_returns_success_status(self):
        stats = _geocoding_stats()
        with patch("workers.geocoding.geocoding.reverse_geocode_missing_postcodes",
                   new_callable=AsyncMock, return_value=stats):
            result = await geocoding_handler({})

        assert result["status"] == "success"

    async def test_returns_full_stats_dict(self):
        stats = _geocoding_stats()
        with patch("workers.geocoding.geocoding.reverse_geocode_missing_postcodes",
                   new_callable=AsyncMock, return_value=stats):
            result = await geocoding_handler({})

        for key in ("total_processed", "successfully_geocoded", "api_failures",
                    "database_errors", "duplicates_merged", "success_rate"):
            assert key in result

    async def test_auto_triggers_email_when_flag_set(self):
        stats = _geocoding_stats()
        with patch("workers.geocoding.geocoding.reverse_geocode_missing_postcodes",
                   new_callable=AsyncMock, return_value=stats), \
             patch("workers.task_queue.enqueue_task",
                   new_callable=AsyncMock, return_value=55) as mock_enqueue:
            result = await geocoding_handler({"auto_trigger_email": True})

        mock_enqueue.assert_awaited_once_with("email", {"minutes": 1440}, priority=5)
        assert result["email_task_id"] == 55

    async def test_no_email_trigger_when_flag_false(self):
        stats = _geocoding_stats()
        with patch("workers.geocoding.geocoding.reverse_geocode_missing_postcodes",
                   new_callable=AsyncMock, return_value=stats), \
             patch("workers.task_queue.enqueue_task",
                   new_callable=AsyncMock) as mock_enqueue:
            await geocoding_handler({"auto_trigger_email": False})

        mock_enqueue.assert_not_awaited()

    async def test_calls_task_chain_completion_when_task_id_given(self):
        stats = _geocoding_stats()
        with patch("workers.geocoding.geocoding.reverse_geocode_missing_postcodes",
                   new_callable=AsyncMock, return_value=stats), \
             patch("workers.scheduler.handle_task_completion",
                   new_callable=AsyncMock) as mock_chain:
            await geocoding_handler({"auto_trigger_email": False}, task_id=10)

        mock_chain.assert_awaited_once_with(10)

    async def test_propagates_geocoding_exception(self):
        with patch("workers.geocoding.geocoding.reverse_geocode_missing_postcodes",
                   new_callable=AsyncMock, side_effect=ConnectionError("db down")):
            with pytest.raises(ConnectionError, match="db down"):
                await geocoding_handler({})

    async def test_default_payload_triggers_email_without_task_id(self):
        """When no task_id, auto_trigger_email defaults to True."""
        stats = _geocoding_stats()
        with patch("workers.geocoding.geocoding.reverse_geocode_missing_postcodes",
                   new_callable=AsyncMock, return_value=stats), \
             patch("workers.task_queue.enqueue_task",
                   new_callable=AsyncMock, return_value=1) as mock_enqueue:
            await geocoding_handler({})

        mock_enqueue.assert_awaited_once()

    async def test_does_not_trigger_email_when_part_of_chain(self):
        """task_id present + no explicit auto_trigger_email → no email enqueue."""
        stats = _geocoding_stats()
        with patch("workers.geocoding.geocoding.reverse_geocode_missing_postcodes",
                   new_callable=AsyncMock, return_value=stats), \
             patch("workers.task_queue.enqueue_task",
                   new_callable=AsyncMock) as mock_enqueue, \
             patch("workers.scheduler.handle_task_completion",
                   new_callable=AsyncMock):
            await geocoding_handler({}, task_id=5)

        mock_enqueue.assert_not_awaited()


# ---------------------------------------------------------------------------
# email_handler
# ---------------------------------------------------------------------------

class TestEmailHandler:
    async def test_returns_success_status(self):
        with patch("workers.email.send_new_snapshots_notification",
                   return_value={"recipients": 3}):
            result = await email_handler({"minutes": 60})

        assert result["status"] == "success"

    async def test_returns_recipients_count(self):
        # 'recipients_sent' is the key NotificationStats.to_dict() emits;
        # the handler used to read a nonexistent 'recipients' key and
        # always reported 0.
        with patch("workers.email.send_new_snapshots_notification",
                   return_value={"recipients_sent": 5}):
            result = await email_handler({"minutes": 60})

        assert result["recipients"] == 5

    async def test_default_minutes_is_1440(self):
        with patch("workers.email.send_new_snapshots_notification",
                   return_value={}) as mock_send:
            await email_handler({})

        # minutes=1440 is passed to send_new_snapshots_notification
        args, kwargs = mock_send.call_args
        assert kwargs.get("minutes") == 1440 or (args and args[0] == 1440)

    async def test_custom_minutes_forwarded(self):
        with patch("workers.email.send_new_snapshots_notification",
                   return_value={}) as mock_send:
            await email_handler({"minutes": 360})

        _, kwargs = mock_send.call_args
        assert kwargs.get("minutes") == 360

    async def test_recipients_zero_when_result_not_dict(self):
        with patch("workers.email.send_new_snapshots_notification", return_value=None):
            result = await email_handler({})

        assert result["recipients"] == 0

    async def test_calls_task_chain_completion_when_task_id_given(self):
        with patch("workers.email.send_new_snapshots_notification", return_value={}), \
             patch("workers.scheduler.handle_task_completion",
                   new_callable=AsyncMock) as mock_chain:
            await email_handler({}, task_id=20)

        mock_chain.assert_awaited_once_with(20)

    async def test_propagates_email_exception(self):
        with patch("workers.email.send_new_snapshots_notification",
                   side_effect=RuntimeError("smtp failed")):
            with pytest.raises(RuntimeError, match="smtp failed"):
                await email_handler({})

    async def test_failed_recipients_fail_the_task(self):
        """A run with failed sends must raise so the task queue retries
        and records error_message - not complete silently"""
        with patch("workers.email.send_new_snapshots_notification",
                   return_value={
                       "status": "partial_failure",
                       "recipients_sent": 1,
                       "total_recipients": 2,
                       "failed_recipients": 1,
                   }):
            with pytest.raises(RuntimeError, match="1 of 2 recipients"):
                await email_handler({})

    async def test_failed_recipients_skip_chain_completion(self):
        with patch("workers.email.send_new_snapshots_notification",
                   return_value={"failed_recipients": 2, "total_recipients": 2}), \
             patch("workers.scheduler.handle_task_completion",
                   new_callable=AsyncMock) as mock_chain:
            with pytest.raises(RuntimeError):
                await email_handler({}, task_id=20)

        mock_chain.assert_not_awaited()

    async def test_error_status_fails_the_task(self):
        """SMTP-not-configured returns status='error' - must raise, not
        complete the task"""
        with patch("workers.email.send_new_snapshots_notification",
                   return_value={"status": "error",
                                 "message": "SMTP service not configured"}):
            with pytest.raises(RuntimeError, match="not configured"):
                await email_handler({})


# ---------------------------------------------------------------------------
# image_handler
# ---------------------------------------------------------------------------

class TestImageHandler:
    @pytest.fixture(autouse=True)
    def no_photo_matching(self):
        with patch("workers.task_handlers._match_photos_after_images",
                   new_callable=AsyncMock, return_value={"photo_matches": 0, "merged": 0}) as matching:
            self.matching = matching
            yield

    async def test_fr75_photo_matching_runs_after_the_images_are_stored(self):
        with patch("workers.image_tasks.download_property_images",
                   return_value={"images_saved": 3, "images_hashed": 2}):
            result = await image_handler({"listing_id": "abc", "image_urls": ["u1", "u2", "u3"]}, task_id=5)

        self.matching.assert_awaited_once_with("abc", 5)
        assert result["images_hashed"] == 2 and result["photos"] == {"photo_matches": 0, "merged": 0}

    async def test_returns_success_status(self):
        with patch("workers.image_tasks.download_property_images",
                   return_value={"images_saved": 3}):
            result = await image_handler({"listing_id": "abc", "image_urls": ["u1", "u2"]})

        assert result["status"] == "success"

    async def test_returns_listing_id(self):
        with patch("workers.image_tasks.download_property_images",
                   return_value={"images_saved": 2}):
            result = await image_handler({"listing_id": "prop_42", "image_urls": []})

        assert result["listing_id"] == "prop_42"

    async def test_returns_images_saved_count(self):
        with patch("workers.image_tasks.download_property_images",
                   return_value={"images_saved": 7}):
            result = await image_handler({"listing_id": "x", "image_urls": ["a"] * 7})

        assert result["images_saved"] == 7

    async def test_images_saved_zero_when_result_not_dict(self):
        with patch("workers.image_tasks.download_property_images", return_value=None):
            result = await image_handler({"listing_id": "x", "image_urls": []})

        assert result["images_saved"] == 0

    async def test_calls_task_chain_completion_when_task_id_given(self):
        with patch("workers.image_tasks.download_property_images", return_value={}), \
             patch("workers.scheduler.handle_task_completion",
                   new_callable=AsyncMock) as mock_chain:
            await image_handler({"listing_id": "x", "image_urls": []}, task_id=99)

        mock_chain.assert_awaited_once_with(99)

    async def test_propagates_image_download_exception(self):
        with patch("workers.image_tasks.download_property_images",
                   side_effect=IOError("minio unreachable")):
            with pytest.raises(IOError, match="minio unreachable"):
                await image_handler({"listing_id": "x", "image_urls": ["u"]})

    async def test_empty_image_urls_handled(self):
        with patch("workers.image_tasks.download_property_images",
                   return_value={"images_saved": 0}):
            result = await image_handler({"listing_id": "x", "image_urls": []})

        assert result["status"] == "success"
        assert result["images_saved"] == 0


def test_nfr6_push_log_is_purged_after_90_days():
    from workers.task_handlers import RETENTION, _CLEANUP_STEPS
    step = next(s for s in _CLEANUP_STEPS if s[0] == "push_log")
    assert RETENTION["push_log_days"] == 90
    assert "DELETE FROM push_log" in step[2] and step[3] == (90,)


# ---------------------------------------------------------------------------
# Photo matching after the image task (FR-7.5)
# ---------------------------------------------------------------------------


class TestPhotoMatchingAfterImages:
    @pytest.fixture
    def pool(self):
        pool = MagicMock()
        pool.close = AsyncMock()
        with patch("workers.task_handlers.asyncpg.create_pool", new_callable=AsyncMock, return_value=pool), \
             patch("db.repositories.photos.PHOTO_MATCHING_ON", True):
            yield pool

    async def test_the_switch_turns_it_off(self):
        from workers.task_handlers import _match_photos_after_images
        with patch("db.repositories.photos.PHOTO_MATCHING_ON", False), \
             patch("db.photo_matching.match_photos", new_callable=AsyncMock) as matching:
            assert await _match_photos_after_images("100", None) == {"skipped": "photo_matching_off"}
        matching.assert_not_awaited()

    async def test_a_stored_match_is_pushed(self, pool):
        from types import SimpleNamespace
        from workers.task_handlers import _match_photos_after_images
        found = [SimpleNamespace(stored=True, dwelling_id=7), SimpleNamespace(stored=False, dwelling_id=None)]
        with patch("db.photo_matching.match_photos", new_callable=AsyncMock, return_value=found) as matching, \
             patch("workers.task_handlers._push_after_scrape", new_callable=AsyncMock,
                   return_value={"sent": 1}) as push:
            result = await _match_photos_after_images("100", 9)

        matching.assert_awaited_once_with(pool, "100")
        push.assert_awaited_once_with(9)
        assert result == {"photo_matches": 1, "merged": 1, "push": {"sent": 1}}
        pool.close.assert_awaited_once()

    async def test_no_match_no_push(self, pool):
        from workers.task_handlers import _match_photos_after_images
        with patch("db.photo_matching.match_photos", new_callable=AsyncMock, return_value=[]), \
             patch("workers.task_handlers._push_after_scrape", new_callable=AsyncMock) as push:
            result = await _match_photos_after_images("100", None)
        push.assert_not_awaited()
        assert result == {"photo_matches": 0, "merged": 0}

    async def test_a_failure_never_fails_the_image_task(self, pool, caplog):
        from workers.task_handlers import _match_photos_after_images
        with patch("db.photo_matching.match_photos", new_callable=AsyncMock, side_effect=RuntimeError("db down")):
            result = await _match_photos_after_images("100", None)
        assert result == {"error": "RuntimeError: db down"}
        assert any(r.getMessage().startswith("Photo matching failed") for r in caplog.records)
