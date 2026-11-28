"""
Floorplans compared by their rooms (FR-7.22).

A house's plan keeps its rooms whoever draws it: their kinds, their
dimensions and how they lie. The rooms are those the room reader stored
for each plan (utils/floorplan_rooms.py, FR-7.21), as JSON objects with
a kind, a floor, two dimensions in metres when the plan prints them, and
the place of the name across the drawing, x and y from 0 to 1.

Two listings are compared over all their plans:

- rooms pair when they are of one kind, on one floor (or a plan names no
  floor), and both sides measure the same within SIDE_M or SIDE_SHARE,
  whichever is larger, either way round: a plan redrawn by another firm
  keeps the surveyor's measurements, give or take a rounding. Rooms pair
  closest first, each room in one pair. Then rooms of one kind left over
  pair across floors when both sides agree within TIGHT_M: the floor
  headings can be misread, as on a plan whose living room and kitchen
  came out on the first floor, and rooms equal to the centimetre are the
  same rooms. Rooms without dimensions never pair, and a room OCR read on
  one plan only says nothing either way;
- rooms clash when both plans have, on one floor, rooms of one kind with
  dimensions that pair with none of the other's: a bedroom of 3.90 x 3.33
  m against one of 4.40 x 3.10 m, once every pair has been taken;
- rooms that print no dimensions, or that their dimensions did not pair,
  are placed: stores, cloakrooms, halls and bathrooms often print none,
  yet they are the rooms that show which way round a house is built, as
  the store under the stairs of one terraced house sits on the other
  side in its neighbour's. When both plans name the floor and have as
  many rooms of one kind on it, those rooms pair in their order down the
  page, if each lies clearly above the next. Placed rooms count only
  towards the layout, never towards the rooms that agree;
- a room left over whose name sits within PLACE of a room of its kind
  on the other plan, across and down, may be the same room measured
  again by another firm, or after building work (172169789 and 90902055,
  one house, measure its kitchen 5.00 x 3.11 m and 5.14 x 3.26 m, its
  first bedroom 3.97 x 2.70 m and 3.96 x 3.21 m), or a neighbour's room
  of another size in the same place: its clash does not make the plans
  DIFFERENT, but still keeps them from SAME;
- the layout is read from the paired and placed rooms of each plan, two
  at a time: whether one lies left or right of the other, and above or
  below, in both plans alike. Rooms of different plans of a listing, or of different
  floors, or less than LAYOUT_GAP apart across or down, give no order.
  When most orders agree on both axes the layout is the same; when they
  agree down the page but at least MIN_REVERSED of them are reversed
  across it, or the other way about, one plan is the mirror image of the
  other: the house next door, built as its mirror image, such as a pair
  of semi-detached houses. Both axes reversed is the same plan turned
  round;
- the verdict: SAME with at least MIN_ROOMS rooms paired, few clashes and
  the same layout; MIRRORED likewise with a mirrored layout; DIFFERENT
  when more rooms clash, not counting those measured again, than pair,
  and at least MIN_CLASHES; else UNKNOWN, too few rooms read to tell.

Identical neighbours built the same way round have the same plan, so a
SAME verdict cannot tell them apart (AC-43).

Measured on 27 November 2026 on production: of 61 pairs of listings known
to be one house, the 43 whose plans print room dimensions were all
judged the same, with 6 rooms agreeing (median; 3 to 23), and none
mirrored or different; the other 18 print no dimensions and stay
unknown. Of 708 candidate pairs not labelled, 44 were the same by their
rooms, 7 mirrored, 281 different and 376 unknown; of the 85 among them
stored for review on their overlay, the rooms judged 14 the same and 23
different.
"""
from dataclasses import dataclass, field
from itertools import combinations
from typing import Any, Dict, List, Optional, Sequence, Tuple

SAME, MIRRORED, DIFFERENT, UNKNOWN = "same", "mirrored", "different", "unknown"
SIDE_M = 0.06               # metres a side may differ by and still agree...
SIDE_SHARE = 0.03           # ...or this share of it, whichever is larger
TIGHT_M = 0.02              # rooms agreeing this closely pair across floors
MIN_ROOMS = 3               # rooms paired, at least, for SAME or MIRRORED
MIN_CLASHES = 2             # rooms clashing, at least, for DIFFERENT
LAYOUT_GAP = 0.05           # rooms closer than this across or down give no order that way
PLACE = 0.08                # a room left over this close to one of its kind, across and down, was measured again
LAYOUT_AGREE = 0.75         # share of orders that must agree on an axis, or be reversed
MIN_REVERSED = 2            # orders reversed on an axis, at least, for a mirror image

Room = Dict[str, Any]


