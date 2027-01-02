"""
Which rooms of a floorplan open into which (FR-7.23): the plan's room
graph, read by a vision model.

Firms draw plans in too many ways for the walls to be read reliably by
image processing: on 387 sample plans only 55 split cleanly into rooms
(December 2026), as many draw inside walls as thin lines, like a door's
swing or the furniture, and a door missed joins two rooms, which is just
what fakes a "2+1" or hides one. A vision model reads a door, a landing
and a stair as a person does. On 24 three-bedroom plans Claude Haiku and
Claude Sonnet agreed on every bedroom's way in, and both found the one
bedroom reached only through another.

So each plan is sent to Claude Haiku (PRIMARY) through the Claude API
(ANTHROPIC_API_KEY), scaled to at most MAX_SIDE pixels, with an
instruction (INSTRUCTION) and a JSON schema the answer must follow
(SCHEMA, structured outputs): the rooms of each floor, named uniquely,
and the pairs of rooms on a floor one walks directly between, through a
door or an opening, as drawn; and the bedrooms the model reads as reached
only through another bedroom, with how sure it is. Claude Sonnet
(FALLBACK) reads the plan again when Haiku is unsure (confidence low),
when the bedrooms its links leave reached only through bedrooms are not
the ones it named, when it finds any such bedroom (each takes £25,000
off a valuation, and Haiku read a door onto a landing beside a bedroom
as one into it on three of the first four checked), or when its answer
cannot be used (a refusal, cut short, or not the schema); its reading is
kept, with Haiku's first one.

apart: the rooms of a building drawn apart from the house, such as a
garden office, with the size the plan prints, for its area to come off the
house's (FR-12.21, outbuilding_m2 in db/estimate_price.sql). The model
reads the size, as OCR misses some ("7'11" x 13'1"", all narrow strokes).
apart_counted: whether the plan says its total counts them ("yes", "no" or
"not stated"), as some totals leave them out ("Excluding Outbuilding").

walk_through: worked out from the links, not taken on the model's word: a
bedroom whose links, a cupboard's, a wardrobe's or an en-suite's aside,
all go to bedrooms ("Bedroom 3" through "Bedroom 2"). A bedroom with no
link drawn is no walk-through: its door was not seen.
"""
import base64
import io
import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence

import httpx
from PIL import Image

from utils.floorplan_rooms import size_in
from utils.photo_fingerprint import on_white

logger = logging.getLogger(__name__)

API_URL = "https://api.anthropic.com/v1/messages"
API_VERSION = "2026-10-21"
PRIMARY = "claude-haiku-5-5"
FALLBACK = "claude-sonnet-5-5"
MAX_SIDE = 1568             # longer side sent: the API's recommended limit, enough for a plan's labels
MAX_TOKENS = 4000
# List prices in US dollars a million tokens (input, output), December
# 2026, for floorplan-graphs to say what a run cost.
PRICES = {PRIMARY: (0.10, 0.50), FALLBACK: (2.0, 10.0)}
TIMEOUT = 120.0
RETRIES = 3                 # a 429, 529 or 5xx is tried again this many times
DEFAULT_WAIT = 10.0         # seconds, when a 429 or 529 gives no Retry-After

INSTRUCTION = """This is the floorplan of a house for sale in the UK. Record which rooms open into which.

For each floor drawn (ground, first, second, a basement or an outbuilding):
- rooms: every room or space drawn, by the name printed on the plan. Give each a name unique on the plan: where the
  same name is printed twice, add where it lies or its printed size, as "Bedroom (rear)" or "Bedroom 2.40 x 2.80".
  Name an unlabelled space by what it evidently is: "Landing (unlabelled)", "Hall (unlabelled)".
- links: the pairs of rooms on that floor that one walks directly between, through a door (a gap in the wall,
  usually drawn with a door's swing) or an opening or archway, with which. Only links drawn on the plan: rooms that
  share a wall with no door or opening between them are not linked. Use the names as in rooms.

walk_through_bedrooms: the bedrooms reached only through another bedroom: their only door opens into another
bedroom, not onto the landing, a hall or any other space. This is the "2+1" layout. Empty when there is none.
Before naming one, find that bedroom's door and the space its opening faces. A landing is often a narrow passage
running beside the bedrooms, from the stairs to the rooms at the back: a bedroom whose door opens onto it is not
reached through another bedroom, however close the next bedroom's door is.

rooms_apart: every room of a building that stands apart from the house (a garden office, a summer house, a studio, a
store, anything drawn under "Outbuilding" or "Building 2"), by its name as in rooms, with its size exactly as printed
on the plan, or "" when no size is printed. Empty when the house is the only building drawn.

apart_counted: whether the total floor area printed on the plan counts the rooms_apart. "yes" when the plan says so
("Including Outbuilding", "the total area includes all areas shown"), or prints an area for the outbuilding that adds
up to the total with the floors'. "no" when it says the total leaves them out ("Excluding Outbuilding", "Excluding
Gym"), or prints an area for the outbuilding and the floors' areas add up to the total without it. Otherwise "not
stated", and when rooms_apart is empty or no total is printed.

is_floorplan: false when the image is not a floorplan (a photo, a site plan, a blank page); then leave floors empty.
confidence: high when every door is clear; medium when a few are hard to make out; low when the plan is too small,
faint or cluttered to be sure of the links.
notes: one short sentence on anything unclear."""

SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "is_floorplan": {"type": "boolean"},
        "floors": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "floor": {"type": "string"},
                    "rooms": {"type": "array", "items": {"type": "string"}},
                    "links": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "a": {"type": "string"},
                                "b": {"type": "string"},
                                "via": {"type": "string", "enum": ["door", "opening"]},
                            },
                            "required": ["a", "b", "via"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": ["floor", "rooms", "links"],
                "additionalProperties": False,
            },
        },
        "walk_through_bedrooms": {"type": "array", "items": {"type": "string"}},
        "rooms_apart": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"room": {"type": "string"}, "size": {"type": "string"}},
                "required": ["room", "size"],
                "additionalProperties": False,
            },
        },
        "apart_counted": {"type": "string", "enum": ["yes", "no", "not stated"]},
        "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
        "notes": {"type": "string"},
    },
    "required": ["is_floorplan", "floors", "walk_through_bedrooms", "rooms_apart", "apart_counted", "confidence",
                 "notes"],
    "additionalProperties": False,
}

_BEDROOM = re.compile(r"\b(?:bed ?rooms?|bed|master|nursery)\b", re.IGNORECASE)
# Rooms a bedroom opens into that are no way into it.
_INSIDE = re.compile(r"en[- ]?suite|wardrobe|w/?robe|wdbe|wdrb|wdrobe|dressing|cupboard|cpd|store|storage|closet|"
                     r"airing|linen|walk[- ]in", re.IGNORECASE)


def is_bedroom(name: str) -> bool:
    return bool(_BEDROOM.search(name or "")) and not _INSIDE.search(name or "")


