"""
Viewing photos for tests (FR-11.2): JPEG or PNG bytes with the EXIF
times a phone writes, and a MinIO client that keeps what it is given.
"""
import io

from PIL import Image


def jpeg(original=None, offset=None, changed=None, fmt="JPEG") -> bytes:
    """A small photo whose EXIF holds DateTimeOriginal, OffsetTimeOriginal
    and DateTime as given ("2026:12:13 11:05:00", "+01:00")."""
    exif = Image.Exif()
    if changed:
        exif[306] = changed
    ifd = {}
    if original:
        ifd[36867] = original
    if offset:
        ifd[36881] = offset
    if ifd:
        exif[0x8769] = ifd
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), "white").save(buf, fmt, exif=exif.tobytes())
    return buf.getvalue()


class Minio:
    """Keeps what is put; fails on the file names in fail_on."""

    def __init__(self, fail_on=()):
        self.objects, self.fail_on = {}, set(fail_on)

    def put_object(self, bucket, key, data, length, content_type):
        if key.rsplit("/", 1)[-1] in self.fail_on:
            raise RuntimeError("MinIO down")
        self.objects[key] = (bucket, data.read(), length, content_type)
