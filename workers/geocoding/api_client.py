"""
API client for postcodes.io reverse geocoding
Encapsulates all HTTP interactions with the API
"""
import logging
from typing import NamedTuple, Optional

import aiohttp
from .models import GeocodingResult


logger = logging.getLogger(__name__)


class PostcodePlace(NamedTuple):
    """Where a postcode is (FR-12.3) and the local authority it lies in,
    by its ONS code (codes.admin_district, FR-12.6)."""
    latitude: float
    longitude: float
    area_code: Optional[str] = None


class PostcodesIOClient:
    """
    Client for postcodes.io API reverse geocoding

    Provides async interface to convert coordinates to UK location data.
    Handles errors gracefully and returns typed results.
    """

    BASE_URL = "https://api.postcodes.io"
    TIMEOUT_SECONDS = 10

    def __init__(self, session: Optional[aiohttp.ClientSession] = None):
        """
        Initialize API client

        Args:
            session: Optional aiohttp session for connection pooling.
                    If not provided, will create one per request.
        """
        self._session = session
        self._owns_session = session is None

    async def __aenter__(self):
        """Context manager entry - create session if needed"""
        if self._owns_session:
            timeout = aiohttp.ClientTimeout(total=self.TIMEOUT_SECONDS)
            self._session = aiohttp.ClientSession(timeout=timeout)
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """Context manager exit - close session if we own it"""
        if self._owns_session and self._session:
            await self._session.close()
            self._session = None

    async def reverse_geocode(
        self,
        latitude: float,
        longitude: float
    ) -> Optional[GeocodingResult]:
        """
        Reverse geocode coordinates to UK location data

        Uses the postcodes.io API to find the nearest postcode and
        associated administrative areas.

        Args:
            latitude: Latitude coordinate
            longitude: Longitude coordinate

        Returns:
            GeocodingResult if successful, None if API fails or no data

        Raises:
            RuntimeError: If session is not initialized
        """
        if not self._session:
            raise RuntimeError(
                "Session not initialized. Use 'async with' or pass session to constructor."
            )

        url = f"{self.BASE_URL}/postcodes"
        params = {
            'lon': longitude,
            'lat': latitude,
            'limit': 1
        }

        try:
            async with self._session.get(url, params=params) as response:
                # Handle non-200 responses
                if response.status != 200:
                    logger.warning(
                        "Postcodes.io returned non-200",
                        extra={
                            "http_status": response.status,
                            "lat": latitude,
                            "lon": longitude,
                        },
                    )
                    return None

                data = await response.json()

                # Parse response
                return self._parse_response(data, latitude, longitude)

        except aiohttp.ClientError:
            # Network / connect / timeout. Caller treats None as a
            # transient failure for stats; the address will be retried
            # on the next batch. Warning level + exc_info so the actual
            # exception class shows up in Loki for triage.
            logger.warning(
                "Network error calling postcodes.io",
                extra={"lat": latitude, "lon": longitude},
                exc_info=True,
            )
            return None

        except Exception:
            # Catch-all for unexpected errors (JSON decode, attribute
            # surprises, etc.). logger.exception emits at ERROR with
            # the full traceback - these are bugs we want to see.
            logger.exception(
                "Unexpected error calling postcodes.io",
                extra={"lat": latitude, "lon": longitude},
            )
            return None

    def _parse_response(
        self,
        data: dict,
        latitude: float,
        longitude: float
    ) -> Optional[GeocodingResult]:
        """
        Parse postcodes.io API response

        Expected structure:
        {
            "status": 200,
            "result": [
                {
                    "postcode": "KT19 9PR",
                    "admin_county": "Surrey",
                    "admin_district": "Epsom and Ewell",
                    "admin_ward": "West Ewell"
                }
            ]
        }

        Args:
            data: JSON response from API
            latitude: Original latitude (for logging)
            longitude: Original longitude (for logging)

        Returns:
            GeocodingResult if valid, None otherwise
        """
        # Check status
        if data.get('status') != 200:
            logger.warning(
                "Postcodes.io returned non-200 in JSON body",
                extra={
                    "api_status": data.get("status"),
                    "lat": latitude,
                    "lon": longitude,
                },
            )
            return None

        # Check result array
        result = data.get('result')
        if not result or not isinstance(result, list) or len(result) == 0:
            # Expected for out-of-UK coordinates and the occasional
            # marine-only postcode lookup. Info level: not noise-worthy
            # at warning.
            logger.info(
                "No results from postcodes.io",
                extra={"lat": latitude, "lon": longitude},
            )
            return None

        # Extract first result
        postcode_data = result[0]

        try:
            geocoding_result = GeocodingResult(
                postcode=postcode_data.get('postcode'),
                admin_county=postcode_data.get('admin_county'),
                admin_district=postcode_data.get('admin_district'),
                admin_ward=postcode_data.get('admin_ward')
            )

            # Validate minimum required data
            if not geocoding_result.is_valid:
                logger.warning(
                    "Invalid geocoding result (missing postcode/county)",
                    extra={
                        "lat": latitude,
                        "lon": longitude,
                        "postcode_data": postcode_data,
                    },
                )
                return None

            return geocoding_result

        except Exception:
            # GeocodingResult construction blew up - shape drift in the
            # postcodes.io payload. ERROR with traceback: this is a
            # real bug, not a transient API quirk.
            logger.exception(
                "Failed to parse postcodes.io response",
                extra={"lat": latitude, "lon": longitude},
            )
            return None

    BULK_LIMIT = 100   # postcodes a bulk lookup takes

    async def lookup_postcodes(self, postcodes: list[str]) -> dict[str, Optional[PostcodePlace]]:
        """
        The coordinates and local authority of postcodes (FR-12.3,
        FR-12.6), by postcodes.io's bulk lookup, BULK_LIMIT to a request:
        {postcode: PostcodePlace}, None for a postcode it does not know
        (terminated or mistyped). A request that fails raises: the caller
        stops and tries later.
        """
        if not self._session:
            raise RuntimeError(
                "Session not initialized. Use 'async with' or pass session to constructor."
            )
        found: dict[str, Optional[PostcodePlace]] = {}
        for start in range(0, len(postcodes), self.BULK_LIMIT):
            batch = postcodes[start:start + self.BULK_LIMIT]
            async with self._session.post(f"{self.BASE_URL}/postcodes", json={"postcodes": batch}) as response:
                response.raise_for_status()
                payload = await response.json()
            for item in payload.get("result") or []:
                result = item.get("result")
                found[item["query"]] = (
                    PostcodePlace(result["latitude"], result["longitude"],
                                  (result.get("codes") or {}).get("admin_district"))
                    if result and result.get("latitude") is not None else None)
        return found

    async def lookup_retired_postcode(self, postcode: str) -> Optional[tuple[float, float]]:
        """
        The last coordinates of a postcode Royal Mail has retired, which
        the bulk lookup no longer knows (FR-12.3): postcodes.io's
        terminated-postcode lookup, one postcode a request. None when it
        does not know it either; a request that fails otherwise raises.
        """
        if not self._session:
            raise RuntimeError(
                "Session not initialized. Use 'async with' or pass session to constructor."
            )
        from urllib.parse import quote
        async with self._session.get(f"{self.BASE_URL}/terminated_postcodes/{quote(postcode)}") as response:
            if response.status == 404:
                return None
            response.raise_for_status()
            result = (await response.json()).get("result") or {}
        if result.get("latitude") is None:
            return None
        return result["latitude"], result["longitude"]

    async def batch_reverse_geocode(
        self,
        coordinates: list[tuple[float, float]]
    ) -> list[Optional[GeocodingResult]]:
        """
        Reverse geocode multiple coordinates

        Makes parallel API calls for better performance.

        Args:
            coordinates: List of (latitude, longitude) tuples

        Returns:
            List of GeocodingResult (or None for failures), same order as input

        Note:
            This method doesn't use the bulk API endpoint because we want
            to process addresses one at a time in the worker loop for
            better error handling and progress tracking.
        """
        if not self._session:
            raise RuntimeError(
                "Session not initialized. Use 'async with' or pass session to constructor."
            )

        # In practice, we don't use this for the worker, but it's useful for testing
        import asyncio
        tasks = [
            self.reverse_geocode(lat, lon)
            for lat, lon in coordinates
        ]
        return await asyncio.gather(*tasks, return_exceptions=False)
