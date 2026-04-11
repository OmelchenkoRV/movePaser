"""
API client for postcodes.io reverse geocoding
Encapsulates all HTTP interactions with the API
"""
from typing import Optional
import aiohttp
from .models import GeocodingResult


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
                    print(
                        f"[API] Postcodes.io returned {response.status} "
                        f"for ({latitude}, {longitude})"
                    )
                    return None

                data = await response.json()

                # Parse response
                return self._parse_response(data, latitude, longitude)

        except aiohttp.ClientError as e:
            print(
                f"[API] Network error calling postcodes.io "
                f"for ({latitude}, {longitude}): {e}"
            )
            return None

        except Exception as e:
            print(
                f"[API] Unexpected error calling postcodes.io "
                f"for ({latitude}, {longitude}): {e}"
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
            print(
                f"[API] Postcodes.io error status: {data.get('status')} "
                f"for ({latitude}, {longitude})"
            )
            return None

        # Check result array
        result = data.get('result')
        if not result or not isinstance(result, list) or len(result) == 0:
            print(
                f"[API] No results from postcodes.io "
                f"for ({latitude}, {longitude})"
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
                print(
                    f"[API] Invalid geocoding result (missing postcode/county) "
                    f"for ({latitude}, {longitude}): {postcode_data}"
                )
                return None

            return geocoding_result

        except Exception as e:
            print(
                f"[API] Failed to parse postcodes.io response "
                f"for ({latitude}, {longitude}): {e}"
            )
            return None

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
