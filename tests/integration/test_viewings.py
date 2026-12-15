"""
Viewings and findings on a house (FR-11.1 to FR-11.3, Alembic 046), and
how they follow it when dwellings merge (AC-52) or split.
"""
from datetime import date, datetime, timedelta, timezone

import asyncpg
import pytest

from db.repositories.dwellings import DwellingRepository
from db.repositories.viewings import NoHouse, ViewingRepository, photo_key
from tests.fixtures.viewing_photos import Minio, jpeg
from tests.integration.test_matching import IDS, _dwelling, _scraped, pool  # noqa: F401  (pool is a fixture)
from utils.viewing_photos import LOCAL_TIME, upload_photos

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.asyncio]

VIEWED_ON = date(2026, 12, 13)


@pytest.fixture
async def db(pool):  # noqa: F811
    async with pool.acquire() as conn:
        start = await conn.fetchval("SELECT COALESCE(max(id), 0) FROM dwellings")
    yield pool
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM findings WHERE dwelling_id > $1", start)
        await conn.execute("DELETE FROM viewings WHERE dwelling_id > $1", start)


async def _viewed(db, listing_id):
    """A viewing of the house of listing_id, with two photos and two findings."""
    repo = ViewingRepository(db)
    viewing = await repo.add_viewing(listing_id, VIEWED_ON, attendees="Both buyers", impression="maybe",
                                     notes="Garden faces north")
    key = photo_key(viewing["dwelling_id"], viewing["id"], "{}.jpg")
    taken = datetime(2026, 12, 13, 11, 5, tzinfo=timezone.utc)
    first = await repo.add_photo(viewing["id"], key.format("IMG_0001"), taken, "bathroom", "Ceiling stain")
    second = await repo.add_photo(viewing["id"], key.format("IMG_0002"), taken + timedelta(minutes=1))
    await repo.add_finding(listing_id, category="damp", severity="moderate", description="Mould on the ceiling",
                           fix="Extractor fan and treatment", cost_low=300, cost_high=800, room_kind="bathroom",
                           viewing_id=viewing["id"], photos=[first])
    await repo.add_finding(listing_id, category="garden_fences", severity="cosmetic", description="Fences down",
                           cost_low=1500, cost_high=3000)
    return viewing, [first, second]


async def test_a_viewing_and_its_photos_and_findings_are_the_house_s(db):
    a = IDS[0]
    await _scraped(db, a, "ITEST-M-ROMANS")
    viewing, (first, second) = await _viewed(db, a)
    repo = ViewingRepository(db)

    [listed] = await repo.viewings(a)
    assert (listed["id"], listed["listing_id"], listed["impression"], listed["photos"]) == (viewing["id"], a, "maybe", 2)
    assert viewing["dwelling_id"] == await _dwelling(db, a)

    photos = await repo.photos(viewing["id"])
    assert [p["id"] for p in photos] == [first, second]
    assert photos[0]["image_key"] == f"viewings/{viewing['dwelling_id']}/{viewing['id']}/IMG_0001.jpg"
    assert (photos[0]["room_kind"], photos[0]["caption"]) == ("bathroom", "Ceiling stain")
    # FR-11.6: storing a key again adds nothing.
    assert await repo.add_photo(viewing["id"], photos[0]["image_key"]) is None
    assert len(await repo.photos(viewing["id"])) == 2

    damp, fences = await repo.findings(a)
    assert (damp["category"], damp["cost_low"], damp["cost_high"], damp["status"], damp["photo_ids"]) == \
        ("damp", 300, 800, "open", [first])
    assert (fences["viewing_id"], fences["photo_ids"], fences["optional"]) == (None, [], False)


async def test_ac52_viewings_and_findings_move_to_the_house_that_stays(db):
    # A viewed house with findings, and a second agent's listing of it on another dwelling.
    a, b = IDS[0], IDS[1]
    await _scraped(db, a, "ITEST-M-ROMANS", ago=timedelta(days=2))
    await _scraped(db, b, "ITEST-M-DAVIS", ago=timedelta(days=1))
    older, newer = await _dwelling(db, a), await _dwelling(db, b)
    viewing, _ = await _viewed(db, b)
    assert viewing["dwelling_id"] == newer and await ViewingRepository(db).viewings(a) == []

    assert await DwellingRepository(db).confirm(a, b) == older      # the two dwellings merge

    repo = ViewingRepository(db)
    for listing_id in (a, b):                                       # both listings show them
        assert [v["id"] for v in await repo.viewings(listing_id)] == [viewing["id"]]
        assert [f["description"] for f in await repo.findings(listing_id)] == ["Mould on the ceiling", "Fences down"]
    async with db.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM viewings WHERE dwelling_id = $1", newer) == 0
        assert await conn.fetchval("SELECT count(*) FROM findings WHERE dwelling_id = $1", older) == 2


