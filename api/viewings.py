"""
Viewing routes (FR-11.9): record a viewing of a house and upload the
photos taken on it, over the same repository as the CLI
(db/repositories/viewings.py). Every route needs the token (app.py).

    POST /api/viewings                          {"listing_id", "viewed_on", "attendees"?, "impression"?, "notes"?}
    GET  /api/viewings?listing_id=              the house's viewings, newest first
    POST /api/viewings/{viewing_id}/photos      multipart, one or more "files": upload photos
    GET  /api/viewings/{viewing_id}/photos      its photos, in the order they were taken
    PATCH /api/viewings/{viewing_id}/photos/{photo_id}   {"room_kind"?, "caption"?}  what a photo shows

A house is named by any of its listing IDs. Photos are JPEG, PNG, WebP
or HEIC, at most MAX_PHOTO_MB each and MAX_PHOTOS a request (Caddy lets
requests to /api/viewings/* run to 200 MB). A file name the viewing holds
already is skipped, so sending the same photos again stores nothing.
The time each was taken is read from its EXIF data (utils/viewing_photos.py).

The photos are private: they go to their own bucket, which has no access
policy, and no answer carries a URL or the photo itself.

    201  a viewing added, or at least one photo stored     200  any other answer
    404  no house is known for the listing, no such viewing, or no such photo of it
    422  too many files, an unknown room kind, or a malformed request
    503  photo storage is not configured, or its bucket is not private
"""
import asyncio
from typing import Dict, List, Optional, Tuple, Union

from fastapi import APIRouter, File, Path, Query, Request, Response, UploadFile
from fastapi.responses import JSONResponse

from api.schemas import (
    Malformed, Message, Photo, PhotoFailure, PhotoPatch, Photos, PhotoUpload, Refused, Viewing, ViewingIn, Viewings,
)
from api.types import LISTING_ID_PATTERN
from db.repositories.viewings import NoHouse, ViewingRepository
from db.watchlist_commands import LONDON
from utils.viewing_photos import VIEWING_BUCKET, ensure_private_bucket, file_name, store_photos

router = APIRouter(prefix="/viewings", tags=["viewings"])

MAX_PHOTOS = 20                      # files a request
MAX_PHOTO_MB = 25                    # a phone's photo is 2 to 8 MB

ViewingIdPath = Path(ge=1, le=2_147_483_647, description="The viewing's id")
PhotoIdPath = Path(ge=1, le=2_147_483_647, description="The photo's id, from the viewing's photo list")

_NO_HOUSE = {404: {"model": Refused, "description": "No house is known for the listing (outcome no_house)"}}
_NO_VIEWING = {404: {"model": Refused, "description": "No such viewing (outcome viewing_not_found)"}}
_UNSTORED = {503: {"model": Union[Message, Refused],
                   "description": "The deployment has no API_TOKEN (Message), or photo storage is not configured "
                                  "or its bucket is not private (outcome storage_unavailable)"}}

_store: Optional[Tuple[object, str]] = None


def get_photo_store() -> Tuple[object, str]:
    """(MinIO client, bucket) for viewing photos, the bucket checked to be
    private the first time; tests replace it."""
    global _store
    if _store is None:
        from workers.minio_config import get_minio_client      # needs MinIO's credentials
        client = get_minio_client()
        ensure_private_bucket(client, VIEWING_BUCKET)
        _store = (client, VIEWING_BUCKET)
    return _store


async def _photo_store() -> Tuple[object, str]:
    try:
        return await asyncio.to_thread(get_photo_store)
    except Exception as e:          # no credentials, MinIO down, or a public bucket
        raise _Unavailable(str(e)) from e


class _Unavailable(Exception):
    pass


def _refused(request: Request, outcome: str, detail: str, status: int) -> JSONResponse:
    request.state.result = outcome
    return JSONResponse(Refused(outcome=outcome, detail=detail).model_dump(), status_code=status)


def viewing_of(row: Dict) -> Viewing:
    return Viewing(id=row["id"], dwelling_id=row["dwelling_id"], listing_id=row["listing_id"],
                   viewed_on=row["viewed_on"], attendees=row["attendees"], impression=row["impression"],
                   notes=row["notes"], photos=row.get("photos", 0),
                   created_at=row["created_at"].astimezone(LONDON))


def photo_of(row: Dict) -> Photo:
    return Photo(id=row["id"], file=row["image_key"].rsplit("/", 1)[-1],
                 taken_at=row["taken_at"].astimezone(LONDON) if row["taken_at"] else None,
                 room_kind=row["room_kind"], caption=row["caption"])


@router.post("", response_model=Viewing, status_code=201, responses={
    **_NO_HOUSE, 422: {"model": Malformed, "description": "A malformed request"}})
