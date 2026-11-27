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


def mirrored(rooms):
    """The house next door, built as its mirror image: each floor reversed
    left to right within its own half of the drawing."""
    def flip(r):
        left, right = (0.0, 0.5) if r["floor"] == "ground" else (0.5, 1.0)
        return {**r, "x": round(left + right - r["x"], 3)}
    return [flip(r) for r in rooms]
