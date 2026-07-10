"""
Coordinate extraction from the packed __PAGE_MODEL / legacy PAGE_MODEL.
"""
import logging

from scraper.extractors.common import is_crash

logger = logging.getLogger(__name__)


async def extract_coordinates(page, property_id) -> dict:
    """Extract latitude and longitude from window.__PAGE_MODEL packed data structure"""
    try:
        coords_script = """
        () => {
            // New packed format: window.__PAGE_MODEL.data is a JSON array where
            // data[226] is the location schema {"latitude": 227, "longitude": 228, ...}
            // and the values sit at the indices the schema points to.
            if (window.__PAGE_MODEL && window.__PAGE_MODEL.data) {
                try {
                    const data = JSON.parse(window.__PAGE_MODEL.data);
                    // Find the location schema entry - it's the object that has a "latitude" key
                    // pointing to another index. Scan for it rather than hardcoding index 226.
                    for (let i = 0; i < data.length; i++) {
                        const entry = data[i];
                        if (entry && typeof entry === 'object' && !Array.isArray(entry)
                                && typeof entry.latitude === 'number'
                                && typeof entry.longitude === 'number') {
                            const lat = data[entry.latitude];
                            const lng = data[entry.longitude];
                            if (typeof lat === 'number' && typeof lng === 'number') {
                                return { latitude: lat, longitude: lng };
                            }
                        }
                    }
                } catch (e) {}
            }
            // Legacy fallback: old PAGE_MODEL structure
            if (window.PAGE_MODEL && window.PAGE_MODEL.propertyData && window.PAGE_MODEL.propertyData.location) {
                const loc = window.PAGE_MODEL.propertyData.location;
                if (typeof loc.latitude === 'number' && typeof loc.longitude === 'number') {
                    return { latitude: loc.latitude, longitude: loc.longitude };
                }
            }
            return null;
        }
        """

        coords = await page.evaluate(coords_script)

        if coords and coords.get('latitude') is not None and coords.get('longitude') is not None:
            latitude = float(coords['latitude'])
            longitude = float(coords['longitude'])
            logger.debug(
                "Coordinates found",
                extra={
                    "property_id": property_id,
                    "lat": latitude,
                    "lon": longitude,
                },
            )
            return {
                "latitude": latitude,
                "longitude": longitude
            }
        else:
            logger.debug(
                "Coordinates not found in __PAGE_MODEL or PAGE_MODEL",
                extra={"property_id": property_id},
            )
            return {"latitude": None, "longitude": None}

    except Exception as e:
        if is_crash(e):
            raise
        logger.warning(
            "Failed to extract coordinates",
            extra={"property_id": property_id},
            exc_info=True,
        )
        return {"latitude": None, "longitude": None}
