"""
Matching, merging and splitting dwellings against the test database
(FR-4, FR-8.3 to FR-8.15, FR-1.6, FR-1.7, FR-5.8, FR-6.3): AC-5, AC-17,
AC-18, AC-22, AC-31, AC-32 and AC-45, the dwellings CLI, the relation badges,
the per-house analytics views and the verdicts.
"""
from datetime import timedelta
from pathlib import Path

import asyncpg
import pytest

import manage_dwellings as cli
from db.config import DB_CONFIG
from db.matching import match_new_listing
from db.repositories.dwellings import DwellingRepository, HouseNumbersDiffer, MarkedNeighbours
from db.repositories.listings import CREATED, ListingRepository
from db.repositories.matches import MatchRepository
from db.repositories.neighbours import NEIGHBOUR
from db.repositories.relations import DUPLICATE_LISTING, POSSIBLE_MATCH, RELISTED, relations_with_sources
from db.repositories.verdicts import CHANGED, CLEARED, REJECT, SET, VerdictRepository
from db.repositories.watchlist import WatchlistRepository
from workers.email.repositories import PropertyRepository
from workers.push.ntfy import PublishResult
from workers.push.step import PushSettings, run_push_step

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.asyncio]

IDS = [f"994000{n:02d}" for n in range(1, 21)]
BRANCHES = {"ITEST-M-ROMANS": "Romans, Reading", "ITEST-M-DAVIS": "Davis Tate, Reading"}
TERRACED = 1
REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
async def pool():
    pool = await asyncpg.create_pool(**DB_CONFIG, min_size=1, max_size=3)
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM watchlist WHERE active") == 0, \
            "another watch is active in the test database"
        start = await conn.fetchval("SELECT COALESCE(max(id), 0) FROM dwellings")
        address_start = await conn.fetchval("SELECT COALESCE(max(id), 0) FROM addresses")
    try:
        yield pool
    finally:
        async with pool.acquire() as conn:
            keys = [f"snapshot:{r['id']}" for r in await conn.fetch(
                "SELECT id::text AS id FROM listing_snapshots WHERE listing_id = ANY($1::text[])", IDS)]
            await conn.execute("DELETE FROM push_log WHERE event_key = ANY($1::text[]) OR event_key LIKE 'match:99400%'",
                               keys)
            await conn.execute("DELETE FROM listing_matches WHERE listing_id_a = ANY($1::text[]) "
                               "OR listing_id_b = ANY($1::text[])", IDS)
            await conn.execute("DELETE FROM watchlist WHERE dwelling_id > $1", start)
            await conn.execute("DELETE FROM dwelling_verdicts WHERE dwelling_id > $1", start)
            await conn.execute("DELETE FROM listings WHERE listing_id = ANY($1::text[])", IDS)
            await conn.execute("UPDATE dwellings SET merged_into = NULL WHERE id > $1", start)
            await conn.execute("DELETE FROM dwellings WHERE id > $1", start)
            await conn.execute("DELETE FROM listing_snapshots WHERE listing_id = ANY($1::text[])", IDS)
            await conn.execute("DELETE FROM listing_state WHERE listing_id = ANY($1::text[])", IDS)
            await conn.execute("DELETE FROM addresses WHERE id > $1", address_start)
            await conn.execute("DELETE FROM agents WHERE rightmove_branch_id = ANY($1::text[])", list(BRANCHES))
        await pool.close()


async def _agent(conn, branch):
    return await conn.fetchval(
        """INSERT INTO agents (rightmove_branch_id, name) VALUES ($1, $2)
           ON CONFLICT (rightmove_branch_id) DO UPDATE SET name = EXCLUDED.name RETURNING id""",
        branch, BRANCHES[branch])


