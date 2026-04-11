"""
Unit tests for workers/geocoding.py

The module is a thin compatibility shim that delegates to the refactored
geocoding package via asyncio.run().  All underlying async functions are
patched so no network or database access occurs.
"""
import asyncio
import pytest
from unittest.mock import patch, MagicMock, AsyncMock

from workers.geocoding import (
    reverse_geocode_missing_postcodes,
    reverse_geocode_single_address,
)

pytestmark = pytest.mark.unit


# ---------------------------------------------------------------------------
# reverse_geocode_missing_postcodes
# ---------------------------------------------------------------------------

class TestReverseGeocodeMissingPostcodes:
    def test_returns_stats_dict_on_success(self):
        expected = {
            "total_processed": 5,
            "successfully_geocoded": 4,
            "api_failures": 1,
            "database_errors": 0,
            "duplicates_merged": 0,
            "success_rate": 80.0,
        }
        with patch(
            "workers.geocoding._async_reverse_geocode",
            new_callable=AsyncMock,
            return_value=expected,
        ):
            result = reverse_geocode_missing_postcodes()

        assert result["total_processed"] == 5
        assert result["successfully_geocoded"] == 4

    def test_returns_result_from_underlying_async_function(self):
        sentinel = {"success_rate": 100.0}
        with patch(
            "workers.geocoding._async_reverse_geocode",
            new_callable=AsyncMock,
            return_value=sentinel,
        ):
            result = reverse_geocode_missing_postcodes()

        assert result is sentinel

    def test_non_event_loop_runtime_error_propagates(self):
        """RuntimeErrors not related to event-loop conflicts must re-raise."""
        def boom():
            raise RuntimeError("something totally different")

        with patch("asyncio.run", side_effect=RuntimeError("something totally different")):
            with pytest.raises(RuntimeError, match="something totally different"):
                reverse_geocode_missing_postcodes()

    def test_event_loop_conflict_handled_with_nest_asyncio(self):
        """When 'event loop is already running' RuntimeError is raised, nest_asyncio is applied."""
        expected = {"total_processed": 0}

        call_count = [0]

        def fake_asyncio_run(coro):
            call_count[0] += 1
            if call_count[0] == 1:
                raise RuntimeError("This event loop is already running")
            # Second call succeeds
            loop = asyncio.new_event_loop()
            try:
                return loop.run_until_complete(coro)
            finally:
                loop.close()

        import workers.geocoding as geo_mod

        mock_stats = {"total_processed": 0}

        with patch.object(geo_mod, "_async_reverse_geocode", new_callable=AsyncMock, return_value=mock_stats):
            with patch("asyncio.run", side_effect=fake_asyncio_run):
                with patch("nest_asyncio.apply") as mock_apply:
                    result = geo_mod.reverse_geocode_missing_postcodes()

        mock_apply.assert_called_once()
        assert result == mock_stats


# ---------------------------------------------------------------------------
# reverse_geocode_single_address
# ---------------------------------------------------------------------------

class TestReverseGeocodeSingleAddress:
    def test_returns_true_on_success(self):
        with patch(
            "workers.geocoding._async_reverse_geocode_single",
            new_callable=AsyncMock,
            return_value=True,
        ):
            result = reverse_geocode_single_address(42)

        assert result is True

    def test_returns_false_when_geocoding_fails(self):
        with patch(
            "workers.geocoding._async_reverse_geocode_single",
            new_callable=AsyncMock,
            return_value=False,
        ):
            result = reverse_geocode_single_address(99)

        assert result is False

    def test_address_id_passed_to_underlying_function(self):
        with patch(
            "workers.geocoding._async_reverse_geocode_single",
            new_callable=AsyncMock,
            return_value=True,
        ) as mock_fn:
            reverse_geocode_single_address(123)

        mock_fn.assert_awaited_once_with(123)

    def test_non_event_loop_runtime_error_propagates(self):
        with patch("asyncio.run", side_effect=RuntimeError("other error")):
            with pytest.raises(RuntimeError, match="other error"):
                reverse_geocode_single_address(1)

    def test_event_loop_conflict_handled_with_nest_asyncio(self):
        import workers.geocoding as geo_mod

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

        with patch.object(geo_mod, "_async_reverse_geocode_single", new_callable=AsyncMock, return_value=True):
            with patch("asyncio.run", side_effect=fake_asyncio_run):
                with patch("nest_asyncio.apply") as mock_apply:
                    result = geo_mod.reverse_geocode_single_address(5)

        mock_apply.assert_called_once()
        assert result is True


# ---------------------------------------------------------------------------
# Module-level exports
# ---------------------------------------------------------------------------

class TestModuleExports:
    def test_reverse_geocode_missing_postcodes_exported(self):
        from workers.geocoding import reverse_geocode_missing_postcodes as fn
        assert callable(fn)

    def test_reverse_geocode_single_address_exported(self):
        from workers.geocoding import reverse_geocode_single_address as fn
        assert callable(fn)

    def test_unitary_to_ceremonial_county_exported(self):
        from workers.geocoding import UNITARY_TO_CEREMONIAL_COUNTY
        assert isinstance(UNITARY_TO_CEREMONIAL_COUNTY, dict)
        assert len(UNITARY_TO_CEREMONIAL_COUNTY) > 0