async def test_a_split_returns_a_viewing_with_its_findings_to_the_listing_it_was_booked_through(db):
    a, b = IDS[0], IDS[1]
    await _scraped(db, a, "ITEST-M-ROMANS", ago=timedelta(days=2))
    await _scraped(db, b, "ITEST-M-DAVIS", ago=timedelta(days=1))
    viewing, _ = await _viewed(db, b)
    houses = DwellingRepository(db)
    await houses.confirm(a, b)

    await houses.reject(a, b)                                       # the match is rejected: they split

    repo = ViewingRepository(db)
    assert [v["id"] for v in await repo.viewings(b)] == [viewing["id"]]
    assert await repo.viewings(a) == []
    # The finding made on that viewing goes with it; one of no viewing stays with the house that stayed.
    assert [f["description"] for f in await repo.findings(b)] == ["Mould on the ceiling"]
    assert [f["description"] for f in await repo.findings(a)] == ["Fences down"]


async def test_a_finding_is_changed_dismissed_and_given_its_photos(db):
    a = IDS[0]
    await _scraped(db, a, "ITEST-M-ROMANS")
    viewing, (first, second) = await _viewed(db, a)
    repo = ViewingRepository(db)
    damp, fences = await repo.findings(a)

    changed = await repo.update_finding(damp["id"], status="confirmed", cost_high=1200, specialist="surveyor",
                                        photos=[second])
    assert (changed["status"], changed["cost_low"], changed["cost_high"], changed["specialist"],
            changed["photo_ids"]) == ("confirmed", 300, 1200, "surveyor", [first, second])
    assert changed["updated_at"] >= damp["updated_at"]

    dismissed = await repo.update_finding(fences["id"], status="dismissed", optional=True)
    assert (dismissed["status"], dismissed["optional"]) == ("dismissed", True)
    assert await repo.update_finding(-1, status="fixed") is None

    single = await repo.add_finding(a, category="roof", severity="serious", description="Old felt flat roof",
                                    cost_high=5000)
    assert (single["cost_low"], single["cost_high"]) == (5000, 5000)       # one figure stands for both ends


@pytest.mark.parametrize("change, message", [
    ({"category": "rot"}, "Unknown category 'rot'"),
    ({"severity": "fatal"}, "Unknown severity 'fatal'"),
    ({"status": "closed"}, "Unknown status 'closed'"),
    ({"room_kind": "cellar"}, "Unknown room kind 'cellar'"),
    ({"cost_low": 900, "cost_high": 500}, "its low figure first"),
    ({"colour": "red"}, "A finding has no colour"),
])
async def test_a_finding_s_values_are_checked(db, change, message):
    a = IDS[0]
    await _scraped(db, a, "ITEST-M-ROMANS")
    await _viewed(db, a)
    repo = ViewingRepository(db)
    damp, _ = await repo.findings(a)
    with pytest.raises(ValueError, match=message):
        await repo.update_finding(damp["id"], **change)


async def test_photos_and_viewings_of_another_house_are_refused(db):
    a, b = IDS[0], IDS[1]
    await _scraped(db, a, "ITEST-M-ROMANS", building="Itest Heron Way")
    await _scraped(db, b, "ITEST-M-DAVIS", building="Itest Other Road")
    viewing_a, (photo_a, _) = await _viewed(db, a)
    repo = ViewingRepository(db)
    with pytest.raises(ValueError, match="Not photos of this house's viewings"):
        await repo.add_finding(b, category="cracks", severity="serious", description="Crack", photos=[photo_a])
    with pytest.raises(ValueError, match="is not of this house"):
        await repo.add_finding(b, category="cracks", severity="serious", description="Crack",
                               viewing_id=viewing_a["id"])
    assert await repo.findings(b) == []
    with pytest.raises(ValueError, match="Unknown impression"):
        await repo.add_viewing(a, VIEWED_ON, impression="yes")
    with pytest.raises(NoHouse):
        await repo.add_viewing("99999999", VIEWED_ON)


async def test_the_tables_refuse_what_the_repository_does(db):
    a = IDS[0]
    await _scraped(db, a, "ITEST-M-ROMANS")
    house = await _dwelling(db, a)
    async with db.acquire() as conn:
        for sql in ("INSERT INTO findings (dwelling_id, category, severity, description) VALUES ($1, 'rot', 'serious', 'x')",
                    "INSERT INTO findings (dwelling_id, category, severity, description, cost_low, cost_high) "
                    "VALUES ($1, 'roof', 'serious', 'x', 900, 500)",
                    "INSERT INTO viewings (dwelling_id, viewed_on, impression) VALUES ($1, now(), 'yes')"):
            with pytest.raises(asyncpg.CheckViolationError):
                await conn.execute(sql, house)


