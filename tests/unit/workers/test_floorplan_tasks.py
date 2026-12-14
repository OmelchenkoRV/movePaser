"""
Unit tests for workers/floorplan_tasks.py (FR-7.15, FR-7.16, FR-7.19,
FR-7.21): floorplans are downloaded and put in MinIO under
floorplans/<listing_id>/, each with its wall map, floor area and rooms; a
failed or non-image download is skipped. No network: httpx gets a mock
transport and MinIO a recorder. OCR is stood in for here
(tests/unit/utils/test_floorplan_area.py and test_floorplan_rooms.py run
it).
"""
import httpx
import pytest

import utils.floorplan_area as floorplan_area
import utils.floorplan_rooms as floorplan_rooms
import workers.floorplan_tasks as tasks
from tests.fixtures.floorplans import encoded, plan
from utils.floorplan_area import FloorArea
from utils.floorplan_rooms import PlanRooms, Room
from utils.floorplan_walls import wall_map
from utils.floorplans import StoredPlan

pytestmark = pytest.mark.unit

GOOD = "https://media.rightmove.co.uk/property-floorplan/1/100/aaaa.png"
GONE = "https://media.rightmove.co.uk/property-floorplan/1/100/bbbb.jpeg"
PDF = "https://media.rightmove.co.uk/property-floorplan/1/100/cccc.png"
ODD = "https://media.rightmove.co.uk/property-floorplan/1/100/dddd.png"
PLAN = encoded(plan())
KITCHEN = Room("Kitchen", "kitchen", 0.25, 0.3, None, (4.27, 3.66), "ground")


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
    monkeypatch.setattr(floorplan_area, "read_area", lambda data: FloorArea(874, "TOTAL"))
    monkeypatch.setattr(floorplan_rooms, "read_rooms", lambda data: PlanRooms([KITCHEN], ["ground"]))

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


def test_stores_each_plan_under_its_own_prefix_with_its_wall_map_area_and_rooms(minio):
    stored, failed = tasks.download_floorplans("100", [GOOD])

    assert stored == [StoredPlan("floorplans/100/aaaa.png", GOOD, wall_map(PLAN), 874, "TOTAL", [KITCHEN.as_json()],
                                 False)]
    assert KITCHEN.as_json() == {"name": "Kitchen", "kind": "kitchen", "x": 0.25, "y": 0.3, "number": None,
                                 "size_m": [4.27, 3.66], "floor": "ground"}
    assert failed == 0
    assert minio.objects == {"floorplans/100/aaaa.png": (PLAN, len(PLAN), "image/png")}


def test_a_plan_that_cannot_be_mapped_is_stored_without_a_map(minio, caplog):
    stored, failed = tasks.download_floorplans("100", [ODD])

    assert [plan[:3] for plan in stored] == [("floorplans/100/dddd.png", ODD, None)] and failed == 0
    assert any("Could not map the floorplan's walls" in r.getMessage() for r in caplog.records)


def test_a_plan_whose_area_cannot_be_read_is_stored_without_one(minio, monkeypatch, caplog):
    def fail(data):
        raise RuntimeError("tesseract is not installed")
    monkeypatch.setattr(floorplan_area, "read_area", fail)
    stored, failed = tasks.download_floorplans("100", [GOOD])

    assert stored == [StoredPlan("floorplans/100/aaaa.png", GOOD, wall_map(PLAN), None, None,
                                 [KITCHEN.as_json()])] and failed == 0
    assert any(r.getMessage() == "Could not read the floorplan's floor area" for r in caplog.records)


def test_a_plan_whose_rooms_cannot_be_read_is_stored_without_them(minio, monkeypatch, caplog):
    def fail(data):
        raise RuntimeError("tesseract is not installed")
    monkeypatch.setattr(floorplan_rooms, "read_rooms", fail)
    [stored], failed = tasks.download_floorplans("100", [GOOD])
    assert (stored.area_sqft, stored.rooms, failed) == (874, None, 0)
    assert any(r.getMessage() == "Could not read the floorplan's rooms" for r in caplog.records)


def test_a_plan_that_names_no_room_is_stored_with_none(minio, monkeypatch, caplog):
    caplog.set_level("INFO")
    monkeypatch.setattr(floorplan_rooms, "read_rooms", lambda data: PlanRooms(problem="no room name read"))
    [stored], _ = tasks.download_floorplans("100", [GOOD])
    assert stored.rooms == []
    assert any(r.getMessage() == "Floorplan names no room" for r in caplog.records)


def test_a_plan_that_gives_no_area_is_logged(minio, monkeypatch, caplog):
    caplog.set_level("INFO")
    monkeypatch.setattr(floorplan_area, "read_area", lambda data: FloorArea(problem="no total printed"))
    [stored], _ = tasks.download_floorplans("100", [GOOD])

    assert (stored.area_sqft, stored.area_source, stored.area_excludes_garage) == (None, None, None)
    assert any(r.getMessage() == "Floorplan gives no floor area" for r in caplog.records)


def test_a_total_stated_without_its_garage_is_stored_as_such(minio, monkeypatch):
    monkeypatch.setattr(floorplan_area, "read_area",
                        lambda data: FloorArea(1018, "TOTAL", excludes_garage=True, garage_sqft=152))
    [stored], _ = tasks.download_floorplans("100", [GOOD])
    assert (stored.area_sqft, stored.area_excludes_garage, stored.area_garage_sqft) == (1018, True, 152)


def test_a_total_with_the_parts_printed_apart_is_stored(minio, monkeypatch):
    monkeypatch.setattr(floorplan_area, "read_area", lambda data: FloorArea(814, "TOTAL", with_parts_sqft=1171))
    [stored], _ = tasks.download_floorplans("100", [GOOD])
    assert (stored.area_sqft, stored.area_with_parts_sqft) == (814, 1171)


def test_a_failed_or_non_image_download_is_skipped(minio, caplog):
    stored, failed = tasks.download_floorplans("100", [GONE, PDF, GOOD])

    assert [row[:2] for row in stored] == [("floorplans/100/aaaa.png", GOOD)]
    assert failed == 2
    assert list(minio.objects) == ["floorplans/100/aaaa.png"]
    assert any(r.getMessage() == "Floorplan is not an image; skipped" for r in caplog.records)


def test_a_minio_failure_stores_nothing(minio):
    minio.fail = True
    assert tasks.download_floorplans("100", [GOOD]) == ([], 1)