async def _scraped(pool, listing_id, branch, *, building="Itest Heron Way", bedrooms="3", lat=51.45, lon=-1.02,
                   status=None, price=360000, ago=timedelta(days=1), size=None, history=()):
    """A listing scraped live: its snapshots (history first, each as
    (status, days ago)), then its listings row and dwelling the way the
    scraper creates them. Returns the CREATED outcome."""
    async with pool.acquire() as conn:
        # One address row per listing, with its own display text: production
        # keeps display addresses unique (Alembic 027).
        address_id = await conn.fetchval(
            "INSERT INTO addresses (building, display_address) VALUES ($1, $1 || ', Reading, ' || $2) RETURNING id",
            building, listing_id)
        status_ids = {}
        for name in {s for s, _ in history} | {status}:
            if name:
                status_ids[name] = await conn.fetchval(
                    """INSERT INTO statuses (name) VALUES ($1)
                       ON CONFLICT (name) DO UPDATE SET name = EXCLUDED.name RETURNING id""", name)
        for name, days in [*history, (status, ago.days)]:
            await conn.execute(
                """INSERT INTO listing_snapshots (id, listing_id, price, bedrooms, property_type_id, latitude,
                                                  longitude, size, address_id, status_id, created_at)
                   VALUES (gen_random_uuid(), $1, $2, $3, $4, $5, $6, $7, $8, $9,
                           (now() - make_interval(days => $10))::timestamp)""",
                listing_id, None if name == "OFF THE MARKET" else price, bedrooms, TERRACED, lat, lon, size,
                address_id, status_ids.get(name), days)
        await conn.execute(
            "INSERT INTO listing_state (listing_id, url, scrape_status) VALUES ($1, $2, 'completed')",
            listing_id, f"https://www.rightmove.co.uk/properties/{listing_id}")
        agent_id = await _agent(conn, branch)
    return await ListingRepository(pool).record_live_scrape(listing_id, agent_id)


async def _dwelling(pool, listing_id):
    return (await DwellingRepository(pool).for_listing(listing_id))["id"]


