"""
Floorplans' room graphs against the test database (FR-7.23): the floorplan
task stores a plan with the graph read, floorplan-graphs reads the plans
stored without one (those of listings on the market first), or a
listing's again, and lists the bedrooms reached only through another.
Claude and MinIO are stood in for.
"""
import pytest

import manage_photos as cli
import utils.floorplan_graph as floorplan_graph
from db.repositories.floorplans import graphs_to_read, record, set_graph
from tests.integration.test_matching import IDS, _scraped, pool  # noqa: F401  (pool is a fixture)
from utils.floorplan_graph import FALLBACK, PRIMARY, Reading, RoomGraph
from utils.floorplans import StoredPlan

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.asyncio]

TERRACE = {"floor": "first", "rooms": ["Landing", "Bedroom (front)", "Bedroom (middle)", "Bedroom (rear)"],
           "links": [{"a": "Landing", "b": "Bedroom (front)", "via": "door"},
                     {"a": "Landing", "b": "Bedroom (middle)", "via": "door"},
                     {"a": "Bedroom (middle)", "b": "Bedroom (rear)", "via": "door"}]}
SEMI = {"floor": "first", "rooms": ["Landing", "Bedroom 1", "Bedroom 2"],
        "links": [{"a": "Landing", "b": "Bedroom 1", "via": "door"}, {"a": "Landing", "b": "Bedroom 2", "via": "door"}]}


def _answer(floor, said, confidence="high"):
    return {"is_floorplan": True, "floors": [floor], "walk_through_bedrooms": said, "confidence": confidence,
            "notes": ""}


@pytest.fixture
async def db(pool):  # noqa: F811
    yield pool
    await pool.execute("DELETE FROM listing_floorplans WHERE listing_id = ANY($1::text[])", IDS)


@pytest.fixture
def claude(monkeypatch):
    """Claude and MinIO stood in for: each plan's bytes are its key, and
    the plans of the first listing are a terrace with a walk-through
    bedroom that Haiku is unsure of; the rest semis."""
    sent = []

    class Client:
        def graph(self, data):
            key = data.decode()
            sent.append(key)
            if key.startswith(f"floorplans/{IDS[0]}/"):
                return RoomGraph([Reading(PRIMARY, _answer(TERRACE, [], "low"), input_tokens=1600, output_tokens=400),
                                  Reading(FALLBACK, _answer(TERRACE, ["Bedroom (rear)"]), input_tokens=1600,
                                          output_tokens=500)])
            return RoomGraph([Reading(PRIMARY, _answer(SEMI, []), input_tokens=1600, output_tokens=300)])

        def close(self):
            pass

    monkeypatch.setattr(floorplan_graph.GraphClient, "from_env", classmethod(lambda cls: Client()))
    monkeypatch.setattr(cli, "_minio", lambda: (None, "bucket"))
    monkeypatch.setattr(cli, "_read_object", lambda client, bucket, key: key.encode())
    return sent


async def _plans(db):  # noqa: F811
    """A plan for each of three listings, the third off the market; the
    second stored with its graph read by the floorplan task."""
    await _scraped(db, IDS[0], "ITEST-M-ROMANS", building="Itest Terrace Road")
    await _scraped(db, IDS[1], "ITEST-M-DAVIS", building="Itest Semi Road")
    await _scraped(db, IDS[2], "ITEST-M-DAVIS", building="Itest Gone Road", status="OFF THE MARKET")
    async with db.acquire() as conn:
        for n in (2, 0):
            await record(conn, IDS[n], [StoredPlan(f"floorplans/{IDS[n]}/plan.png", "https://media/p")])
        await record(conn, IDS[1], [StoredPlan(f"floorplans/{IDS[1]}/plan.png", "https://media/p",
                                               room_graph={"model": PRIMARY, "walk_through": []})])


