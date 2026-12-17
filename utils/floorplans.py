"""
Floorplans (FR-7.15): which entries of a listing's floorplan list to
store, and where.

Rightmove keeps a listing's floorplans apart from its gallery, in the
page data's propertyData.floorplans: entries such as
{"url": "https://media.rightmove.co.uk/property-floorplan/.../4531146e....png",
 "caption": "Floorplan", "type": "IMAGE"}. Only images are kept; a plan
given as a PDF has another type. The file name is a hash of the file, so
a plan uploaded again keeps its name and a new plan gets a new one.

A plan is stored in MinIO under floorplans/<listing_id>/<file name>,
apart from the photos under properties/<listing_id>/, so no photo code
reads it as a photo.
"""
import re
from typing import Any, Dict, Iterable, List, NamedTuple, Optional
from urllib.parse import urlparse

FLOORPLAN_PREFIX = "floorplans"
IMAGE = "IMAGE"

class StoredPlan(NamedTuple):
    """A plan the floorplan task stored, as listing_floorplans records it:
    its wall map (FR-7.16), its floor area (FR-7.19), each None when the
    plan gave none, and its rooms (FR-7.21): a list of the rooms' JSON
    objects (utils/floorplan_rooms.py), [] when it gave none, None when
    it could not be read. area_excludes_garage says whether the floor
    area leaves the plan's garage out, area_garage_sqft is the garage's
    own area when the plan prints one, and area_with_parts_sqft the total
    with the parts the plan prints apart from its area, when it prints
    one (utils/floorplan_area.py); all None with no floor area. room_graph
    is which rooms open into which (FR-7.23, utils/floorplan_graph.py:
    RoomGraph.as_json), None when not read."""
    image_key: str
    source_url: str
    walls: Optional[bytes] = None
    area_sqft: Optional[int] = None
    area_source: Optional[str] = None           # TOTAL or ROOMS
    rooms: Optional[List[Dict[str, Any]]] = None
    area_excludes_garage: Optional[bool] = None
    area_garage_sqft: Optional[int] = None
    area_with_parts_sqft: Optional[int] = None
    room_graph: Optional[Dict[str, Any]] = None


# A file name safe as the last part of an object key.
_FILE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}\.(?:png|jpe?g|gif|webp)$", re.IGNORECASE)
_CONTENT_TYPES = {"png": "image/png", "gif": "image/gif", "webp": "image/webp"}


def floorplan_urls(entries: Optional[Iterable[Any]]) -> List[str]:
    """The URLs of the image entries, in page order and without repeats.
    An entry without a type counts as an image; anything that is not a
    dict with an http(s) URL is skipped."""
    urls: List[str] = []
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        url = entry.get("url")
        kind = entry.get("type")
        if not isinstance(url, str) or not url.startswith(("https://", "http://")):
            continue
        if kind not in (None, IMAGE):
            continue
        if url not in urls:
            urls.append(url)
    return urls


def object_key(listing_id: str, url: str, index: int) -> str:
    """floorplans/<listing_id>/<the URL's file name>, or <index>.jpg when
    the URL ends in no usable file name."""
    name = urlparse(url).path.rsplit("/", 1)[-1]
    if not _FILE_NAME.match(name):
        name = f"{index}.jpg"
    return f"{FLOORPLAN_PREFIX}/{listing_id}/{name}"


def content_type(key: str) -> str:
    extension = key.rsplit(".", 1)[-1].lower()
    return _CONTENT_TYPES.get(extension, "image/jpeg")
