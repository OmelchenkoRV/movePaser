"""
Unit tests for workers/floorplan_tasks.py (FR-7.15, FR-7.16): floorplans
are downloaded and put in MinIO under floorplans/<listing_id>/, each with
its wall map; a failed or non-image download is skipped. No network: httpx gets a mock transport and
MinIO a recorder.
"""
import httpx
import pytest

import workers.floorplan_tasks as tasks
from tests.fixtures.floorplans import encoded, plan
from utils.floorplan_walls import wall_map

pytestmark = pytest.mark.unit

GOOD = "https://media.rightmove.co.uk/property-floorplan/1/100/aaaa.png"
GONE = "https://media.rightmove.co.uk/property-floorplan/1/100/bbbb.jpeg"
PDF = "https://media.rightmove.co.uk/property-floorplan/1/100/cccc.png"
ODD = "https://media.rightmove.co.uk/property-floorplan/1/100/dddd.png"
PLAN = encoded(plan())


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
            return httpx.Response(200, content=PLAN, headers={"content-type": "image/png"})
        if url == ODD:
            return httpx.Response(200, content=b"not a picture", headers={"content-type": "image/png"})
        if url == PDF:
            return httpx.Response(200, content=b"%PDF", headers={"content-type": "application/pdf"})
        return httpx.Response(404)

    real_client = httpx.Client
    monkeypatch.setattr(tasks.httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(handler)))
    return store


def test_stores_each_plan_under_its_own_prefix_with_its_wall_map(minio):
    stored, failed = tasks.download_floorplans("100", [GOOD])

    assert stored == [("floorplans/100/aaaa.png", GOOD, wall_map(PLAN))]
    assert failed == 0
    assert minio.objects == {"floorplans/100/aaaa.png": (PLAN, len(PLAN), "image/png")}


def test_a_plan_that_cannot_be_mapped_is_stored_without_a_map(minio, caplog):
    stored, failed = tasks.download_floorplans("100", [ODD])

    assert stored == [("floorplans/100/dddd.png", ODD, None)] and failed == 0
    assert any("Could not map the floorplan's walls" in r.getMessage() for r in caplog.records)


def test_a_failed_or_non_image_download_is_skipped(minio, caplog):
    stored, failed = tasks.download_floorplans("100", [GONE, PDF, GOOD])

    assert [row[:2] for row in stored] == [("floorplans/100/aaaa.png", GOOD)]
    assert failed == 2
    assert list(minio.objects) == ["floorplans/100/aaaa.png"]
    assert any(r.getMessage() == "Floorplan is not an image; skipped" for r in caplog.records)


def test_a_minio_failure_stores_nothing(minio):
    minio.fail = True
    assert tasks.download_floorplans("100", [GOOD]) == ([], 1)