@dataclass
class RoomComparison:
    pairs: List[Tuple[Room, Room]] = field(default_factory=list)   # rooms whose dimensions agree
    clashes: int = 0                    # rooms of one kind on one floor that pair with none
    layout: Optional[str] = None        # SAME, MIRRORED, or None when it cannot be told
    verdict: str = UNKNOWN
    across: Tuple[int, int] = (0, 0)    # orders across the page: agreeing, all
    down: Tuple[int, int] = (0, 0)      # orders down the page: agreeing, all
    placed: List[Tuple[Room, Room]] = field(default_factory=list)  # rooms paired by kind, floor and order
    measured_again: int = 0             # of the clashes, rooms at one place on both plans: not DIFFERENT

    @property
    def rooms(self) -> int:
        return len(self.pairs)


def sides_agree(a: Sequence[float], b: Sequence[float]) -> bool:
    """Whether two rooms' dimensions agree, either way round."""
    return all(abs(x - y) <= max(SIDE_M, SIDE_SHARE * max(x, y)) for x, y in zip(sorted(a), sorted(b)))


def _difference(a: Sequence[float], b: Sequence[float]) -> float:
    return sum(abs(x - y) / max(x, y) for x, y in zip(sorted(a), sorted(b)))


def _tagged(plans: Sequence[Optional[Sequence[Room]]]) -> List[Room]:
    """Every room of a listing's plans, each knowing its plan."""
    return [{**room, "_plan": index} for index, rooms in enumerate(plans) for room in rooms or ()]


def _floors_agree(a: Room, b: Room) -> bool:
    return a.get("floor") is None or b.get("floor") is None or a["floor"] == b["floor"]


def _tight(a: Sequence[float], b: Sequence[float]) -> bool:
    return all(abs(x - y) <= TIGHT_M for x, y in zip(sorted(a), sorted(b)))


def pair_rooms(mine: Sequence[Room], theirs: Sequence[Room]) -> List[Tuple[Room, Room]]:
    """Rooms of one kind and floor whose dimensions agree, closest first,
    each room in one pair; then rooms of one kind left over whose
    dimensions agree within TIGHT_M, whatever their floors."""
    used_a, used_b, pairs = set(), set(), []
    for same_floor in (True, False):
        close = sorted(
            ((_difference(a["size_m"], b["size_m"]), i, j)
             for i, a in enumerate(mine) for j, b in enumerate(theirs)
             if i not in used_a and j not in used_b and a.get("size_m") and b.get("size_m")
             and a["kind"] == b["kind"]
             and (sides_agree(a["size_m"], b["size_m"]) and _floors_agree(a, b) if same_floor
                  else _tight(a["size_m"], b["size_m"]))),
            key=lambda c: c[0])
        for _, i, j in close:
            if i in used_a or j in used_b:
                continue
            used_a.add(i)
            used_b.add(j)
            pairs.append((mine[i], theirs[j]))
    return pairs


def measured_again(mine: Sequence[Room], theirs: Sequence[Room],
                   pairs: Sequence[Tuple[Room, Room]]) -> List[Tuple[Room, Room]]:
    """Rooms with dimensions that pair with none, of one kind and floor,
    whose names lie within PLACE of each other across and down: one room
    measured again, closest first, each room in one pair."""
    paired_a = {id(a) for a, _ in pairs}
    paired_b = {id(b) for _, b in pairs}
    close = sorted(
        (abs(a["x"] - b["x"]) + abs(a["y"] - b["y"]), i, j)
        for i, a in enumerate(mine) for j, b in enumerate(theirs)
        if a.get("size_m") and b.get("size_m") and id(a) not in paired_a and id(b) not in paired_b
        and a["kind"] == b["kind"] and _floors_agree(a, b)
        and abs(a["x"] - b["x"]) <= PLACE and abs(a["y"] - b["y"]) <= PLACE)
    used_a, used_b, found = set(), set(), []
    for _, i, j in close:
        if i not in used_a and j not in used_b:
            used_a.add(i)
            used_b.add(j)
            found.append((mine[i], theirs[j]))
    return found


