"""
Rooms as the room reader stores them (utils/floorplan_rooms.py, FR-7.21),
for the room comparison tests (FR-7.22): one house, the same plan drawn
again, and the mirror-image house next door.
"""


def room(name, kind, size, x, y, floor="ground"):
    return {"name": name, "kind": kind, "number": None, "size_m": list(size) if size else None,
            "x": x, "y": y, "floor": floor}


# A semi-detached house as one firm drew it: ground floor on the left of the
# drawing, first floor on the right.
HOUSE = [
    room("Kitchen", "kitchen", (5.72, 2.10), 0.12, 0.20), room("Dining Room", "dining", (3.35, 3.24), 0.12, 0.62),
    room("Lounge", "living", (4.24, 3.34), 0.36, 0.55), room("Hall", "hall", None, 0.38, 0.15),
    room("Bathroom", "bathroom", (2.10, 1.80), 0.65, 0.18, "first"),
    room("Bedroom 1", "bedroom", (3.90, 3.33), 0.88, 0.25, "first"),
    room("Bedroom 2", "bedroom", (3.38, 3.13), 0.66, 0.70, "first"),
    room("Bedroom 3", "bedroom", (2.70, 2.40), 0.88, 0.72, "first"),
]


def redrawn(rooms, dx=0.03, scale=0.9, drop=()):
    """The same plan drawn again by another firm: shifted, scaled, a size
    read a centimetre off either way round, and the rooms OCR missed."""
    out = []
    for r in rooms:
        if r["name"] in drop:
            continue
        size = r["size_m"] and [round(r["size_m"][1] + 0.01, 2), r["size_m"][0]]
        out.append({**r, "size_m": size, "x": round(dx + scale * r["x"], 3), "y": round(0.02 + scale * r["y"], 3)})
    return out


def another_house(rooms):
    """A house of another type: each room 70 cm longer and laid out the
    other way up, so no room lies where the first house has one of its
    kind (rooms of other sizes in the same places may be one house
    measured again)."""
    return [{**r, "size_m": [round(r["size_m"][0] + 0.7, 2), r["size_m"][1]] if r["size_m"] else None,
             "y": round(1 - r["y"], 3)} for r in rooms]


def mirrored(rooms):
    """The house next door, built as its mirror image: each floor reversed
    left to right within its own half of the drawing."""
    def flip(r):
        left, right = (0.0, 0.5) if r["floor"] == "ground" else (0.5, 1.0)
        return {**r, "x": round(left + right - r["x"], 3)}
    return [flip(r) for r in rooms]


# A three-storey townhouse as 170147915's plan draws it, the floors side by
# side: the rooms that print their dimensions span the house's width, so only
# the stores, which print none, show which way round it is built.
TOWNHOUSE = [
    room("Living/Dining Room", "dining", (4.09, 3.67), 0.14, 0.23),
    room("St", "store", None, 0.07, 0.43), room("St", "store", None, 0.19, 0.72),
    room("Kitchen", "kitchen", (2.94, 2.73), 0.12, 0.78),
    room("Bedroom 1", "bedroom", (4.08, 3.66), 0.49, 0.24, "first"),
    room("Bedroom 2", "bedroom", (4.07, 3.41), 0.50, 0.79, "first"),
    room("Bedroom 3", "bedroom", (4.04, 2.63), 0.85, 0.30, "second"),
    room("Bedroom 4", "bedroom", (4.06, 3.41), 0.85, 0.76, "second"),
]
# 173702435, the townhouse next door, built as its mirror image.
NEXT_DOOR = [
    room("Living/Dining Room", "dining", (4.08, 3.65), 0.15, 0.23),
    room("St", "store", None, 0.23, 0.43), room("St", "store", None, 0.10, 0.70),
    room("Kitchen", "kitchen", (2.92, 2.77), 0.17, 0.76),
    room("Bedroom 1", "bedroom", (4.08, 3.63), 0.51, 0.24, "first"),
    room("Bedroom 2", "bedroom", (4.06, 3.44), 0.50, 0.77, "first"),
    room("Bedroom 3", "bedroom", (4.06, 2.57), 0.86, 0.31, "second"),
    room("Bedroom 4", "bedroom", (4.06, 3.45), 0.86, 0.75, "second"),
]
