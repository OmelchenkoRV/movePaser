"""
A floorplan's room graph read by Claude (FR-7.23): the walk-through
bedrooms worked out from the links, when Sonnet reads a plan again after
Haiku, what is stored, and what the API's answers and errors do.
"""
import base64
import io
import json

import httpx
import pytest
from PIL import Image

from utils.floorplan_graph import (
    API_URL, API_VERSION, FALLBACK, PRIMARY, SCHEMA, GraphClient, NotNow, Reading, RoomGraph, is_bedroom,
    walk_through_of,
)

pytestmark = [pytest.mark.unit]


def _floor(rooms, links, floor="first"):
    return {"floor": floor, "rooms": rooms, "links": [{"a": a, "b": b, "via": "door"} for a, b in links]}


TERRACE = _floor(["Landing", "Bedroom (front)", "Bedroom (middle)", "Bedroom (rear)", "Store"],
                 [("Landing", "Bedroom (front)"), ("Landing", "Bedroom (middle)"),
                  ("Bedroom (middle)", "Bedroom (rear)"), ("Landing", "Store")])


def _answer(floors, said=(), confidence="high"):
    return {"is_floorplan": True, "floors": floors, "walk_through_bedrooms": list(said), "confidence": confidence,
            "notes": ""}


def test_fr723_a_bedroom_whose_links_all_go_to_bedrooms_is_a_walk_through():
    assert walk_through_of([TERRACE]) == [{"floor": "first", "bedroom": "Bedroom (rear)",
                                           "through": ["Bedroom (middle)"]}]
    # A wardrobe or an en-suite off it is no way in; a bedroom with no link drawn is no walk-through.
    floor = _floor(["Landing", "Bedroom 1", "Bedroom 2", "En-suite", "Bedroom 3"],
                   [("Landing", "Bedroom 1"), ("Bedroom 1", "Bedroom 2"), ("Bedroom 2", "En-suite")])
    assert [w["bedroom"] for w in walk_through_of([floor])] == ["Bedroom 2"]
    # A Jack-and-Jill bathroom between two bedrooms is a way in.
    floor = _floor(["Landing", "Bedroom 1", "Bedroom 2", "Bathroom"],
                   [("Landing", "Bedroom 1"), ("Bedroom 1", "Bedroom 2"), ("Bedroom 2", "Bathroom")])
    assert walk_through_of([floor]) == []


@pytest.mark.parametrize("name, bedroom", [("Bedroom 3", True), ("Master Bedroom", True), ("Bed 2", True),
                                           ("Nursery", True), ("Bedroom 1 En-suite", False),
                                           ("Bedroom Wardrobe", False), ("Wdbe (Bedroom 1 left)", False),
                                           ("Bedsit Kitchen", False),
                                           ("Landing", False)])
def test_what_counts_as_a_bedroom(name, bedroom):
    assert is_bedroom(name) is bedroom


def test_a_reading_is_sure_when_confident_and_its_links_agree_with_what_it_named():
    assert Reading(PRIMARY, _answer([TERRACE], ["Bedroom (rear)"])).sure
    assert not Reading(PRIMARY, _answer([TERRACE], [])).sure                     # its links say otherwise
    assert not Reading(PRIMARY, _answer([TERRACE], ["Bedroom (rear)"], "low")).sure
    assert not Reading(PRIMARY, None, "not JSON").sure


def test_the_graph_stored_keeps_sonnet_s_reading_with_haiku_s_first():
    first = Reading(PRIMARY, _answer([TERRACE], [], "low"), input_tokens=1500, output_tokens=300)
    again = Reading(FALLBACK, _answer([TERRACE], ["Bedroom (rear)"]), input_tokens=1500, output_tokens=350)
    stored = RoomGraph([first, again]).as_json()
    assert (stored["model"], stored["confidence"], stored["model_walk_through"]) == (FALLBACK, "high",
                                                                                     ["Bedroom (rear)"])
    assert [w["bedroom"] for w in stored["walk_through"]] == ["Bedroom (rear)"]
    assert stored["first_read"] == {"model": PRIMARY, "confidence": "low", "walk_through": ["Bedroom (rear)"],
                                    "problem": None}
    assert stored["tokens"] == {PRIMARY: [1500, 300], FALLBACK: [1500, 350]}
    # Sonnet's answer unusable: Haiku's is kept.
    kept = RoomGraph([first, Reading(FALLBACK, None, "stopped: refusal")]).as_json()
    assert kept["model"] == PRIMARY and kept["walk_through"]


def _png():
    out = io.BytesIO()
    Image.new("RGB", (2400, 1200), "white").save(out, format="PNG")
    return out.getvalue()


def _reply(answer, stop="end_turn", status=200):
    return httpx.Response(status, json={"content": [{"type": "text", "text": json.dumps(answer)}],
                                        "stop_reason": stop, "usage": {"input_tokens": 1600, "output_tokens": 400}})