async def add_viewing(body: ViewingIn, request: Request):
    """Record a viewing of the house of listing_id, booked through it."""
    try:
        row = await ViewingRepository(request.app.state.pool).add_viewing(
            body.listing_id, body.viewed_on, body.attendees, body.impression, body.notes)
    except NoHouse as e:
        return _refused(request, "no_house", str(e), 404)
    request.state.result = "added"
    return viewing_of(row)


@router.get("", response_model=Viewings, responses={
    **_NO_HOUSE, 422: {"model": Malformed, "description": "A malformed request"}})
async def list_viewings(request: Request,
                        listing_id: str = Query(pattern=LISTING_ID_PATTERN, description="Any listing of the house")):
    """The viewings of the house of listing_id, newest first."""
    try:
        rows = await ViewingRepository(request.app.state.pool).viewings(listing_id)
    except NoHouse as e:
        return _refused(request, "no_house", str(e), 404)
    return Viewings(viewings=[viewing_of(r) for r in rows])


@router.post("/{viewing_id}/photos", response_model=PhotoUpload, status_code=201, responses={
    200: {"model": PhotoUpload, "description": "Nothing stored: every photo was held already or failed"},
    **_NO_VIEWING,
    422: {"model": Union[Malformed, Refused],
          "description": "More than 20 files (outcome invalid), or a malformed request"},
    **_UNSTORED})
async def upload_photos(request: Request, response: Response, viewing_id: int = ViewingIdPath,
                        files: List[UploadFile] = File(description="The photos: JPEG, PNG, WebP or HEIC")):
    """Upload photos taken on a viewing. A name the viewing holds is skipped."""
    repo = ViewingRepository(request.app.state.pool)
    viewing = await repo.viewing(viewing_id)
    if viewing is None:
        return _refused(request, "viewing_not_found", f"No viewing {viewing_id}", 404)
    if len(files) > MAX_PHOTOS:
        return _refused(request, "invalid", f"At most {MAX_PHOTOS} photos a request, not {len(files)}", 422)
    try:
        client, bucket = await _photo_store()
    except _Unavailable as e:
        return _refused(request, "storage_unavailable", f"Photo storage is unavailable: {e}", 503)

    failed: List[PhotoFailure] = []
    ready: List[Tuple[str, bytes]] = []
    limit = MAX_PHOTO_MB * 1024 * 1024
    for upload in files:
        name = file_name(upload.filename)
        if name is None:
            failed.append(PhotoFailure(file=upload.filename or "", detail="Not a photo: JPEG, PNG, WebP or HEIC"))
            continue
        data = await upload.read(limit + 1)
        if len(data) > limit:
            failed.append(PhotoFailure(file=name, detail=f"Larger than {MAX_PHOTO_MB} MB"))
            continue
        ready.append((name, data))

    result = await store_photos(repo, client, bucket, viewing, ((n, lambda d=d: d) for n, d in ready))
    failed += [PhotoFailure(file=n, detail=why) for n, why in result.failed]
    stored = [key.rsplit("/", 1)[-1] for key in result.stored]
    request.state.result = "stored" if stored else "nothing_stored"
    response.status_code = 201 if stored else 200
    return PhotoUpload(viewing_id=viewing_id, stored=stored, skipped=result.skipped, failed=failed,
                       undated=result.undated)


@router.get("/{viewing_id}/photos", response_model=Photos, responses={
    **_NO_VIEWING, 422: {"model": Malformed, "description": "A malformed request"}})
async def list_photos(request: Request, viewing_id: int = ViewingIdPath):
    """A viewing's photos, in the order they were taken, without the files."""
    repo = ViewingRepository(request.app.state.pool)
    if await repo.viewing(viewing_id) is None:
        return _refused(request, "viewing_not_found", f"No viewing {viewing_id}", 404)
    return Photos(photos=[photo_of(r) for r in await repo.photos(viewing_id)])


@router.patch("/{viewing_id}/photos/{photo_id}", response_model=Photo, responses={
    404: {"model": Refused, "description": "No such viewing, or no such photo of it (outcome photo_not_found)"},
    422: {"model": Union[Malformed, Refused],
          "description": "An unknown room kind or nothing to change (outcome invalid), or a malformed request"}})
async def describe_photo(body: PhotoPatch, request: Request, viewing_id: int = ViewingIdPath,
                         photo_id: int = PhotoIdPath):
    """Set the room a photo shows and its caption; null clears one."""
    changes = {field: getattr(body, field) for field in body.model_fields_set}
    if not changes:
        return _refused(request, "invalid", "Give room_kind, caption or both", 422)
    try:
        row = await ViewingRepository(request.app.state.pool).describe_photo(viewing_id, photo_id, **changes)
    except ValueError as e:
        return _refused(request, "invalid", str(e), 422)
    if row is None:
        return _refused(request, "photo_not_found", f"Viewing {viewing_id} has no photo {photo_id}", 404)
    request.state.result = "described"
    return photo_of(row)
