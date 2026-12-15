"""
The viewing routes against the test database (FR-11.9): a viewing is
recorded on the house, its photos are uploaded to the private bucket
once, and nothing is written without the token.
"""
from datetime import datetime, timedelta

import httpx
import pytest

from api import viewings as routes
from api.app import create_app
from api.settings import ApiSettings
from db.repositories.dwellings import DwellingRepository
from db.repositories.viewings import ViewingRepository
from tests.fixtures.viewing_photos import Minio, jpeg
from tests.integration.test_matching import IDS, _scraped, pool  # noqa: F401  (pool is a fixture)
from tests.integration.test_viewings import db  # noqa: F401  (db is a fixture)
from utils.viewing_photos import LOCAL_TIME

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.asyncio]

TOKEN = "v" * 64
AUTH = {"Authorization": f"Bearer {TOKEN}"}
BUCKET = "viewing-photos"


@pytest.fixture
def minio(monkeypatch):
    store = Minio()
    monkeypatch.setattr(routes, "get_photo_store", lambda: (store, BUCKET))
    return store


@pytest.fixture
async def api(db, minio):  # noqa: F811
    app = create_app(ApiSettings(token=TOKEN))
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app, client=("203.0.113.9", 50000))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield client


def _files(*names_and_data):
    return [("files", (name, data, "image/jpeg")) for name, data in names_and_data]


async def _viewing(api, listing_id):
    r = await api.post("/api/viewings", json={"listing_id": listing_id, "viewed_on": "2026-12-13"}, headers=AUTH)
    assert r.status_code == 201
    return r.json()


async def test_a_viewing_is_recorded_on_the_house_and_listed_by_any_of_its_listings(api, db):  # noqa: F811
    a, b = IDS[0], IDS[1]
    await _scraped(db, a, "ITEST-M-ROMANS", ago=timedelta(days=2))
    await _scraped(db, b, "ITEST-M-DAVIS", ago=timedelta(days=1))
    request = {"listing_id": b, "viewed_on": "2026-12-13", "attendees": "Both buyers", "impression": "maybe",
               "notes": "Garden faces north"}

    refused = await api.post("/api/viewings", json=request)
    assert refused.status_code == 401
    assert await ViewingRepository(db).viewings(b) == []

    r = await api.post("/api/viewings", json=request, headers=AUTH)
    assert r.status_code == 201
    viewing = r.json()
    assert {k: viewing[k] for k in ("listing_id", "viewed_on", "impression", "photos")} == \
        {"listing_id": b, "viewed_on": "2026-12-13", "impression": "maybe", "photos": 0}

    await DwellingRepository(db).confirm(a, b)
    listed = await api.get("/api/viewings", params={"listing_id": a}, headers=AUTH)
    assert listed.status_code == 200
    assert [v["id"] for v in listed.json()["viewings"]] == [viewing["id"]]


async def test_a_viewing_s_refusals(api, db):  # noqa: F811
    await _scraped(db, IDS[0], "ITEST-M-ROMANS")
    unknown = await api.post("/api/viewings", json={"listing_id": "99999999", "viewed_on": "2026-12-13"}, headers=AUTH)
    assert (unknown.status_code, unknown.json()["outcome"]) == (404, "no_house")
    bad = await api.post("/api/viewings", json={"listing_id": IDS[0], "viewed_on": "2026-12-13", "impression": "yes"},
                         headers=AUTH)
    assert bad.status_code == 422
    listed = await api.get("/api/viewings", params={"listing_id": "99999999"}, headers=AUTH)
    assert (listed.status_code, listed.json()["outcome"]) == (404, "no_house")


async def test_photos_are_uploaded_once_to_the_private_bucket(api, db, minio):  # noqa: F811
    await _scraped(db, IDS[0], "ITEST-M-ROMANS")
    viewing = await _viewing(api, IDS[0])
    url = f"/api/viewings/{viewing['id']}/photos"
    files = _files(("IMG_0001.jpg", jpeg("2026:12:13 11:05:00")), ("IMG_0002.jpg", jpeg()), ("notes.txt", b"text"))

    assert (await api.post(url, files=files)).status_code == 401
    assert minio.objects == {}

    r = await api.post(url, files=files, headers=AUTH)
    assert r.status_code == 201
    assert r.json() == {"viewing_id": viewing["id"], "stored": ["IMG_0001.jpg", "IMG_0002.jpg"], "skipped": [],
                        "failed": [{"file": "notes.txt", "detail": "Not a photo: JPEG, PNG, WebP or HEIC"}],
                        "undated": ["IMG_0002.jpg"]}
    prefix = f"viewings/{viewing['dwelling_id']}/{viewing['id']}/"
    assert {k: v[0] for k, v in minio.objects.items()} == {prefix + "IMG_0001.jpg": BUCKET,
                                                           prefix + "IMG_0002.jpg": BUCKET}

    photos = await api.get(url, headers=AUTH)
    assert photos.status_code == 200
    listed = photos.json()["photos"]
    assert [(p["file"], p["taken_at"]) for p in listed] == [
        ("IMG_0001.jpg", datetime(2026, 12, 13, 11, 5, tzinfo=LOCAL_TIME).isoformat().replace("+00:00", "Z")),
        ("IMG_0002.jpg", None)]
    assert not any("url" in p or "key" in p for p in listed)

    minio.objects.clear()
    again = await api.post(url, files=files[:2], headers=AUTH)
    assert (again.status_code, again.json()["stored"], again.json()["skipped"]) == \
        (200, [], ["IMG_0001.jpg", "IMG_0002.jpg"])
    assert minio.objects == {}
    assert (await api.get("/api/viewings", params={"listing_id": IDS[0]}, headers=AUTH)).json()["viewings"][0][
        "photos"] == 2


