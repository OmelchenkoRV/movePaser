"""
Unit tests for workers/floorplan_tasks.py (FR-7.15): floorplans are
downloaded and put in MinIO under floorplans/<listing_id>/; a failed or
non-image download is skipped. No network: httpx gets a mock transport and
MinIO a recorder.
"""
import httpx
import pytest

import workers.floorplan_tasks as tasks

pytestmark = pytest.mark.unit

GOOD = "https://media.rightmove.co.uk/property-floorplan/1/100/aaaa.png"
GONE = "https://media.rightmove.co.uk/property-floorplan/1/100/bbbb.jpeg"
PDF = "https://media.rightmove.co.uk/property-floorplan/1/100/cccc.png"


class Minio:
    def __init__(self, fail=False):
        self.objects, self.fail = {}, fail

    def put_object(self, bucket, key, data, length, content_type):
        if self.fail:
            raise RuntimeError("MinIO down")
        self.objects[key] = (data.read(), length, content_type)


@pytest.fixture
def minio(monkeypatch):
    store = Minio()
    monkeypatch.setattr(tasks, "get_minio_client", lambda: store)
    monkeypatch.setattr(tasks, "ensure_bucket_exists", lambda: None)

    def handler(request):
        url = str(request.url)
        if url == GOOD:
            return httpx.Response(200, content=b"PNGDATA", headers={"content-type": "image/png"})
        if url == PDF:
            return httpx.Response(200, content=b"%PDF", headers={"content-type": "application/pdf"})
        return httpx.Response(404)

    real_client = httpx.Client
    monkeypatch.setattr(tasks.httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(handler)))
    return store


def test_stores_each_plan_under_its_own_prefix(minio):
    stored, failed = tasks.download_floorplans("100", [GOOD])

    assert stored == [("floorplans/100/aaaa.png", GOOD)]
    assert failed == 0
    assert minio.objects == {"floorplans/100/aaaa.png": (b"PNGDATA", 7, "image/png")}


def test_a_failed_or_non_image_download_is_skipped(minio, caplog):
    stored, failed = tasks.download_floorplans("100", [GONE, PDF, GOOD])

    assert stored == [("floorplans/100/aaaa.png", GOOD)]
    assert failed == 2
    assert list(minio.objects) == ["floorplans/100/aaaa.png"]
    assert any(r.getMessage() == "Floorplan is not an image; skipped" for r in caplog.records)


def test_a_minio_failure_stores_nothing(minio):
    minio.fail = True
    assert tasks.download_floorplans("100", [GOOD]) == ([], 1)
