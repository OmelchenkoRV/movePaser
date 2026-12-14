"""
Unit tests for utils/viewing_photos.py (FR-11.2): the time a photo was
taken, the files a folder holds, and the upload with a fake MinIO and
repository.
"""
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tests.fixtures.viewing_photos import Minio, jpeg
from utils.viewing_photos import (
    LOCAL_TIME, PublicBucket, ensure_private_bucket, file_name, photo_files, photo_key, taken_at, upload_photos,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("data, expected", [
    (jpeg("2026:12:13 11:05:00", "+01:00"), datetime(2026, 12, 13, 11, 5, tzinfo=timezone(timedelta(hours=1)))),
    # No offset written: UK local time, GMT in December and BST in July.
    (jpeg("2026:12:13 11:05:00"), datetime(2026, 12, 13, 11, 5, tzinfo=LOCAL_TIME)),
    (jpeg("2026:07:01 18:30:15"), datetime(2026, 7, 1, 17, 30, 15, tzinfo=timezone.utc)),
    # No DateTimeOriginal: the file's DateTime.
    (jpeg(changed="2026:12:14 09:00:00"), datetime(2026, 12, 14, 9, 0, tzinfo=LOCAL_TIME)),
    (jpeg("    :  :     :  :  ", changed="2026:12:14 09:00:00"), datetime(2026, 12, 14, 9, 0, tzinfo=LOCAL_TIME)),
    (jpeg(), None),
    (jpeg("2026:12:13 11:05:00", fmt="PNG"), datetime(2026, 12, 13, 11, 5, tzinfo=LOCAL_TIME)),
    (b"not a picture", None),
])
def test_when_a_photo_was_taken(data, expected):
    found = taken_at(data)
    assert found == expected
    assert found is None or found.tzinfo is not None


def test_a_folder_s_photos(tmp_path):
    for name in ("b.heic", "A.JPG", "c.png", ".hidden.jpg", "notes.txt", "d.jpeg"):
        (tmp_path / name).write_bytes(b"x")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "e.jpg").write_bytes(b"x")
    assert [p.name for p in photo_files(tmp_path)] == ["A.JPG", "b.heic", "c.png", "d.jpeg"]


class Repo:
    def __init__(self, keys=()):
        self.rows = {k: None for k in keys}

    async def photo_keys(self, viewing_id):
        return set(self.rows)

    async def add_photo(self, viewing_id, key, when=None):
        self.rows[key] = when


async def test_a_folder_is_uploaded_once(tmp_path: Path):
    (tmp_path / "IMG_0001.jpg").write_bytes(jpeg("2026:12:13 11:05:00"))
    (tmp_path / "IMG_0002.png").write_bytes(jpeg(fmt="PNG"))
    (tmp_path / "notes.txt").write_text("not a photo")
    viewing = {"id": 7, "dwelling_id": 3030}
    repo, minio = Repo(), Minio()

    first = await upload_photos(repo, minio, "bucket", viewing, tmp_path)
    assert first.stored == ["viewings/3030/7/IMG_0001.jpg", "viewings/3030/7/IMG_0002.png"]
    assert (first.skipped, first.failed, first.undated) == ([], [], ["IMG_0002.png"])
    assert {k: v[3] for k, v in minio.objects.items()} == {"viewings/3030/7/IMG_0001.jpg": "image/jpeg",
                                                           "viewings/3030/7/IMG_0002.png": "image/png"}
    assert repo.rows["viewings/3030/7/IMG_0001.jpg"] == datetime(2026, 12, 13, 11, 5, tzinfo=LOCAL_TIME)

    # Again, and after the house merged into another: the viewing holds both names.
    minio.objects.clear()
    again = await upload_photos(repo, minio, "bucket", {"id": 7, "dwelling_id": 1000}, tmp_path)
    assert (again.stored, again.skipped, minio.objects) == ([], ["IMG_0001.jpg", "IMG_0002.png"], {})


async def test_a_failed_photo_is_reported_and_the_rest_go_on(tmp_path: Path):
    for name in ("a.jpg", "b.jpg"):
        (tmp_path / name).write_bytes(jpeg())
    result = await upload_photos(Repo(), Minio(fail_on={"a.jpg"}), "bucket", {"id": 1, "dwelling_id": 2}, tmp_path)
    assert (result.stored, result.failed) == (["viewings/2/1/b.jpg"], [("a.jpg", "MinIO down")])


def test_a_photo_s_key():
    assert photo_key(3030, 7, "IMG_0001.jpg") == "viewings/3030/7/IMG_0001.jpg"


class Buckets:
    def __init__(self, exists=True, policy=None):
        self.exists, self.policy, self.made = exists, policy, []

    def bucket_exists(self, bucket):
        return self.exists

    def make_bucket(self, bucket):
        self.made.append(bucket)

    def get_bucket_policy(self, bucket):
        from minio.error import S3Error
        if self.policy is None:
            raise S3Error("NoSuchBucketPolicy", "none", bucket, "r", "h", None)
        return self.policy


def test_the_viewing_photos_bucket_is_made_private_or_refused():
    missing = Buckets(exists=False)
    ensure_private_bucket(missing, "viewing-photos")
    assert missing.made == ["viewing-photos"]
    ensure_private_bucket(Buckets(), "viewing-photos")                     # there, with no policy
    with pytest.raises(PublicBucket, match="viewing-photos has an access policy"):
        ensure_private_bucket(Buckets(policy='{"Statement": [{"Effect": "Allow", "Principal": "*"}]}'),
                              "viewing-photos")


@pytest.mark.parametrize("sent, name", [
    ("IMG_0001.jpg", "IMG_0001.jpg"),
    ("DCIM/Camera/IMG_0001.JPG", "IMG_0001.JPG"),
    ("C:\\Users\\me\\Viewing\\IMG_0002.jpeg", "IMG_0002.jpeg"),
    ("../../etc/passwd", None),
    (".hidden.jpg", None),
    ("notes.txt", None),
    ("", None),
    (None, None),
])
def test_a_sent_file_s_name(sent, name):
    assert file_name(sent) == name
