"""
Unit tests for workers/geocoding_run.py

The module is a thin sync wrapper that delegates to the async geocoding
package (workers.geocoding.*) via asyncio.run().
All underlying async functions are patched – no network or DB access occurs.
"""
import asyncio
import pytest
from unittest.mock import AsyncMock, patch

import workers.geocoding_run as geocoding_run

pytestmark = pytest.mark.unit


# ---------------------------------------------------------------------------
# reverse_geocode_missing_postcodes
# ---------------------------------------------------------------------------

class TestReverseGeocodeMissingPostcodes:
    def test_function_is_callable(self):
        assert callable(geocoding_run.reverse_geocode_missing_postcodes)

    def test_returns_result_from_underlying_async_function(self):
        expected = {
            "total_processed": 5,
            "successfully_geocoded": 4,
            "api_failures": 1,
            "database_errors": 0,
            "duplicates_merged": 0,
            "success_rate": 80.0,
        }
        with patch.object(
            geocoding_run, "_async_reverse_geocode",
            new_callable=AsyncMock, return_value=expected,
        ):
            result = geocoding_run.reverse_geocode_missing_postcodes()

        assert result == expected

    def test_returns_dict_on_success(self):
        with patch.object(
            geocoding_run, "_async_reverse_geocode",
            new_callable=AsyncMock, return_value={"success_rate": 100.0},
        ):
            result = geocoding_run.reverse_geocode_missing_postcodes()

        assert isinstance(result, dict)

    def test_non_event_loop_runtime_error_propagates(self):
        with patch("asyncio.run", side_effect=RuntimeError("something unrelated")):
            with pytest.raises(RuntimeError, match="something unrelated"):
                geocoding_run.reverse_geocode_missing_postcodes()

    def test_event_loop_conflict_handled_with_nest_asyncio(self):
        expected = {"total_processed": 0}
        call_count = [0]

        def fake_asyncio_run(coro):
            call_count[0] += 1
            if call_count[0] == 1:
                raise RuntimeError("This event loop is already running")
            loop = asyncio.new_event_loop()
            try:
                return loop.run_until_complete(coro)
            finally:
                loop.close()

        with patch.object(
            geocoding_run, "_async_reverse_geocode",
            new_callable=AsyncMock, return_value=expected,
        ):
            with patch("asyncio.run", side_effect=fake_asyncio_run):
                with patch("nest_asyncio.apply") as mock_apply:
                    result = geocoding_run.reverse_geocode_missing_postcodes()

        mock_apply.assert_called_once()
        assert result == expected


# ---------------------------------------------------------------------------
# reverse_geocode_single_address
# ---------------------------------------------------------------------------

class TestReverseGeocodeSingleAddress:
    def test_function_is_callable(self):
        assert callable(geocoding_run.reverse_geocode_single_address)

    def test_returns_true_on_success(self):
        with patch.object(
            geocoding_run, "_async_reverse_geocode_single",
            new_callable=AsyncMock, return_value=True,
        ):
            result = geocoding_run.reverse_geocode_single_address(42)

        assert result is True

    def test_returns_false_on_failure(self):
        with patch.object(
            geocoding_run, "_async_reverse_geocode_single",
            new_callable=AsyncMock, return_value=False,
        ):
            result = geocoding_run.reverse_geocode_single_address(99)

        assert result is False

    def test_address_id_forwarded_to_async_function(self):
        with patch.object(
            geocoding_run, "_async_reverse_geocode_single",
            new_callable=AsyncMock, return_value=True,
        ) as mock_fn:
            geocoding_run.reverse_geocode_single_address(123)

        mock_fn.assert_awaited_once_with(123)

    def test_non_event_loop_runtime_error_propagates(self):
        with patch("asyncio.run", side_effect=RuntimeError("other error")):
            with pytest.raises(RuntimeError, match="other error"):
                geocoding_run.reverse_geocode_single_address(1)

    def test_event_loop_conflict_handled_with_nest_asyncio(self):
        call_count = [0]

        def fake_run(coro):
            call_count[0] += 1
            if call_count[0] == 1:
                raise RuntimeError("This event loop is already running")
            loop = asyncio.new_event_loop()
            try:
                return loop.run_until_complete(coro)
            finally:
                loop.close()

        with patch.object(
            geocoding_run, "_async_reverse_geocode_single",
            new_callable=AsyncMock, return_value=True,
        ):
            with patch("asyncio.run", side_effect=fake_run):
                with patch("nest_asyncio.apply") as mock_apply:
                    result = geocoding_run.reverse_geocode_single_address(5)

        mock_apply.assert_called_once()
        assert result is True


# ---------------------------------------------------------------------------
# Module-level exports
# ---------------------------------------------------------------------------

class TestModuleExports:
    def test_reverse_geocode_missing_postcodes_exported(self):
        assert callable(geocoding_run.reverse_geocode_missing_postcodes)

    def test_reverse_geocode_single_address_exported(self):
        assert callable(geocoding_run.reverse_geocode_single_address)

    def test_unitary_to_ceremonial_county_exported(self):
        assert isinstance(geocoding_run.UNITARY_TO_CEREMONIAL_COUNTY, dict)
        assert len(geocoding_run.UNITARY_TO_CEREMONIAL_COUNTY) > 0