async def test_fr112_a_viewing_s_folder_is_uploaded_and_recorded_once(db, tmp_path):
    a, b = IDS[0], IDS[1]
    await _scraped(db, a, "ITEST-M-ROMANS", ago=timedelta(days=2))
    await _scraped(db, b, "ITEST-M-DAVIS", ago=timedelta(days=1))
    repo = ViewingRepository(db)
    viewing = await repo.add_viewing(b, VIEWED_ON)
    (tmp_path / "IMG_0001.jpg").write_bytes(jpeg("2026:12:13 11:05:00"))
    (tmp_path / "IMG_0002.jpg").write_bytes(jpeg())
    minio = Minio()

    result = await upload_photos(repo, minio, "bucket", viewing, tmp_path)
    assert len(result.stored) == 2 and result.undated == ["IMG_0002.jpg"]
    photos = await repo.photos(viewing["id"])
    assert [(p["image_key"].rsplit("/", 1)[-1], p["taken_at"]) for p in photos] == [
        ("IMG_0001.jpg", datetime(2026, 12, 13, 11, 5, tzinfo=LOCAL_TIME)), ("IMG_0002.jpg", None)]

    # The house merges into A's: the viewing, fetched again, has a new dwelling, and nothing is stored twice.
    await DwellingRepository(db).confirm(a, b)
    moved = await repo.viewing(viewing["id"])
    assert moved["dwelling_id"] == await _dwelling(db, a) != viewing["dwelling_id"]
    minio.objects.clear()
    again = await upload_photos(repo, minio, "bucket", moved, tmp_path)
    assert (again.stored, again.skipped, minio.objects) == ([], ["IMG_0001.jpg", "IMG_0002.jpg"], {})
    assert len(await repo.photos(viewing["id"])) == 2


async def test_fr118_what_an_email_card_shows_of_a_viewed_house(db):
    from db.repositories.viewings import viewing_summaries

    a, b, c = IDS[0], IDS[1], IDS[2]
    await _scraped(db, a, "ITEST-M-ROMANS", ago=timedelta(days=2))
    await _scraped(db, b, "ITEST-M-DAVIS", ago=timedelta(days=1))
    await _scraped(db, c, "ITEST-M-ROMANS", building="Itest Other Road")
    await DwellingRepository(db).confirm(a, b)
    repo = ViewingRepository(db)
    await repo.add_viewing(a, date(2026, 12, 5), impression="maybe")
    await repo.add_viewing(b, VIEWED_ON, impression="go_on")
    await repo.add_finding(a, category="roof", severity="moderate", description="Worn felt", cost_low=3000,
                           cost_high=5000)
    await repo.add_finding(a, category="cracks", severity="deal_breaker", description="Subsidence")
    await repo.add_finding(a, category="windows", severity="serious", description="Blown units", cost_low=2000,
                           cost_high=4000, status="dismissed")

    async with db.acquire() as conn:
        found = await viewing_summaries(conn, [a, b, c])
    assert set(found) == {a, b}                                         # c's house was never viewed
    card = found[b]
    assert (card["last_viewed"], card["impression"], card["viewings"]) == (VIEWED_ON, "go_on", 2)
    assert [f["description"] for f in card["findings"]] == ["Subsidence", "Worn felt"]   # gravest first, dismissed out
    assert card["deal_breakers"] == ["Subsidence"]
    assert (card["estimate"]["low"], card["estimate"]["high"], card["estimate"]["provisional"]) == (3000, 5000, True)
    from workers.email.models import ChangeType, PropertySnapshot
    from workers.email.repositories import PropertyRepository
    snapshot = PropertySnapshot(snapshot_id=1, listing_id=a, url="https://example", price=300000, bedrooms="3",
                                property_type="Semi-detached house", offer_type="For sale", status=None,
                                display_address="Itest", description="", added_on=None, reduced_on=None,
                                created_at=datetime.now(), change_type=ChangeType.NEW)
    async with db.acquire() as conn:
        await PropertyRepository(conn)._mark_viewed([snapshot])
    assert snapshot.viewing_badge_text == "VIEWED 13 DEC · DEAL-BREAKER"
    assert snapshot.viewing_lines[:3] == ["Viewed 13 Dec 2026 · go on · 2 viewings",
                                          "Estimate: £3,000–£5,000 · provisional", "Deal-breaker: Subsidence"]
