"""
The finding routes against the test database (FR-11.9): a finding is
recorded on the house with the photos that show it, changed and
dismissed, an assessment is imported all at once or not at all, and
nothing is written without the token.
"""
from datetime import timedelta

import pytest

from db.repositories.dwellings import DwellingRepository
from db.repositories.viewings import ViewingRepository
from tests.fixtures.viewing_photos import jpeg
from tests.integration.test_api_viewings import AUTH, _files, _viewing, api, minio  # noqa: F401  (fixtures)
from tests.integration.test_matching import IDS, _scraped, pool  # noqa: F401  (pool is a fixture)
from tests.integration.test_viewings import db  # noqa: F401  (db is a fixture)

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.asyncio]


async def _house_with_photos(api, db):  # noqa: F811
    """A viewed house with two photos: (viewing, [photo ids])."""
    await _scraped(db, IDS[0], "ITEST-M-ROMANS")
    viewing = await _viewing(api, IDS[0])
    url = f"/api/viewings/{viewing['id']}/photos"
    await api.post(url, files=_files(("IMG_0001.jpg", jpeg()), ("IMG_0002.jpg", jpeg())), headers=AUTH)
    return viewing, [p["id"] for p in (await api.get(url, headers=AUTH)).json()["photos"]]


ROOF = {"category": "roof", "severity": "serious", "description": "Slipped tiles over the bay", "room_kind": "loft",
        "cost_low": 400, "cost_high": 900, "specialist": "roofer"}


async def test_a_finding_is_recorded_with_its_photos_and_counted_in_the_estimate(api, db):  # noqa: F811
    viewing, (first, second) = await _house_with_photos(api, db)
    body = {"listing_id": IDS[0], **ROOF, "viewing_id": viewing["id"], "photos": ["IMG_0002.jpg", first]}

    assert (await api.post("/api/findings", json=body)).status_code == 401
    assert await ViewingRepository(db).findings(IDS[0]) == []

    r = await api.post("/api/findings", json=body, headers=AUTH)
    assert r.status_code == 201
    finding = r.json()
    assert {k: finding[k] for k in (*ROOF, "viewing_id", "photos", "optional", "status")} == {
        **ROOF, "viewing_id": viewing["id"], "photos": [first, second], "optional": False, "status": "open"}

    one_figure = {"listing_id": IDS[0], "category": "garden_fences", "severity": "moderate",
                  "description": "Fences down", "cost_low": 2000}
    assert (await api.post("/api/findings", json=one_figure, headers=AUTH)).json()["cost_high"] == 2000

    # Listed, with the estimate, through any listing of the house.
    await _scraped(db, IDS[1], "ITEST-M-DAVIS", ago=timedelta(days=1))
    await DwellingRepository(db).confirm(IDS[0], IDS[1])
    listed = await api.get("/api/findings", params={"listing_id": IDS[1]}, headers=AUTH)
    assert listed.status_code == 200
    assert [f["description"] for f in listed.json()["findings"]] == ["Slipped tiles over the bay", "Fences down"]
    assert listed.json()["estimate"] == {
        "low": 2400, "high": 2900, "findings": 2, "provisional": True,
        "why": ["roofer to look first: Slipped tiles over the bay", "serious: Slipped tiles over the bay"]}


async def test_a_finding_s_refusals(api, db):  # noqa: F811
    viewing, (first, _) = await _house_with_photos(api, db)
    await _scraped(db, IDS[2], "ITEST-M-DAVIS", building="Itest Other Road")
    elsewhere = await _viewing(api, IDS[2])

    def post(**changes):
        return api.post("/api/findings", json={"listing_id": IDS[0], **ROOF, **changes}, headers=AUTH)

    unknown = await post(listing_id="99999999")
    assert (unknown.status_code, unknown.json()["outcome"]) == (404, "no_house")
    for changes, detail in [
        ({"photos": ["IMG_0009.jpg"]}, "No photo of this house's viewings is named IMG_0009.jpg"),
        ({"viewing_id": elsewhere["id"]}, f"Viewing {elsewhere['id']} is not of this house"),
        ({"cost_low": 900, "cost_high": 400}, "its low figure first"),
        ({"room_kind": "cellar"}, "Unknown room kind 'cellar'"),
    ]:
        r = await post(**changes)
        assert (r.status_code, r.json()["outcome"]) == (422, "invalid"), changes
        assert detail in r.json()["detail"]
    for changes in ({"category": "Roof"}, {"severity": "bad"}, {"description": ""}, {"cost_low": -1},
                    {"colour": "red"}, {"photos": [True]}):
        assert (await post(**changes)).status_code == 422, changes
    listed = await api.get("/api/findings", params={"listing_id": "99999999"}, headers=AUTH)
    assert (listed.status_code, listed.json()["outcome"]) == (404, "no_house")
    assert await ViewingRepository(db).findings(IDS[0]) == []