def _client(answers, asked, sleeps=None):
    def handler(request):
        asked.append(request)
        return answers.pop(0)
    http = httpx.Client(transport=httpx.MockTransport(handler))
    return GraphClient("k3y", client=http, sleep=(sleeps.append if sleeps is not None else lambda s: None))


SEMI = _floor(["Landing", "Bedroom 1", "Bedroom 2", "Wdbe (Bedroom 1 left)"],
              [("Landing", "Bedroom 1"), ("Landing", "Bedroom 2"), ("Bedroom 1", "Wdbe (Bedroom 1 left)")])


def test_fr723_haiku_reads_a_plan_it_is_sure_of_alone():
    asked = []
    client = _client([_reply(_answer([SEMI], []))], asked)
    graph = client.graph(_png()).as_json()
    assert graph["model"] == PRIMARY and "first_read" not in graph
    request = asked[0]
    assert str(request.url) == API_URL
    assert (request.headers["x-api-key"], request.headers["anthropic-version"]) == ("k3y", API_VERSION)
    body = json.loads(request.content)
    assert body["model"] == PRIMARY
    assert body["output_config"] == {"format": {"type": "json_schema", "schema": SCHEMA}}
    image = body["messages"][0]["content"][0]
    assert image["source"]["media_type"] == "image/png"
    with Image.open(io.BytesIO(base64.b64decode(image["source"]["data"]))) as sent:
        assert sent.size == (1568, 784)                         # scaled to the longer side sent


@pytest.mark.parametrize("first", [
    _reply(_answer([TERRACE], ["Bedroom (rear)"])),             # a walk-through: Sonnet confirms it or not
    _reply(_answer([TERRACE], ["Bedroom (rear)"], "low")),      # unsure
    _reply(_answer([TERRACE], [])),                             # its links and its answer disagree
    _reply({"oops": 1}),                                        # not the schema
    _reply({}, stop="refusal"),
    httpx.Response(400, json={"error": {"message": "bad image"}}),
])
def test_fr723_sonnet_reads_again_a_plan_haiku_is_unsure_of(first):
    asked = []
    client = _client([first, _reply(_answer([TERRACE], ["Bedroom (rear)"]))], asked)
    graph = client.graph(_png()).as_json()
    assert [json.loads(r.content)["model"] for r in asked] == [PRIMARY, FALLBACK]
    assert graph["model"] == FALLBACK and graph["first_read"]["model"] == PRIMARY


def test_busy_waits_as_asked_then_goes_on_and_a_refused_key_stops():
    asked, sleeps = [], []
    client = _client([httpx.Response(429, headers={"retry-after": "7"}), httpx.Response(529),
                      _reply(_answer([SEMI], []))], asked, sleeps)
    assert client.graph(_png()).as_json()["model"] == PRIMARY
    assert sleeps == [7.0, 10.0]
    with pytest.raises(PermissionError, match="401"):
        _client([httpx.Response(401)], []).graph(_png())
    with pytest.raises(NotNow):
        _client([httpx.Response(500)] * 4, []).graph(_png())


def test_sonnet_unable_to_answer_now_keeps_haiku_s_reading():
    client = _client([_reply(_answer([TERRACE], [], "low"))] + [httpx.Response(503)] * 4, [])
    graph = client.graph(_png()).as_json()
    assert graph["model"] == PRIMARY and graph["confidence"] == "low"


def test_without_a_key_there_is_no_client(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert GraphClient.from_env() is None
    monkeypatch.setenv("ANTHROPIC_API_KEY", " sk-test ")
    assert GraphClient.from_env().api_key == "sk-test"


@pytest.mark.parametrize("size, metres", [
    ("7'11\" x 13'1\"", [2.41, 3.99]),
    ("2.41m x 3.99m", [2.41, 3.99]),
    ("2.41 x 3.99", [2.41, 3.99]),                  # its unit not printed
    ("", None),
])
def test_fr1221_a_room_apart_is_stored_with_its_size(size, metres):
    answer = {**_answer([_floor(["Office"], [], floor="Building 2")]), "rooms_apart": [{"room": "Office", "size": size}]}
    stored = RoomGraph([Reading(PRIMARY, answer)]).as_json()
    assert stored["apart"] == [{"room": "Office", "size": size, "size_m": metres}]


def test_a_plan_with_no_building_apart_stores_none():
    assert RoomGraph([Reading(PRIMARY, _answer([]))]).as_json()["apart"] == []
    assert RoomGraph([Reading(PRIMARY, None, "not JSON")]).as_json()["apart"] == []     # and is not read again for it


@pytest.mark.parametrize("said, stored", [("no", "no"), ("yes", "yes"), (None, "not stated")])
def test_fr1221_whether_the_total_counts_the_rooms_apart_is_stored(said, stored):
    answer = {**_answer([]), **({"apart_counted": said} if said else {})}
    assert RoomGraph([Reading(PRIMARY, answer)]).as_json()["apart_counted"] == stored
