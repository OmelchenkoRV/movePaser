"""
manage_viewings.py against the test database (FR-11.6, AC-50): a viewing
added with a folder of photos, run again; findings recorded, changed,
dismissed and imported from a file.
"""
import json
from datetime import timedelta

import pytest

import manage_viewings as cli
from db.repositories.viewings import ViewingRepository
from tests.fixtures.viewing_photos import Minio, jpeg
from tests.integration.test_matching import IDS, _dwelling, _scraped, pool  # noqa: F401  (pool is a fixture)
from tests.integration.test_viewings import db  # noqa: F401  (db is a fixture)

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.asyncio]


@pytest.fixture
def minio(monkeypatch):
    store = Minio()
    monkeypatch.setattr(cli, "_minio", lambda: store)
    return store


async def run(*argv) -> int:
    return await cli.run(cli.build_parser().parse_args([str(a) for a in argv]))


async def test_ac50_a_viewing_with_a_folder_of_21_photos_run_twice(db, minio, tmp_path, capsys):  # noqa: F811
    a = IDS[0]
    await _scraped(db, a, "ITEST-M-ROMANS")
    for n in range(21):
        (tmp_path / f"2026121{n // 10}_14{n:02d}00.jpg").write_bytes(jpeg(f"2026:12:13 14:{n:02d}:00"))

    assert await run("add", a, "--date", "2026-12-13", "--impression", "maybe", "--photos", tmp_path) == 0
    assert "Photos: 21 stored, 0 held already, 0 failed" in capsys.readouterr().out
    assert await run("add", a, "--date", "2026-12-13", "--photos", tmp_path) == 0
    out = capsys.readouterr().out
    assert "is recorded already: adding the photos to it" in out and "Photos: 0 stored, 21 held already" in out

    repo = ViewingRepository(db)
    [viewing] = await repo.viewings(a)                                   # one viewing, on the listing's house
    assert viewing["dwelling_id"] == await _dwelling(db, a) and viewing["photos"] == 21
    photos = await repo.photos(viewing["id"])
    assert all(p["taken_at"] is not None for p in photos)
    assert sorted(minio.objects) == sorted(p["image_key"] for p in photos)
    assert all(k.startswith(f"viewings/{viewing['dwelling_id']}/{viewing['id']}/") for k in minio.objects)


async def test_findings_are_recorded_changed_dismissed_and_shown(db, minio, tmp_path, capsys):  # noqa: F811
    a = IDS[0]
    await _scraped(db, a, "ITEST-M-ROMANS")
    (tmp_path / "IMG_0001.jpg").write_bytes(jpeg("2026:12:13 11:05:00"))
    await run("add", a, "--date", "2026-12-13", "--photos", tmp_path)
    capsys.readouterr()

    assert await run("finding", a, "--category", "damp", "--severity", "moderate", "--description",
                     "Mould on the ceiling", "--room", "bathroom", "--cost", "300-800", "--photo", "IMG_0001.jpg") == 0
    [damp] = await ViewingRepository(db).findings(a)
    assert (damp["cost_low"], damp["cost_high"], len(damp["photo_ids"])) == (300, 800, 1)

    assert await run("change", damp["id"], "--cost", "1k-2k", "--specialist", "surveyor", "--status",
                     "confirmed") == 0
    assert await run("finding", a, "--category", "garden_fences", "--severity", "cosmetic", "--description",
                     "Fences down", "--cost", "2k") == 0
    fences = (await ViewingRepository(db).findings(a))[1]
    assert await run("dismiss", fences["id"]) == 0
    capsys.readouterr()

    assert await run("show", a) == 0
    out = capsys.readouterr().out
    assert "confirmed · moderate · damp · bathroom   £1,000–£2,000" in out
    assert "ask first: surveyor" in out and "photos: IMG_0001.jpg" in out
    assert "dismissed · cosmetic · garden_fences   £2,000" in out
    assert "Estimate: £1,000–£2,000 from 1 finding(s), PROVISIONAL" in out           # the fences are dismissed
    assert "surveyor to look first: Mould on the ceiling" in out
    assert await run("change", 2147483647, "--status", "fixed") == 1


async def test_an_assessment_file_is_imported_once_and_all_or_nothing(db, minio, tmp_path, capsys):  # noqa: F811
    a = IDS[0]
    await _scraped(db, a, "ITEST-M-ROMANS", ago=timedelta(days=1))
    photos = tmp_path / "photos"
    photos.mkdir()
    (photos / "20261205_144543.jpg").write_bytes(jpeg())
    await run("add", a, "--date", "2026-12-05", "--photos", photos)
    good = tmp_path / "assessment.json"
    good.write_text(json.dumps({"findings": [
        {"category": "damp", "severity": "moderate", "description": "Mould on the shower-room ceiling",
         "room": "bathroom", "cost": [300, 800], "photos": ["20261205_144543.jpg"]},
        {"category": "Garden and fences", "severity": "moderate", "description": "Fences down", "cost": 2000},
    ]}))
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps([
        {"category": "roof", "severity": "serious", "description": "Old felt flat roof", "cost": [3000, 6000]},
        {"category": "cracks", "severity": "serious", "description": "Hairline cracks", "photos": ["missing.jpg"]},
    ]))
    capsys.readouterr()

    assert await run("import", a, good, "--dry-run") == 0
    assert "would add 2" in capsys.readouterr().out
    assert await ViewingRepository(db).findings(a) == []

    assert await run("import", a, good) == 0
    assert "added 2, 0 held already" in capsys.readouterr().out
    damp, fences = await ViewingRepository(db).findings(a)
    assert (damp["room_kind"], len(damp["photo_ids"]), fences["category"]) == ("bathroom", 1, "garden_fences")

    assert await run("import", a, good) == 0                             # again: nothing new
    assert "added 0, 2 held already" in capsys.readouterr().out

    with pytest.raises(ValueError, match="No photo of this house's viewings is named missing.jpg"):
        await run("import", a, bad)                                      # a missing photo: none of it is stored
    assert len(await ViewingRepository(db).findings(a)) == 2