async def test_a_finding_is_changed_dismissed_and_given_photos(api, db):  # noqa: F811
    viewing, (first, second) = await _house_with_photos(api, db)
    finding = (await api.post("/api/findings", json={"listing_id": IDS[0], **ROOF, "photos": [first]},
                              headers=AUTH)).json()
    url = f"/api/findings/{finding['id']}"

    assert (await api.patch(url, json={"severity": "moderate"})).status_code == 401
    r = await api.patch(url, json={"severity": "moderate", "specialist": None, "cost_high": 1200,
                                   "photos": ["IMG_0002.jpg"]}, headers=AUTH)
    assert r.status_code == 200
    assert {k: r.json()[k] for k in ("severity", "specialist", "cost_low", "cost_high", "photos", "room_kind")} == {
        "severity": "moderate", "specialist": None, "cost_low": 400, "cost_high": 1200, "photos": [first, second],
        "room_kind": "loft"}
    estimate = (await api.get("/api/findings", params={"listing_id": IDS[0]}, headers=AUTH)).json()["estimate"]
    assert (estimate["low"], estimate["high"], estimate["provisional"]) == (400, 1200, False)

    r = await api.patch(url, json={"status": "dismissed"}, headers=AUTH)
    assert r.json()["status"] == "dismissed"
    listed = (await api.get("/api/findings", params={"listing_id": IDS[0]}, headers=AUTH)).json()
    assert [f["status"] for f in listed["findings"]] == ["dismissed"]
    assert listed["estimate"] == {"low": 0, "high": 0, "findings": 0, "provisional": False, "why": []}

    for body, detail in [({}, "Nothing to change"), ({"category": None}, "cannot be without its category"),
                         ({"description": "  "}, "cannot be without its description"),
                         ({"cost_low": 5000}, "its low figure first"), ({"photos": [2_147_483_647]}, "Not photos")]:
        r = await api.patch(url, json=body, headers=AUTH)
        assert (r.status_code, r.json()["outcome"]) == (422, "invalid"), body
        assert detail in r.json()["detail"]
    missing = await api.patch("/api/findings/2147483647", json={"status": "fixed"}, headers=AUTH)
    assert (missing.status_code, missing.json()["outcome"]) == (404, "finding_not_found")
    assert (await api.patch(url, json={"status": "gone"}, headers=AUTH)).status_code == 422


ASSESSMENT = [
    {"category": "Garden and fences", "severity": "moderate", "description": "Fences down", "cost": [1500, 2500]},
    {"category": "damp", "severity": "deal-breaker", "description": "Rising damp in the back wall",
     "room": "kitchen", "cost": {"low": 3000, "high": 6000}, "photos": ["IMG_0001.jpg"]},
]


async def test_an_assessment_is_imported_once_and_all_or_nothing(api, db):  # noqa: F811
    viewing, (first, _) = await _house_with_photos(api, db)
    body = {"listing_id": IDS[0], "viewing": viewing["id"], "findings": ASSESSMENT}

    assert (await api.post("/api/findings/import", json=body)).status_code == 401

    dry = await api.post("/api/findings/import", params={"dry_run": "true"}, json=body, headers=AUTH)
    assert dry.status_code == 200
    assert (dry.json()["dry_run"], len(dry.json()["added"])) == (True, 2)
    assert await ViewingRepository(db).findings(IDS[0]) == []

    r = await api.post("/api/findings/import", json=body, headers=AUTH)
    assert r.status_code == 201
    added = r.json()["added"]
    assert [(f["category"], f["severity"], f["cost_low"], f["cost_high"], f["viewing_id"], f["photos"])
            for f in added] == [("garden_fences", "moderate", 1500, 2500, viewing["id"], []),
                                ("damp", "deal_breaker", 3000, 6000, viewing["id"], [first])]

    again = await api.post("/api/findings/import", json=body, headers=AUTH)
    assert (again.status_code, again.json()["added"]) == (200, [])
    assert again.json()["skipped"] == [{"category": "garden_fences", "description": "Fences down"},
                                       {"category": "damp", "description": "Rising damp in the back wall"}]

    bad = {**body, "findings": [{"category": "trees", "severity": "cosmetic", "description": "Overhanging oak"},
                                {"category": "roof", "severity": "awful", "description": "Moss"},
                                {"category": "windows", "severity": "moderate", "description": "Rotten sills",
                                 "photos": ["IMG_0009.jpg"]}]}
    r = await api.post("/api/findings/import", json=bad, headers=AUTH)
    assert (r.status_code, r.json()["outcome"]) == (422, "invalid")
    assert r.json()["detail"].startswith("finding 2: Unknown severity 'awful'")
    del bad["findings"][1]
    r = await api.post("/api/findings/import", json=bad, headers=AUTH)       # a photo it cannot find: none stored
    assert (r.status_code, r.json()["outcome"]) == (422, "invalid")
    assert len(await ViewingRepository(db).findings(IDS[0])) == 2

    unknown = await api.post("/api/findings/import", json={**body, "listing_id": "99999999"}, headers=AUTH)
    assert (unknown.status_code, unknown.json()["outcome"]) == (404, "no_house")
    empty = await api.post("/api/findings/import", json={**body, "findings": []}, headers=AUTH)
    assert empty.status_code == 422