def place_rooms(mine: Sequence[Room], theirs: Sequence[Room],
                pairs: Sequence[Tuple[Room, Room]]) -> List[Tuple[Room, Room]]:
    """Rooms the dimensions did not pair, paired for the layout: of one
    kind, on a floor both plans name, in one plan on each side, as many on
    each, in their order down the page when each lies more than LAYOUT_GAP
    above the next."""
    paired_a = {id(a) for a, _ in pairs}
    paired_b = {id(b) for _, b in pairs}

    def groups(rooms, paired):
        found: Dict[Tuple, List[Room]] = {}
        for room in rooms:
            if id(room) not in paired and room.get("floor"):
                found.setdefault((room["kind"], room["floor"]), []).append(room)
        return found

    def in_order(rooms):
        ordered = sorted(rooms, key=lambda r: r["y"])
        if len({r.get("_plan") for r in rooms}) > 1:
            return None
        if any(b["y"] - a["y"] <= LAYOUT_GAP for a, b in zip(ordered, ordered[1:])):
            return None
        return ordered

    a, b = groups(mine, paired_a), groups(theirs, paired_b)
    placed = []
    for key in sorted(set(a) & set(b)):
        if len(a[key]) != len(b[key]):
            continue
        ours, others = in_order(a[key]), in_order(b[key])
        if ours and others:
            placed.extend(zip(ours, others))
    return placed


def count_clashes(mine: Sequence[Room], theirs: Sequence[Room], pairs: Sequence[Tuple[Room, Room]],
                  again: Sequence[Tuple[Room, Room]] = ()) -> int:
    """Rooms of one kind on one floor, with dimensions on both plans, that
    pair with none of the other's and were not measured again. Floors
    count only when both plans name them."""
    paired_a = {id(a) for a, _ in [*pairs, *again]}
    paired_b = {id(b) for _, b in [*pairs, *again]}
    floors = all(r.get("floor") for r in mine) and all(r.get("floor") for r in theirs)

    def left(rooms, paired):
        counts: Dict[Tuple, int] = {}
        for room in rooms:
            if room.get("size_m") and id(room) not in paired:
                key = (room["kind"], room.get("floor") if floors else None)
                counts[key] = counts.get(key, 0) + 1
        return counts

    a, b = left(mine, paired_a), left(theirs, paired_b)
    return sum(min(n, b.get(key, 0)) for key, n in a.items())


def layout_of(pairs: Sequence[Tuple[Room, Room]]) -> Tuple[Optional[str], Tuple[int, int], Tuple[int, int]]:
    """(SAME, MIRRORED or None, orders across, orders down) from the pairs
    of rooms, taken two at a time within one plan on each side and one
    floor: whether one lies left of or above the other in both plans."""
    agree = {"x": 0, "y": 0}
    seen = {"x": 0, "y": 0}
    for (a1, b1), (a2, b2) in combinations(pairs, 2):
        if (a1["_plan"] != a2["_plan"] or b1["_plan"] != b2["_plan"]
                or a1.get("floor") != a2.get("floor") or b1.get("floor") != b2.get("floor")):
            continue
        for axis in ("x", "y"):
            da, db = a2[axis] - a1[axis], b2[axis] - b1[axis]
            if abs(da) > LAYOUT_GAP and abs(db) > LAYOUT_GAP:
                seen[axis] += 1
                agree[axis] += (da > 0) == (db > 0)
    across, down = (agree["x"], seen["x"]), (agree["y"], seen["y"])
    if seen["x"] + seen["y"] < 2:
        return None, across, down

    def kept(axis):
        return seen[axis] == 0 or agree[axis] >= LAYOUT_AGREE * seen[axis]

    def reversed_(axis):
        return seen[axis] >= MIN_REVERSED and agree[axis] <= (1 - LAYOUT_AGREE) * seen[axis]

    if (kept("x") and kept("y")) or (reversed_("x") and reversed_("y")):
        return SAME, across, down
    if (reversed_("x") and kept("y")) or (kept("x") and reversed_("y")):
        return MIRRORED, across, down
    return None, across, down


def compare_rooms(plans_a: Sequence[Optional[Sequence[Room]]],
                  plans_b: Sequence[Optional[Sequence[Room]]]) -> RoomComparison:
    """Two listings compared by the rooms of their plans (see the module
    docstring). Each argument holds a listing's plans, each plan its rooms
    as stored (None for a plan not read)."""
    mine, theirs = _tagged(plans_a), _tagged(plans_b)
    pairs = pair_rooms(mine, theirs)
    clashes = count_clashes(mine, theirs, pairs)
    firm = count_clashes(mine, theirs, pairs, measured_again(mine, theirs, pairs))
    placed = place_rooms(mine, theirs, pairs)
    layout, across, down = layout_of([*pairs, *placed])
    verdict = UNKNOWN
    if len(pairs) >= MIN_ROOMS and clashes < len(pairs) / 2:
        verdict = {SAME: SAME, MIRRORED: MIRRORED}.get(layout, UNKNOWN)
    elif firm >= MIN_CLASHES and firm > len(pairs):
        verdict = DIFFERENT
    return RoomComparison(pairs, clashes, layout, verdict, across, down, placed, clashes - firm)
