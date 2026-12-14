"""
Photos taken on a viewing (FR-11.2): uploaded to MinIO under
viewings/<dwelling_id>/<viewing_id>/<file name>, with the time each was
taken read from its EXIF data, and recorded in viewing_photos. They come
from a folder (upload_photos) or from the API (store_photos).

A photo whose file name the viewing already holds is skipped, so
uploading a folder again adds nothing, also after the house has merged
and new keys carry the dwelling that stayed. The photos are private:
they are kept in their own bucket (VIEWING_BUCKET), which must have no
access policy (ensure_private_bucket), unlike the listing photos'
bucket, which allows anonymous reads; they never go into an email, a
push, an issue or a link, and nothing here makes a URL for them.

The time is EXIF's DateTimeOriginal, else DateTime, with its offset when
the camera wrote one (OffsetTimeOriginal, OffsetTime); a time without an
offset is UK local time (LOCAL_TIME). HEIC photos are uploaded as they
are, and their time is read when pillow-heif is installed.
"""
import asyncio
import io
import logging
import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple
from zoneinfo import ZoneInfo

from PIL import Image, UnidentifiedImageError

logger = logging.getLogger(__name__)

try:                                  # iPhones save HEIC; Pillow reads it with this plugin only
    from pillow_heif import register_heif_opener
    register_heif_opener()
except ImportError:                   # pragma: no cover - depends on the installation
    pass

# The files a viewing's folder may hold, by extension, with their type.
CONTENT_TYPES = {
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp",
    ".heic": "image/heic", ".heif": "image/heif",
}
LOCAL_TIME = ZoneInfo("Europe/London")
# The bucket of viewing photos: private, apart from the listing photos.
VIEWING_BUCKET = os.getenv("MINIO_VIEWING_BUCKET", "viewing-photos")

_EXIF_IFD = 0x8769
_DATE_TIME = 306                      # IFD0: when the file was last changed
_DATE_TIME_ORIGINAL = 36867           # Exif IFD: when the photo was taken
_OFFSET_TIME = 36880
_OFFSET_TIME_ORIGINAL = 36881


def photo_key(dwelling_id: int, viewing_id: int, file_name: str) -> str:
    """Where a viewing's photo is stored in MinIO."""
    return f"viewings/{dwelling_id}/{viewing_id}/{file_name}"


class PublicBucket(RuntimeError):
    """The viewing photos' bucket has an access policy: it may be read
    without a key, so no photo is stored in it."""


def ensure_private_bucket(client, bucket: str = VIEWING_BUCKET) -> None:
    """Create bucket when it is missing, with no access policy; refuse
    (PublicBucket) when it has one."""
    from minio.error import S3Error
    if not client.bucket_exists(bucket):
        client.make_bucket(bucket)
        logger.info("Viewing photos bucket created", extra={"bucket": bucket})
        return
    try:
        policy = client.get_bucket_policy(bucket)
    except S3Error as e:
        if e.code == "NoSuchBucketPolicy":
            return
        raise
    if policy:
        raise PublicBucket(f"Bucket {bucket} has an access policy; viewing photos must stay private")


def file_name(name: Optional[str]) -> Optional[str]:
    """A photo's own file name from what a client sent (no folders), or
    None when it is not a photo's."""
    base = Path((name or "").replace("\\", "/")).name.strip()
    return base if base and not base.startswith(".") and Path(base).suffix.lower() in CONTENT_TYPES else None


def photo_files(folder: Path) -> List[Path]:
    """The photos in folder (not its subfolders), by file name; hidden
    files and other types are left out."""
    return sorted((p for p in Path(folder).iterdir()
                   if p.is_file() and not p.name.startswith(".") and p.suffix.lower() in CONTENT_TYPES),
                  key=lambda p: p.name.lower())


def _offset(text: Any) -> Optional[timezone]:
    """An EXIF offset ("+01:00") as a time zone, or None."""
    if not isinstance(text, str) or len(text.strip()) != 6 or text.strip()[0] not in "+-":
        return None
    sign = -1 if text.strip()[0] == "-" else 1
    try:
        hours, minutes = (int(x) for x in text.strip()[1:].split(":"))
    except ValueError:
        return None
    return timezone(sign * timedelta(hours=hours, minutes=minutes))


def _stamp(text: Any, offset: Optional[timezone]) -> Optional[datetime]:
    if not isinstance(text, str):
        return None
    try:
        naive = datetime.strptime(text.strip().rstrip("\x00"), "%Y:%m:%d %H:%M:%S")
    except ValueError:                # blank ("    :  :     :  :  ") or malformed
        return None
    return naive.replace(tzinfo=offset or LOCAL_TIME)


def taken_at(data: bytes) -> Optional[datetime]:
    """When the photo in data was taken, from its EXIF data, as an aware
    time; None when it has none or cannot be read."""
    try:
        exif = Image.open(io.BytesIO(data)).getexif()
    except (UnidentifiedImageError, OSError, ValueError):
        return None
    ifd = exif.get_ifd(_EXIF_IFD)
    return (_stamp(ifd.get(_DATE_TIME_ORIGINAL), _offset(ifd.get(_OFFSET_TIME_ORIGINAL)))
            or _stamp(exif.get(_DATE_TIME), _offset(ifd.get(_OFFSET_TIME))))


@dataclass
class Upload:
    """What upload_photos did with a folder."""
    stored: List[str] = field(default_factory=list)                 # keys stored now
    skipped: List[str] = field(default_factory=list)                # file names the viewing holds already
    failed: List[Tuple[str, str]] = field(default_factory=list)     # (file name, why)
    undated: List[str] = field(default_factory=list)                # stored with no time read


async def store_photos(repo, client, bucket: str, viewing: Dict,
                       files: Iterable[Tuple[str, Callable[[], bytes]]]) -> Upload:
    """Store photos for viewing (a viewings row): each (file name, read)
    pair is uploaded to MinIO (client, bucket) and recorded through repo
    (a ViewingRepository). A name the viewing holds is skipped before it
    is read; a photo that fails is reported and the rest go on."""
    result = Upload()
    held = {key.rsplit("/", 1)[-1] for key in await repo.photo_keys(viewing["id"])}
    for name, read in files:
        if name in held:
            result.skipped.append(name)
            continue
        key = photo_key(viewing["dwelling_id"], viewing["id"], name)
        try:
            data = read()
            await asyncio.to_thread(client.put_object, bucket, key, io.BytesIO(data), length=len(data),
                                    content_type=CONTENT_TYPES[Path(name).suffix.lower()])
        except Exception as e:        # one photo's failure must not stop the rest
            logger.warning("Viewing photo not uploaded", extra={"viewing_id": viewing["id"], "file": name,
                                                                "error": str(e)})
            result.failed.append((name, str(e)))
            continue
        when = taken_at(data)
        await repo.add_photo(viewing["id"], key, when)
        result.stored.append(key)
        if when is None:
            result.undated.append(name)
        held.add(name)
    logger.info("Viewing photos stored", extra={"viewing_id": viewing["id"], "stored": len(result.stored),
                                                "skipped": len(result.skipped), "failed": len(result.failed)})
    return result


async def upload_photos(repo, client, bucket: str, viewing: Dict, folder: Path) -> Upload:
    """Store the photos in folder for viewing (store_photos)."""
    return await store_photos(repo, client, bucket, viewing, ((p.name, p.read_bytes) for p in photo_files(folder)))