async def _watch(pool, listing_id, added_ago=timedelta(days=2)):
    dwelling_id = await _dwelling(pool, listing_id)
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO watchlist (dwelling_id, added_via_listing_id, reason, added_at)
               VALUES ($1, $2, 'Test reason', now() - $3::interval)""", dwelling_id, listing_id, added_ago)
    return dwelling_id


class FakeNtfy:
    def __init__(self):
        self.calls = []

    async def publish(self, topic, title, message, priority=3, tags=(), click=None):
        self.calls.append(dict(title=title, message=message, click=click))
        return PublishResult(ok=True, attempts=1, http_status=200)


SETTINGS = PushSettings(url="http://ntfy", topic="itest", token="tk")


# ---------------------------------------------------------------------------
# Dwelling creation (FR-8.6)
# ---------------------------------------------------------------------------


async def test_house_number_at_the_start_of_the_address_becomes_the_paon(pool):
    assert await _scraped(pool, IDS[0], "ITEST-M-ROMANS", building="14 Itest Tyle Road") == CREATED
    d = await DwellingRepository(pool).get(await _dwelling(pool, IDS[0]))
    assert (d["paon"], d["street"], d["address_source"]) == ("14", "Itest Tyle Road", "LISTING")


# ---------------------------------------------------------------------------
# The matcher (FR-4.2 to FR-4.6, AC-5, AC-22)
# ---------------------------------------------------------------------------


async def test_ac22_one_agent_two_live_listings_never_match(pool):
    await _scraped(pool, IDS[0], "ITEST-M-ROMANS")
    await _scraped(pool, IDS[1], "ITEST-M-ROMANS", lat=51.45010)

    assert await match_new_listing(pool, IDS[1]) == []
    assert await MatchRepository(pool).for_listings(IDS[:2]) == []


async def test_ac5_possible_match_with_a_watched_house_is_stored_once_and_pushed_once(pool):
    await _scraped(pool, IDS[0], "ITEST-M-ROMANS", ago=timedelta(days=10))
    watched = await _watch(pool, IDS[0])
    await _scraped(pool, IDS[1], "ITEST-M-DAVIS", building="Itest Heron Way", lat=51.45020, lon=-1.02040,
                   price=355000)

    results = await match_new_listing(pool, IDS[1])
    assert [(r.other_listing_id, r.confidence, r.basis, r.inserted) for r in results] == [
        (IDS[0], "POSSIBLE", "LOCATION", True)]
    assert await _dwelling(pool, IDS[1]) != watched          # the dwellings stay separate

    again = await match_new_listing(pool, IDS[1])
    assert [r.inserted for r in again] == [False]
    assert len(await MatchRepository(pool).for_listings([IDS[1]])) == 1

    ntfy = FakeNtfy()
    stats = await run_push_step(SETTINGS, ntfy)
    match_pushes = [c for c in ntfy.calls if "possible second listing" in c["title"]]
    assert len(match_pushes) == 1
    assert match_pushes[0]["title"] == "Watchlist: Itest Heron Way, possible second listing (Davis Tate, Reading, £355,000)"
    assert match_pushes[0]["click"] == f"https://www.rightmove.co.uk/properties/{IDS[1]}"
    assert f"manage_dwellings.py confirm {IDS[0]} {IDS[1]}" in match_pushes[0]["message"]
    assert stats["sent"] == len(ntfy.calls)

    ntfy = FakeNtfy()
    await run_push_step(SETTINGS, ntfy)
    assert ntfy.calls == []                                  # later steps push nothing more about it


async def test_off_market_candidates_older_than_90_days_are_ignored_unless_watched(pool):
    await _scraped(pool, IDS[0], "ITEST-M-ROMANS", status="OFF THE MARKET", ago=timedelta(days=120))
    await _scraped(pool, IDS[1], "ITEST-M-DAVIS", lat=51.45010)
    assert await match_new_listing(pool, IDS[1]) == []

    await _watch(pool, IDS[0])
    assert [r.other_listing_id for r in await match_new_listing(pool, IDS[1])] == [IDS[0]]


async def test_address_match_merges_into_the_older_dwelling_and_moves_the_watch(pool):
    await _scraped(pool, IDS[0], "ITEST-M-ROMANS", building="Itest Tyle Road", ago=timedelta(days=30))
    older = await _dwelling(pool, IDS[0])
    await DwellingRepository(pool).set_details(older, source="VIEWING", paon="14", postcode="RG30 4TF")
    await _scraped(pool, IDS[1], "ITEST-M-DAVIS", building="14 Itest Tyle Rd", bedrooms="4", lat=None, lon=None)
    newer = await _watch(pool, IDS[1], added_ago=timedelta(minutes=1))
    async with pool.acquire() as conn:
        await conn.execute("UPDATE dwellings SET postcode = 'rg30 4tf', notes = 'from the newer' WHERE id = $1", newer)

    results = await match_new_listing(pool, IDS[1])

    assert [(r.confidence, r.basis, r.dwelling_id) for r in results] == [("MATCH", "ADDRESS", older)]
    assert await _dwelling(pool, IDS[1]) == older
    merged = await DwellingRepository(pool).get(newer)
    survivor = await DwellingRepository(pool).get(older)
    assert merged["merged_into"] == older
    assert (survivor["paon"], survivor["postcode"], survivor["address_source"], survivor["notes"]) == (
        "14", "RG30 4TF", "VIEWING", "from the newer")       # keeps its own, takes what it lacked
    watch = await WatchlistRepository(pool).get(older)
    assert watch is not None and watch["added_via_listing_id"] == IDS[1]    # FR-1.6
    assert await WatchlistRepository(pool).get(newer) is None


# ---------------------------------------------------------------------------
# Confirm and reject (FR-4.7, FR-4.8, AC-17, AC-18)
# ---------------------------------------------------------------------------


async def test_ac17_a_third_listing_joins_the_house(pool):
    for i, branch in enumerate(("ITEST-M-ROMANS", "ITEST-M-DAVIS", "ITEST-M-ROMANS")):
        await _scraped(pool, IDS[i], branch, ago=timedelta(days=30 - i))
    repo = DwellingRepository(pool)
    await repo.confirm(IDS[0], IDS[1])

    await repo.confirm(IDS[2], IDS[1])

    houses = {await _dwelling(pool, x) for x in IDS[:3]}
    assert houses == {await _dwelling(pool, IDS[0])}


async def test_ac18_reject_splits_back_keeps_the_number_and_the_watch(pool):
    await _scraped(pool, IDS[0], "ITEST-M-ROMANS", ago=timedelta(days=30))
    await _scraped(pool, IDS[1], "ITEST-M-DAVIS", ago=timedelta(days=5))
    older, newer = await _dwelling(pool, IDS[0]), await _dwelling(pool, IDS[1])
    await _watch(pool, IDS[1])                                   # watched through the newer listing
    repo = DwellingRepository(pool)
    assert await repo.confirm(IDS[0], IDS[1]) == older
    await repo.set_details(older, source="VIEWING", paon="14")

    result = await repo.reject(IDS[0], IDS[1])

    assert result["dwelling_ids"] == [older, newer]              # each listing has its own dwelling again
    assert (await repo.get(older))["paon"] == "14"
    assert (await repo.get(newer))["merged_into"] is None
    assert (await WatchlistRepository(pool).get(newer))["added_via_listing_id"] == IDS[1]   # FR-1.7
    assert await WatchlistRepository(pool).get(older) is None
    assert (await MatchRepository(pool).get(IDS[0], IDS[1]))["status"] == "rejected"
    # A later run does not match the pair again.
    assert await match_new_listing(pool, IDS[1]) == []
    assert await _dwelling(pool, IDS[1]) == newer


async def test_split_of_a_three_way_house_creates_a_new_dwelling(pool):
    for i, branch in enumerate(("ITEST-M-ROMANS", "ITEST-M-DAVIS", "ITEST-M-ROMANS")):
        await _scraped(pool, IDS[i], branch, ago=timedelta(days=30 - i))
    repo = DwellingRepository(pool)
    house = await repo.confirm(IDS[0], IDS[1])
    await repo.confirm(IDS[1], IDS[2])

    await repo.reject(IDS[1], IDS[2])

    assert await _dwelling(pool, IDS[0]) == house == await _dwelling(pool, IDS[1])
    third = await _dwelling(pool, IDS[2])
    assert third != house and (await repo.get(third))["merged_into"] is None


async def test_confirm_refuses_different_house_numbers_unless_forced(pool):
    await _scraped(pool, IDS[0], "ITEST-M-ROMANS", building="12 Itest Heron Way")
    await _scraped(pool, IDS[1], "ITEST-M-DAVIS", building="14 Itest Heron Way")
    repo = DwellingRepository(pool)
    with pytest.raises(HouseNumbersDiffer):
        await repo.confirm(IDS[0], IDS[1])
    assert await MatchRepository(pool).get(IDS[0], IDS[1]) is None
    assert await repo.confirm(IDS[0], IDS[1], allow_different_numbers=True) is not None


# ---------------------------------------------------------------------------
# Neighbours (FR-4.13, AC-45)
# ---------------------------------------------------------------------------


async def test_ac45_neighbours_split_back_and_are_never_matched_again(pool):
    await _scraped(pool, IDS[0], "ITEST-M-ROMANS", ago=timedelta(days=30))
    await _scraped(pool, IDS[1], "ITEST-M-DAVIS", lat=51.45010, ago=timedelta(days=5))
    older, newer = await _dwelling(pool, IDS[0]), await _dwelling(pool, IDS[1])
    repo = DwellingRepository(pool)
    assert await repo.confirm(IDS[0], IDS[1]) == older            # merged by mistake

    assert (await repo.mark_neighbours(IDS[1], IDS[0]))["dwelling_ids"] == [older, newer]
    assert (await MatchRepository(pool).get(IDS[0], IDS[1]))["status"] == NEIGHBOUR
    # The location rule passes them, but the pair is left as marked.
    assert await match_new_listing(pool, IDS[1]) == []
    assert await _dwelling(pool, IDS[1]) == newer
    assert (await MatchRepository(pool).get(IDS[0], IDS[1]))["status"] == NEIGHBOUR


async def test_fr413_no_merge_joins_two_neighbour_houses(pool, capsys):
    await _scraped(pool, IDS[0], "ITEST-M-ROMANS", ago=timedelta(days=30))
    await _scraped(pool, IDS[1], "ITEST-M-DAVIS", lat=51.45010, ago=timedelta(days=20))
    await _scraped(pool, IDS[2], "ITEST-M-DAVIS", lat=51.45001, ago=timedelta(days=5))
    repo = DwellingRepository(pool)
    await repo.mark_neighbours(IDS[0], IDS[1])
    house_a, house_b = await _dwelling(pool, IDS[0]), await _dwelling(pool, IDS[1])
    assert await repo.confirm(IDS[0], IDS[2]) == house_a          # A relisted

    # A match between A's relist and B, as photos of the street would give.
    with pytest.raises(MarkedNeighbours) as refused:
        await repo.merge_listings(IDS[2], IDS[1])
    assert refused.value.pair == (IDS[0], IDS[1])

    assert await cli.confirm(pool, IDS[2], IDS[1], force=True) == 1   # --force is for house numbers only
    assert f"confirm {IDS[0]} {IDS[1]} first" in capsys.readouterr().out
    assert await _dwelling(pool, IDS[1]) == house_b
    assert await MatchRepository(pool).get(IDS[1], IDS[2]) is None

    # Confirming the marked pair itself lifts the mark.
    assert await repo.confirm(IDS[0], IDS[1]) == house_a
    assert (await MatchRepository(pool).get(IDS[0], IDS[1]))["status"] == "active"
    assert await _dwelling(pool, IDS[1]) == house_a


async def test_a_refused_merge_keeps_the_match_and_the_houses_apart(pool, monkeypatch, caplog):
    await _scraped(pool, IDS[0], "ITEST-M-ROMANS", building="Itest Tyle Road", ago=timedelta(days=30))
    older = await _dwelling(pool, IDS[0])
    await DwellingRepository(pool).set_details(older, source="VIEWING", paon="14", postcode="RG30 4TF")
    await _scraped(pool, IDS[1], "ITEST-M-DAVIS", building="14 Itest Tyle Rd", bedrooms="4", lat=None, lon=None)
    newer = await _dwelling(pool, IDS[1])
    async with pool.acquire() as conn:
        await conn.execute("UPDATE dwellings SET postcode = 'RG30 4TF' WHERE id = $1", newer)

    async def refuse(self, listing_a, listing_b, allow_different_numbers=False):
        raise MarkedNeighbours("Dwellings are neighbours", (listing_a, listing_b))

    monkeypatch.setattr(DwellingRepository, "merge_listings", refuse)
    with caplog.at_level("WARNING", logger="db.matching"):
        results = await match_new_listing(pool, IDS[1])

    assert [(r.confidence, r.basis, r.dwelling_id) for r in results] == [("MATCH", "ADDRESS", None)]
    assert await _dwelling(pool, IDS[1]) == newer
    assert [r.getMessage() for r in caplog.records if r.levelname == "WARNING"] == ["Match not merged"]


async def test_ac45_house_view_email_card_and_push_name_the_neighbour(pool, capsys):
    await _scraped(pool, IDS[0], "ITEST-M-ROMANS", ago=timedelta(days=2))
    await _scraped(pool, IDS[1], "ITEST-M-DAVIS", lat=51.45010, status="SOLD STC", price=345000,
                   ago=timedelta(days=2))
    repo = DwellingRepository(pool)
    await repo.mark_neighbours(IDS[0], IDS[1])
    # The neighbour listed by a second agent: both its listings show.
    await _scraped(pool, IDS[2], "ITEST-M-ROMANS", lat=51.45011, price=350000, ago=timedelta(days=1))
    neighbour = await repo.confirm(IDS[1], IDS[2])

    assert await cli.show(pool, IDS[0]) == 0
    out = capsys.readouterr().out
    assert f"  Neighbours, marked by hand:\n    House {neighbour}: Itest Heron Way\n" in out
    assert [line.split() for line in out.splitlines() if line.startswith("      ")][:2] == [
        [IDS[1], "Davis", "Tate,", "Reading", "£345,000", "SOLD", "STC"],
        [IDS[2], "Romans,", "Reading", "£350,000", "available"],
    ]
    assert f"{IDS[0]} ~ {IDS[1]}   POSSIBLE by MANUAL, neighbour since" in out

    cards = await _emailed(pool, IDS[0], IDS[1])
    assert [(x["listing_id"], x["price"], x["status"]) for x in cards[IDS[0]].neighbours[0]["listings"]] == [
        (IDS[1], 345000, "SOLD STC"), (IDS[2], 350000, None)]
    assert [x["listing_id"] for x in cards[IDS[1]].neighbours[0]["listings"]] == [IDS[0]]

    # A possible match with the watched house: the push names the neighbour.
    await _watch(pool, IDS[0])
    await _scraped(pool, IDS[3], "ITEST-M-DAVIS", lat=51.45002, price=355000)
    await MatchRepository(pool).record(IDS[3], IDS[0], "POSSIBLE", "LOCATION")
    ntfy = FakeNtfy()
    await run_push_step(SETTINGS, ntfy)
    [push] = [c for c in ntfy.calls if "possible second listing" in c["title"]]
    lines = push["message"].splitlines()
    at = lines.index("Neighbour, as a comparable:")
    assert lines[at + 1:at + 3] == ["- Davis Tate, Reading: £345,000, Sold STC", "- Romans, Reading: £350,000, available"]
    assert lines[-1] == f"Same house? manage_dwellings.py confirm {IDS[0]} {IDS[3]}, reject {IDS[0]} {IDS[3]}, " \
                        f"or neighbours {IDS[0]} {IDS[3]}"


async def test_cli_neighbours(pool, capsys):
    await _scraped(pool, IDS[0], "ITEST-M-ROMANS")
    await _scraped(pool, IDS[1], "ITEST-M-DAVIS", lat=51.45010)
    houses = [await _dwelling(pool, x) for x in IDS[:2]]

    assert await cli.neighbours(pool, IDS[1], IDS[0]) == 0
    assert capsys.readouterr().out == (
        f"Marked as neighbours: {IDS[0]} is in house {houses[0]}, {IDS[1]} in house {houses[1]}. "
        "They will not be matched again, no match merges their houses, "
        "and each house shows the other as a comparable.\n")
    with pytest.raises(cli.UsageError):
        await cli.neighbours(pool, IDS[0], IDS[0])


# ---------------------------------------------------------------------------
# Relation badges (FR-4.9, FR-4.11, FR-4.12)
# ---------------------------------------------------------------------------


async def test_relisted_duplicate_and_possible(pool):
    # A withdrawn listing, and the same house relisted by another agent.
    await _scraped(pool, IDS[0], "ITEST-M-ROMANS", status="OFF THE MARKET", ago=timedelta(days=20),
                   history=[(None, 40)])
    await _scraped(pool, IDS[1], "ITEST-M-DAVIS", ago=timedelta(days=5))
    # A sold house coming back: no relist.
    await _scraped(pool, IDS[2], "ITEST-M-ROMANS", building="Itest Other Road", status="OFF THE MARKET",
                   ago=timedelta(days=20), history=[(None, 120), ("SOLD STC", 80)])
    await _scraped(pool, IDS[3], "ITEST-M-DAVIS", building="Itest Other Road", ago=timedelta(days=5))
    # Two live listings of one house.
    await _scraped(pool, IDS[4], "ITEST-M-ROMANS", building="Itest Third Road", ago=timedelta(days=5))
    await _scraped(pool, IDS[5], "ITEST-M-DAVIS", building="Itest Third Road", ago=timedelta(days=4))
    repo = DwellingRepository(pool)
    for a, b in ((IDS[0], IDS[1]), (IDS[2], IDS[3]), (IDS[4], IDS[5])):
        await repo.confirm(a, b)
    await MatchRepository(pool).record(IDS[1], IDS[6], "POSSIBLE", "LOCATION")

    async with pool.acquire() as conn:
        relations, sources = await relations_with_sources(conn, [IDS[1], IDS[3], IDS[5]])

    assert relations[IDS[1]] == [RELISTED, POSSIBLE_MATCH]
    assert IDS[3] not in relations
    assert relations[IDS[5]] == [DUPLICATE_LISTING]
    # The relisted card names the withdrawn listing and its last price: the
    # off-the-market snapshot has none.
    assert list(sources) == [IDS[1]]
    assert sources[IDS[1]]["listing_id"] == IDS[0] and sources[IDS[1]]["price"] == 360000
    assert sources[IDS[1]]["off_market_at"] is not None


# ---------------------------------------------------------------------------
# The CLI (FR-8.3, FR-8.9)
# ---------------------------------------------------------------------------


async def test_cli_show_set_confirm_reject_possible(pool, capsys):
    await _scraped(pool, IDS[0], "ITEST-M-ROMANS", ago=timedelta(days=30))
    await _scraped(pool, IDS[1], "ITEST-M-DAVIS", lat=51.45010)
    await match_new_listing(pool, IDS[1])

    assert await cli.possible(pool) == 0
    assert f"{IDS[0]} ~ {IDS[1]}" in capsys.readouterr().out

    with pytest.raises(cli.UsageError):
        await cli.set_details(pool, IDS[0], None, {"number": "14"})          # an address detail needs a source
    assert await cli.set_details(pool, IDS[0], "VIEWING", {"number": "14", "notes": "South-facing garden"}) == 0
    assert await cli.confirm(pool, IDS[0], IDS[1], force=False) == 0
    assert await cli.show(pool, IDS[1]) == 0
    out = capsys.readouterr().out
    assert "14 Itest Heron Way" in out and "(number from VIEWING)" in out
    assert "Notes: South-facing garden" in out
    assert f"{IDS[0]} = {IDS[1]}   MATCH by MANUAL, active" in out
    assert "duplicate listing" in out

    assert await cli.reject(pool, IDS[0], IDS[1]) == 0
    assert "will not be matched again" in capsys.readouterr().out
    assert await cli.show(pool, IDS[19]) == 1                                # no dwelling


# ---------------------------------------------------------------------------
# Per-house analytics views (FR-8.10, FR-8.11, AC-31)
# ---------------------------------------------------------------------------


async def test_ac31_one_row_per_house_in_properties_summary_market(pool):
    await _scraped(pool, IDS[0], "ITEST-M-ROMANS", status="SOLD STC", price=360000, ago=timedelta(days=3))
    await _scraped(pool, IDS[1], "ITEST-M-DAVIS", price=345000, ago=timedelta(days=2))
    await _scraped(pool, IDS[2], "ITEST-M-ROMANS", status="OFF THE MARKET", ago=timedelta(days=1),
                   history=[(None, 50)])
    repo = DwellingRepository(pool)
    await repo.confirm(IDS[0], IDS[1])
    await repo.confirm(IDS[0], IDS[2])
    house = await _dwelling(pool, IDS[0])

    async with pool.acquire() as conn:
        tx = conn.transaction()
        await tx.start()
        try:
            await conn.execute(
                "INSERT INTO dwelling_verdicts (dwelling_id, verdict, given_on_listing_id) VALUES ($1, 'REJECT', $2)",
                house, IDS[1])
            await _create_views(conn)
            row = await conn.fetchrow(
                "SELECT count(*) OVER () AS n, status, live_listings, listing_id, verdict "
                "FROM properties_summary_market WHERE dwelling_id = $1", house)
            assert (row["n"], row["status"], row["live_listings"], row["listing_id"]) == (1, "SOLD STC", 2, IDS[0])
            assert row["verdict"] == "REJECT"          # FR-8.13
            assert await conn.fetchval(
                "SELECT verdict FROM latest_properties_with_full_location WHERE dwelling_id = $1", house) == "REJECT"

            off = await conn.fetchval("SELECT id FROM statuses WHERE name = 'OFF THE MARKET'")
            for listing_id in IDS[:2]:
                await conn.execute(
                    """INSERT INTO listing_snapshots (id, listing_id, bedrooms, property_type_id, status_id, created_at)
                       VALUES (gen_random_uuid(), $1, '3', 1, $2, now()::timestamp)""", listing_id, off)
            rows = await conn.fetch(
                "SELECT status, live_listings FROM properties_summary_market WHERE dwelling_id = $1", house)
            assert [(r["status"], r["live_listings"]) for r in rows] == [("OFF THE MARKET", 0)]

            first = await conn.fetchrow(
                "SELECT first_added_on FROM latest_properties_with_full_location WHERE dwelling_id = $1", house)
            assert first is not None
        finally:
            await tx.rollback()


async def _create_views(conn):
    """The analytics views as production applies them (they live outside
    Alembic). The test database lacks place_transitions' function, so a
    stand-in that applies no transition is created first."""
    if not await conn.fetchval("SELECT EXISTS (SELECT 1 FROM pg_proc WHERE proname = 'apply_place_transition')"):
        await conn.execute(
            """CREATE FUNCTION apply_place_transition(p_place_id integer, p_context text DEFAULT 'market_search')
               RETURNS TABLE(resolved_place_id integer, resolved_name text)
               AS $$ SELECT p.id, p.name::text FROM places p WHERE p.id = p_place_id
                     UNION ALL SELECT NULL::integer, NULL::text WHERE p_place_id IS NULL $$
               LANGUAGE sql STABLE""")
    await conn.execute((REPO_ROOT / "db/create_properties_view.sql").read_text())
    await conn.execute((REPO_ROOT / "db/create_context_views.sql").read_text())


# ---------------------------------------------------------------------------
# Verdicts (FR-8.12 to FR-8.15, FR-6.3, AC-32)
# ---------------------------------------------------------------------------


async def _verdicts(pool, *listing_ids):
    found = await VerdictRepository(pool).for_listings(listing_ids)
    return [found[x]["verdict"] if x in found else None for x in listing_ids]


async def _emailed(pool, *listing_ids):
    """Which of these listings the daily email would show, and their cards."""
    async with pool.acquire() as conn:
        cards = await PropertyRepository(conn).get_unsent_snapshots_for_user(-1, lookback_hours=72)
    return {c.listing_id: c for c in cards if c.listing_id in listing_ids}


async def test_ac32_a_verdict_belongs_to_the_house_and_stays_with_it_on_a_split(pool):
    a, b = IDS[0], IDS[1]
    await _scraped(pool, a, "ITEST-M-ROMANS", ago=timedelta(days=2))
    await _scraped(pool, b, "ITEST-M-DAVIS", ago=timedelta(days=1))
    verdicts = VerdictRepository(pool)
    house = await _dwelling(pool, a)

    assert await verdicts.set(a, REJECT, "next to the railway") == SET
    assert await _verdicts(pool, a, b) == [REJECT, None]
    assert set(await _emailed(pool, a, b)) == {b}

    # B joins A's house: every listing of it shows the verdict, and the
    # email leaves B out too.
    assert await DwellingRepository(pool).confirm(a, b) == house
    assert await _verdicts(pool, a, b) == [REJECT, REJECT]
    assert await _emailed(pool, a, b) == {}
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT verdict FROM v_dwelling_latest WHERE dwelling_id = $1", house) == REJECT
        row = await conn.fetchrow("SELECT reason, given_on_listing_id FROM v_listing_verdicts WHERE listing_id = $1", b)
    assert (row["reason"], row["given_on_listing_id"]) == ("next to the railway", a)

    # The match is rejected by hand: the verdict stays with A's house.
    await DwellingRepository(pool).reject(a, b)
    assert await _dwelling(pool, a) == house and await _dwelling(pool, b) != house
    assert await _verdicts(pool, a, b) == [REJECT, None]
    assert set(await _emailed(pool, a, b)) == {b}


async def test_fr814_merge_takes_the_other_verdict_and_split_returns_it(pool):
    a, b = IDS[0], IDS[1]
    await _scraped(pool, a, "ITEST-M-ROMANS", ago=timedelta(days=2))
    await _scraped(pool, b, "ITEST-M-DAVIS", ago=timedelta(days=1))
    older, newer = await _dwelling(pool, a), await _dwelling(pool, b)
    await VerdictRepository(pool).set(b, REJECT, "given on the newer house")

    await DwellingRepository(pool).confirm(a, b)          # the older house survives and takes the verdict
    async with pool.acquire() as conn:
        rows = await conn.fetch("SELECT dwelling_id, given_on_listing_id FROM dwelling_verdicts "
                                "WHERE dwelling_id = ANY($1::bigint[])", [older, newer])
    assert [(r["dwelling_id"], r["given_on_listing_id"]) for r in rows] == [(older, b)]

    await DwellingRepository(pool).reject(a, b)           # it goes back with the listing it was given on
    assert await _dwelling(pool, b) == newer
    assert await _verdicts(pool, a, b) == [None, REJECT]


async def test_fr814_merge_keeps_the_survivors_verdict(pool, caplog):
    a, b = IDS[0], IDS[1]
    await _scraped(pool, a, "ITEST-M-ROMANS", ago=timedelta(days=2))
    await _scraped(pool, b, "ITEST-M-DAVIS", ago=timedelta(days=1))
    await VerdictRepository(pool).set(a, REJECT, "older")
    await VerdictRepository(pool).set(b, REJECT, "newer")

    with caplog.at_level("INFO", logger="db.repositories.verdicts"):
        house = await DwellingRepository(pool).confirm(a, b)

    async with pool.acquire() as conn:
        rows = await conn.fetch("SELECT reason FROM dwelling_verdicts WHERE dwelling_id = $1", house)
    assert [r["reason"] for r in rows] == ["older"]
    record = next(r for r in caplog.records if r.getMessage().startswith("Two verdicts on merged houses"))
    assert (record.verdict, record.dropped_reason) == (REJECT, "newer")


async def test_fr63_possible_match_to_a_rejected_house_is_shown_with_a_note(pool):
    a, c = IDS[0], IDS[2]
    await _scraped(pool, a, "ITEST-M-ROMANS", ago=timedelta(days=2))
    await _scraped(pool, c, "ITEST-M-DAVIS", ago=timedelta(days=1))
    await VerdictRepository(pool).set(a, REJECT)
    await MatchRepository(pool).record(c, a, "POSSIBLE", "LOCATION")

    cards = await _emailed(pool, a, c)

    assert set(cards) == {c}
    assert POSSIBLE_MATCH in cards[c].relations and cards[c].rejected_matches == [a]


async def test_verdict_cli(pool, capsys):
    await _scraped(pool, IDS[0], "ITEST-M-ROMANS")

    assert await cli.verdict(pool, IDS[0], None, None, False) == 0
    assert "The house has no verdict." in capsys.readouterr().out
    assert await cli.verdict(pool, IDS[0], REJECT, "railway", False) == 0
    assert "left out of the daily email" in capsys.readouterr().out
    assert await VerdictRepository(pool).set(IDS[0], REJECT, "railway line") == CHANGED
    await cli.show(pool, IDS[0])
    assert f"Verdict: REJECT, given on {IDS[0]}" in capsys.readouterr().out
    assert await VerdictRepository(pool).clear(IDS[0]) == CLEARED
    assert await cli.verdict(pool, IDS[19], REJECT, None, False) == 1      # no dwelling yet