def walk_through_of(floors: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The bedrooms whose links, those into a cupboard, wardrobe or
    en-suite aside, all go to bedrooms, floor by floor: [{"floor",
    "bedroom", "through": [bedrooms]}]. A bedroom with no link is none."""
    found = []
    for floor in floors:
        ways: Dict[str, set] = {}
        for link in floor.get("links") or []:
            a, b = link.get("a") or "", link.get("b") or ""
            if a == b:
                continue
            ways.setdefault(a, set()).add(b)
            ways.setdefault(b, set()).add(a)
        for room in floor.get("rooms") or []:
            if not is_bedroom(room):
                continue
            into = sorted(r for r in ways.get(room, ()) if not _INSIDE.search(r))
            if into and all(is_bedroom(r) for r in into):
                found.append({"floor": floor.get("floor"), "bedroom": room, "through": into})
    return found


def apart_of(answer: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The rooms apart from the house with their sizes in metres:
    [{"room", "size" as printed, "size_m": [a, b] or None}]."""
    found = []
    for entry in answer.get("rooms_apart") or []:
        size = str(entry.get("size") or "")
        metres = size_in(size) or size_in(f"{size} m")          # "2.41 x 3.99", its unit not printed
        found.append({"room": entry.get("room") or "", "size": size, "size_m": list(metres) if metres else None})
    return found


@dataclass
class Reading:
    """One model's answer, and what it cost."""
    model: str
    answer: Optional[Dict[str, Any]]        # the schema's object; None when unusable
    problem: Optional[str] = None           # why it is unusable
    input_tokens: int = 0
    output_tokens: int = 0

    @property
    def confidence(self) -> Optional[str]:
        return (self.answer or {}).get("confidence")

    @property
    def walk_through(self) -> List[Dict[str, Any]]:
        return walk_through_of((self.answer or {}).get("floors") or [])

    @property
    def agrees(self) -> bool:
        """Whether the bedrooms its links leave reached only through
        bedrooms are the ones it named."""
        named = {n.strip().lower() for n in (self.answer or {}).get("walk_through_bedrooms") or []}
        return named == {w["bedroom"].strip().lower() for w in self.walk_through}

    @property
    def sure(self) -> bool:
        """Usable, not low in confidence, and its links agreeing with the
        bedrooms it named. A walk-through bedroom is still read again: a
        door onto a passage beside a bedroom is easily read as one into it,
        and Haiku did so on three of four plans checked (December 2026)."""
        return self.answer is not None and self.confidence != "low" and self.agrees


@dataclass
class RoomGraph:
    """A plan's room graph as listing_floorplans.room_graph stores it."""
    readings: List[Reading] = field(default_factory=list)

    @property
    def kept(self) -> Reading:
        """The last usable reading, else the last."""
        usable = [r for r in self.readings if r.answer is not None]
        return (usable or self.readings)[-1]

    def as_json(self) -> Dict[str, Any]:
        kept = self.kept
        answer = kept.answer or {}
        data = {
            "model": kept.model,
            "is_floorplan": answer.get("is_floorplan"),
            "floors": answer.get("floors") or [],
            "walk_through": kept.walk_through,
            "model_walk_through": answer.get("walk_through_bedrooms") or [],
            "apart": apart_of(answer),
            "apart_counted": answer.get("apart_counted") or "not stated",
            "confidence": answer.get("confidence"),
            "notes": answer.get("notes") or kept.problem,
            "tokens": {r.model: [r.input_tokens, r.output_tokens] for r in self.readings},
        }
        first = self.readings[0]
        if first is not kept:
            data["first_read"] = {"model": first.model, "confidence": first.confidence,
                                  "walk_through": [w["bedroom"] for w in first.walk_through],
                                  "problem": first.problem}
        return data


class NotNow(Exception):
    """The API could not answer now; read the plan on another run."""


def plan_image(data: bytes) -> tuple:
    """(media type, base64) of a plan image's bytes as sent: laid on
    white, at most MAX_SIDE pixels on its longer side, as PNG."""
    with Image.open(io.BytesIO(data)) as image:
        image.load()
        picture = on_white(image).convert("RGB")
    picture.thumbnail((MAX_SIDE, MAX_SIDE), Image.LANCZOS)
    out = io.BytesIO()
    picture.save(out, format="PNG")
    return "image/png", base64.b64encode(out.getvalue()).decode("ascii")


class GraphClient:
    """Reads plans' room graphs through the Claude API: Haiku, then Sonnet
    where Haiku is unsure. Synchronous, as the floorplan task is."""

    def __init__(self, api_key: str, client: Optional[httpx.Client] = None,
                 sleep: Callable[[float], None] = time.sleep):
        self.api_key = api_key
        self.client = client or httpx.Client(timeout=TIMEOUT)
        self.sleep = sleep

    @classmethod
    def from_env(cls) -> Optional["GraphClient"]:
        """A client with ANTHROPIC_API_KEY, or None without it."""
        key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
        return cls(key) if key else None

    def close(self) -> None:
        self.client.close()

    def graph(self, data: bytes) -> RoomGraph:
        """The plan's room graph: Haiku's reading, or Sonnet's when Haiku is
        unsure. Raises PermissionError when the key is refused, NotNow when
        the API cannot answer now."""
        media, image = plan_image(data)
        found = RoomGraph([self.read(media, image, PRIMARY)])
        if not found.readings[0].sure or found.readings[0].walk_through:
            try:
                found.readings.append(self.read(media, image, FALLBACK))
            except NotNow:
                if found.readings[0].answer is None:
                    raise
                logger.warning("Sonnet could not read the plan again now; Haiku's reading is kept")
        return found

    def read(self, media: str, image: str, model: str) -> Reading:
        body = {
            "model": model,
            "max_tokens": MAX_TOKENS,
            "messages": [{"role": "user", "content": [
                {"type": "image", "source": {"type": "base64", "media_type": media, "data": image}},
                {"type": "text", "text": INSTRUCTION},
            ]}],
            "output_config": {"format": {"type": "json_schema", "schema": SCHEMA}},
        }
        headers = {"x-api-key": self.api_key, "anthropic-version": API_VERSION, "content-type": "application/json"}
        for attempt in range(RETRIES + 1):
            try:
                response = self.client.post(API_URL, json=body, headers=headers)
            except httpx.TransportError as e:
                if attempt < RETRIES:
                    self.sleep(DEFAULT_WAIT)
                    continue
                raise NotNow(f"{model}: {type(e).__name__}") from e
            status = response.status_code
            if status in (401, 403):
                raise PermissionError(f"The Claude API refused the key: HTTP {status}")
            if status in (429, 529) or status >= 500:
                if attempt < RETRIES:
                    try:
                        wait = float(response.headers.get("retry-after", DEFAULT_WAIT))
                    except ValueError:
                        wait = DEFAULT_WAIT
                    self.sleep(wait)
                    continue
                raise NotNow(f"{model}: HTTP {status}")
            if status >= 400:
                return Reading(model, None, f"HTTP {status}: {response.text[:200]}")
            return _reading(model, response.json())
        raise NotNow(model)                                  # not reached


def _reading(model: str, payload: Dict[str, Any]) -> Reading:
    usage = payload.get("usage") or {}
    reading = Reading(model, None, input_tokens=int(usage.get("input_tokens") or 0),
                      output_tokens=int(usage.get("output_tokens") or 0))
    stop = payload.get("stop_reason")
    if stop in ("refusal", "max_tokens"):
        reading.problem = f"stopped: {stop}"
        return reading
    text = "".join(block.get("text", "") for block in payload.get("content") or [] if block.get("type") == "text")
    try:
        answer = json.loads(text)
    except ValueError:
        reading.problem = "not JSON"
        return reading
    if not isinstance(answer, dict) or not isinstance(answer.get("floors"), list):
        reading.problem = "not the schema"
        return reading
    reading.answer = answer
    return reading