async def test_fr723_floorplan_graphs_reads_the_plans_without_a_graph_and_lists_walk_throughs(db, claude, capsys):
    await _plans(db)
    async with db.acquire() as conn:
        assert await graphs_to_read(conn) == [(IDS[0], f"floorplans/{IDS[0]}/plan.png"),     # on the market first
                                              (IDS[2], f"floorplans/{IDS[2]}/plan.png")]
    # A dry run sends nothing: it counts the plans and what they would cost.
    assert await cli.floorplan_graphs(db, None, False, None, True) == 0
    assert claude == [] and "2 floorplan(s) to read: about $0.01 at list prices, $0.0030 a plan. Nothing sent" \
        in capsys.readouterr().out
    async with db.acquire() as conn:            # a second copy of the terrace's plan: one line for both
        await record(conn, IDS[0], [StoredPlan(f"floorplans/{IDS[0]}/plan-2.png", "https://media/p2")])
    assert await cli.floorplan_graphs(db, None, False, None, False) == 0
    out = capsys.readouterr().out
    assert claude == [f"floorplans/{IDS[0]}/plan-2.png", f"floorplans/{IDS[0]}/plan.png",
                      f"floorplans/{IDS[2]}/plan.png"]
    assert out.count("Bedroom (rear) through") == 1 and "Bedrooms reached only through another bedroom (1)" in out
    assert f"Read 3 floorplan(s), 2 of them read again by {FALLBACK}" in out
    assert f"{IDS[0]}: Bedroom (rear) through Bedroom (middle) ({FALLBACK}, high)" in out
    assert f"{PRIMARY} 4,800 in, 1,100 out; {FALLBACK} 3,200 in, 1,000 out; about $0.02 at list prices" in out
    stored = await db.fetchval("SELECT room_graph FROM listing_floorplans WHERE listing_id = $1", IDS[0])
    assert '"bedroom": "Bedroom (rear)"' in stored and '"first_read"' in stored

    assert await cli.floorplan_graphs(db, None, False, None, False) == 0
    assert "Every stored floorplan has its room graph read." in capsys.readouterr().out
    # The dry run's estimate now goes by what the plans read cost.
    async with db.acquire() as conn:
        await record(conn, IDS[2], [StoredPlan(f"floorplans/{IDS[2]}/plan-2.png", "https://media/p3")])
    await cli.floorplan_graphs(db, None, False, None, True)
    assert "1 floorplan(s) to read: about $0.01 at list prices, $0.0058 a plan as the 3 read so far cost" \
        in capsys.readouterr().out
    # A listing's plans are read again on asking.
    await cli.floorplan_graphs(db, [IDS[1]], False, None, True)
    assert claude[-1] == f"floorplans/{IDS[1]}/plan.png" and "Dry run: nothing stored." in capsys.readouterr().out
    await cli.floorplan_graphs(db, ["99999999"], False, None, False)
    assert "No floorplan is stored for 99999999: manage_photos.py floorplans --listing" in capsys.readouterr().out


async def test_floorplan_graphs_needs_the_key(db, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(cli.UsageError, match="ANTHROPIC_API_KEY"):
        await cli.floorplan_graphs(db, None, False, None, False)


async def test_a_graph_set_replaces_the_one_stored(db):
    await _plans(db)
    async with db.acquire() as conn:
        await set_graph(conn, IDS[1], f"floorplans/{IDS[1]}/plan.png", {"model": FALLBACK, "walk_through": []})
        assert (await graphs_to_read(conn, listing_ids=[IDS[1]])) == [(IDS[1], f"floorplans/{IDS[1]}/plan.png")]
    assert '"model": "claude-sonnet-5-5"' in await db.fetchval(
        "SELECT room_graph FROM listing_floorplans WHERE listing_id = $1", IDS[1])


async def test_fr1221_a_graph_with_a_building_apart_and_no_size_of_it_is_read_again(db):
    await _plans(db)
    async with db.acquire() as conn:
        plans = [p for p in await graphs_to_read(conn) if p[0] in IDS]
        floors = [{"floor": "Floor 0 Building 1", "rooms": ["Kitchen"], "links": []},
                  {"floor": "Floor 0 Building 2", "rooms": ["Office"], "links": []}]
        for listing_id, key in plans:
            await set_graph(conn, listing_id, key, {"floors": floors[:1]})
        first = plans[0]
        await set_graph(conn, *first, {"floors": floors})
        assert [p for p in await graphs_to_read(conn) if p[0] in IDS] == [first]
        apart = [{"room": "Office", "size": "", "size_m": None}]
        await set_graph(conn, *first, {"floors": floors, "apart": apart})              # before it read what the total counts
        assert [p for p in await graphs_to_read(conn) if p[0] in IDS] == [first]
        await set_graph(conn, *first, {"floors": floors, "apart": apart, "apart_counted": "not stated"})
        assert [p for p in await graphs_to_read(conn) if p[0] in IDS] == []
        await set_graph(conn, *first, {"floors": floors, "apart": []})
        assert [p for p in await graphs_to_read(conn) if p[0] in IDS] == []