async def test_an_upload_s_refusals(api, db, monkeypatch):  # noqa: F811
    await _scraped(db, IDS[0], "ITEST-M-ROMANS")
    viewing = await _viewing(api, IDS[0])
    url = f"/api/viewings/{viewing['id']}/photos"

    missing = await api.post("/api/viewings/2147483647/photos", files=_files(("a.jpg", jpeg())), headers=AUTH)
    assert (missing.status_code, missing.json()["outcome"]) == (404, "viewing_not_found")

    many = await api.post(url, files=_files(*[(f"{n}.jpg", jpeg()) for n in range(routes.MAX_PHOTOS + 1)]),
                          headers=AUTH)
    assert (many.status_code, many.json()["outcome"]) == (422, "invalid")

    monkeypatch.setattr(routes, "MAX_PHOTO_MB", 0)
    large = await api.post(url, files=_files(("big.jpg", jpeg())), headers=AUTH)
    assert (large.status_code, large.json()["failed"]) == (200, [{"file": "big.jpg", "detail": "Larger than 0 MB"}])

    def unavailable():
        raise RuntimeError("Bucket viewing-photos has an access policy; viewing photos must stay private")

    monkeypatch.setattr(routes, "get_photo_store", unavailable)
    down = await api.post(url, files=_files(("a.jpg", jpeg())), headers=AUTH)
    assert (down.status_code, down.json()["outcome"]) == (503, "storage_unavailable")
    assert await ViewingRepository(db).photos(viewing["id"]) == []


async def test_a_photo_is_given_its_room_and_caption(api, db):  # noqa: F811
    await _scraped(db, IDS[0], "ITEST-M-ROMANS")
    viewing = await _viewing(api, IDS[0])
    url = f"/api/viewings/{viewing['id']}/photos"
    await api.post(url, files=_files(("IMG_0001.jpg", jpeg()), ("IMG_0002.jpg", jpeg())), headers=AUTH)
    first, second = [p["id"] for p in (await api.get(url, headers=AUTH)).json()["photos"]]

    body = {"room_kind": "bathroom", "caption": "Stain on the ceiling above the shower"}
    assert (await api.patch(f"{url}/{first}", json=body)).status_code == 401
    r = await api.patch(f"{url}/{first}", json=body, headers=AUTH)
    assert r.status_code == 200
    assert {k: r.json()[k] for k in ("id", "file", "room_kind", "caption")} == {
        "id": first, "file": "IMG_0001.jpg", **body}

    # A field left out stays; null clears one.
    r = await api.patch(f"{url}/{first}", json={"caption": None}, headers=AUTH)
    assert (r.json()["room_kind"], r.json()["caption"]) == ("bathroom", None)
    listed = (await api.get(url, headers=AUTH)).json()["photos"]
    assert [(p["id"], p["room_kind"]) for p in listed] == [(first, "bathroom"), (second, None)]

    outside = await api.patch(f"{url}/{second}", json={"room_kind": "garden", "caption": "Open pond"}, headers=AUTH)
    assert (outside.status_code, outside.json()["room_kind"]) == (200, "garden")
    unknown = await api.patch(f"{url}/{second}", json={"room_kind": "cellar"}, headers=AUTH)
    assert (unknown.status_code, unknown.json()["outcome"]) == (422, "invalid")
    assert "Unknown room kind 'cellar'" in unknown.json()["detail"]
    empty = await api.patch(f"{url}/{second}", json={}, headers=AUTH)
    assert (empty.status_code, empty.json()["outcome"]) == (422, "invalid")
    other = await api.patch(f"/api/viewings/{viewing['id']}/photos/2147483647", json=body, headers=AUTH)
    assert (other.status_code, other.json()["outcome"]) == (404, "photo_not_found")
    extra = await api.patch(f"{url}/{second}", json={"colour": "red"}, headers=AUTH)
    assert extra.status_code == 422
