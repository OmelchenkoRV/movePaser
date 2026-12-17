"""
Floorplan download and storage (FR-7.15).

The floorplan task gets a listing's floorplan URLs from the scraper or a
light check, skips those already stored, downloads the rest and puts each
in MinIO under floorplans/<listing_id>/<file name> (utils/floorplans.py),
with the map of its wall lines (FR-7.16, utils/floorplan_walls.py), the
floor area printed on it (FR-7.19, utils/floorplan_area.py) and its rooms
(FR-7.21, utils/floorplan_rooms.py), all read from the same bytes, and,
with ANTHROPIC_API_KEY, which rooms open into which (FR-7.23,
utils/floorplan_graph.py); the handler in workers/task_handlers.py
records them in listing_floorplans. A plan whose graph is not read is
read by manage_photos.py floorplan-graphs. A
plan whose map cannot be made is stored with none, and compares with
nothing; one whose area or rooms cannot be read is stored without them. A download that fails, or answers with something other than
an image, is skipped and tried again by the next scrape or light check
that sees the plan.
"""
import io
import logging
from typing import Any, Dict, List, Optional, Tuple

import httpx

from utils.floorplans import StoredPlan, content_type, object_key
from workers.minio_config import MINIO_BUCKET, ensure_bucket_exists, get_minio_client

logger = logging.getLogger(__name__)


def walls_of(listing_id: str, key: str, data: bytes) -> Optional[bytes]:
    """The plan's wall map, or None (logged) when it cannot be made."""
    try:
        from utils.floorplan_walls import wall_map
        return wall_map(data)
    except Exception:
        logger.warning(
            "Could not map the floorplan's walls; it is compared with nothing",
            extra={"listing_id": listing_id, "object_key": key},
            exc_info=True,
        )
        return None


def area_of(listing_id: str, key: str,
            data: bytes) -> Tuple[Optional[int], Optional[str], Optional[bool], Optional[int], Optional[int]]:
    """(square feet, TOTAL or ROOMS, whether it leaves the garage out, the
    garage's own area, the total with the parts printed apart) read from
    the plan, or five Nones, logged, when it gives no figure or cannot be
    read."""
    try:
        from utils.floorplan_area import read_area
        area = read_area(data)
    except Exception:
        logger.warning(
            "Could not read the floorplan's floor area",
            extra={"listing_id": listing_id, "object_key": key},
            exc_info=True,
        )
        return None, None, None, None, None
    if area.sqft is None:
        logger.info("Floorplan gives no floor area",
                    extra={"listing_id": listing_id, "object_key": key, "reason": area.problem})
        return None, None, None, None, None
    return area.sqft, area.source, area.excludes_garage, area.garage_sqft, area.with_parts_sqft


def rooms_of(listing_id: str, key: str, data: bytes) -> Optional[List[Dict[str, Any]]]:
    """The plan's rooms as JSON objects, [] when it names none, or None,
    logged, when it cannot be read."""
    try:
        from utils.floorplan_rooms import read_rooms
        found = read_rooms(data)
    except Exception:
        logger.warning(
            "Could not read the floorplan's rooms",
            extra={"listing_id": listing_id, "object_key": key},
            exc_info=True,
        )
        return None
    if not found.rooms:
        logger.info("Floorplan names no room", extra={"listing_id": listing_id, "object_key": key,
                                                      "reason": found.problem})
    return [room.as_json() for room in found.rooms]


def graph_of(client, listing_id: str, key: str, data: bytes) -> Optional[Dict[str, Any]]:
    """The plan's room graph as JSON, or None, logged, without a client or
    when it cannot be read now."""
    if client is None:
        return None
    try:
        return client.graph(data).as_json()
    except Exception:
        logger.warning(
            "Could not read the floorplan's room graph; floorplan-graphs reads it later",
            extra={"listing_id": listing_id, "object_key": key},
            exc_info=True,
        )
        return None


def download_floorplans(listing_id: str, urls: List[str]) -> Tuple[List[StoredPlan], int]:
    """Download the floorplans and put them in MinIO. Returns each plan
    stored, with its wall map, floor area and rooms, and how many failed."""
    ensure_bucket_exists()
    minio = get_minio_client()
    stored: List[StoredPlan] = []
    failed = 0
    from utils.floorplan_graph import GraphClient
    graphs = GraphClient.from_env()
    try:
        with httpx.Client(timeout=30.0, follow_redirects=True) as http:
            for index, url in enumerate(urls):
                key = object_key(listing_id, url, index)
                try:
                    response = http.get(url)
                    response.raise_for_status()
                    served = response.headers.get("content-type", "")
                    if served and not served.startswith("image/"):
                        logger.warning(
                            "Floorplan is not an image; skipped",
                            extra={"listing_id": listing_id, "url": url, "content_type": served},
                        )
                        failed += 1
                        continue
                    body = response.content
                    minio.put_object(MINIO_BUCKET, key, io.BytesIO(body), length=len(body),
                                     content_type=content_type(key))
                except Exception:
                    logger.warning(
                        "Could not store a floorplan; the next scrape or light check tries again",
                        extra={"listing_id": listing_id, "url": url},
                        exc_info=True,
                    )
                    failed += 1
                    continue
                area, source, excludes_garage, garage, with_parts = area_of(listing_id, key, body)
                rooms = rooms_of(listing_id, key, body)
                graph = graph_of(graphs, listing_id, key, body)
                stored.append(StoredPlan(key, url, walls_of(listing_id, key, body), area, source, rooms, excludes_garage,
                                         garage, with_parts, graph))
                logger.info(
                    "Stored floorplan",
                    extra={"listing_id": listing_id, "object_key": key, "bytes": len(body),
                           "area_sqft": area, "area_source": source, "area_excludes_garage": excludes_garage,
                           "area_garage_sqft": garage, "area_with_parts_sqft": with_parts,
                           "rooms_read": None if rooms is None else len(rooms),
                           "room_graph_model": graph and graph.get("model"),
                           "walk_through_bedrooms": graph and [w["bedroom"] for w in graph.get("walk_through") or []]},
                )
    finally:
        if graphs is not None:
            graphs.close()
    return stored, failed
