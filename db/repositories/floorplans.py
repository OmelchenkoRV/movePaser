"""
Stored floorplans (FR-7.15, FR-7.16, FR-7.19): listing_floorplans, one row
per plan the floorplan task stored in MinIO, with the URL it came from,
the map of its wall lines (utils/floorplan_walls.py; NULL until made, and
for a file that is not an image), the floor area printed on it or
summed from its rooms (utils/floorplan_area.py; NULL until read, and when
the plan gives none), and its rooms (FR-7.21, utils/floorplan_rooms.py; a
JSON array, NULL until read, [] when the plan names none). The living
area, the floor area less the garage and porch, is worked out by
PostgreSQL from the area, the garage's printed area and the rooms
(Alembic 043, 044, living_area_sqft).
"""
import json
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

import asyncpg

from utils.floorplans import StoredPlan

# FR-7.17: two candidates whose plans overlay at least this well are a
# floorplan match (db/floorplan_matching.py). A setting
# (floorplan.min_overlay, db/app_settings.py); this is its default. On 24
# November 2026 no pair of different houses overlaid above 0.38 on wall
# lines, and plans of one house shared the drawing at 1.00.
MIN_OVERLAY = 0.5


def overlay_text(score: float) -> str:
    """'floorplans overlay at 0.97 of 1.00': 1.00 is the same drawing."""
    return f"floorplans overlay at {score:.2f} of 1.00"

# FR-7.15: listings whose floorplans the backfill reads, as photo matching
# would compare them (FR-4.2, FR-7.7): live, off the market for at most 90
# days, or of a watched house, and with no floorplan stored yet. $1 limits
# the count, oldest listing first.
BACKFILL_SQL = """
    SELECT l.listing_id
    FROM listings l
    JOIN v_listing_latest v  ON v.listing_id = l.listing_id
    LEFT JOIN statuses st    ON st.id = v.status_id
    WHERE NOT EXISTS (SELECT 1 FROM listing_floorplans f WHERE f.listing_id = l.listing_id)
      AND (COALESCE(UPPER(st.name), '') <> 'OFF THE MARKET'
           OR v.created_at > now() - interval '90 days'
           OR EXISTS (SELECT 1 FROM watchlist w WHERE w.active AND w.dwelling_id = l.dwelling_id))
    ORDER BY l.listing_id
    LIMIT $1
"""


async def stored_urls(conn: asyncpg.Connection, listing_id: str) -> Set[str]:
    """The URLs of the listing's stored floorplans."""
    rows = await conn.fetch("SELECT source_url FROM listing_floorplans WHERE listing_id = $1", listing_id)
    return {r["source_url"] for r in rows}


async def new_urls(conn: asyncpg.Connection, listing_id: str, urls: Sequence[str]) -> List[str]:
    """The URLs of these that the listing has no stored floorplan for, in
    the order given."""
    if not urls:
        return []
    stored = await stored_urls(conn, listing_id)
    return [u for u in urls if u not in stored]


async def record(conn: asyncpg.Connection, listing_id: str, rows: Sequence[Sequence]) -> int:
    """Store plans: StoredPlan rows, or tuples in its order (image_key,
    source_url, walls, area_sqft, area_source, rooms, area_excludes_garage,
    area_garage_sqft, area_with_parts_sqft, room_graph) that may stop after
    any field from walls on. A key stored before keeps its row. Returns the
    rows added."""
    added = 0
    for row in rows:
        plan = StoredPlan(*row)
        result = await conn.execute(
            """INSERT INTO listing_floorplans (listing_id, image_key, source_url, walls, area_sqft, area_source,
                                               rooms, area_excludes_garage, area_garage_sqft, area_with_parts_sqft,
                                               room_graph)
               VALUES ($1, $2, $3, $4, $5, $6, $7::jsonb, $8, $9, $10, $11::jsonb)
               ON CONFLICT (listing_id, image_key) DO NOTHING""",
            listing_id, plan.image_key, plan.source_url, plan.walls, plan.area_sqft, plan.area_source,
            None if plan.rooms is None else json.dumps(plan.rooms), plan.area_excludes_garage, plan.area_garage_sqft,
            plan.area_with_parts_sqft, None if plan.room_graph is None else json.dumps(plan.room_graph),
        )
        added += result.endswith(" 1")
    return added


async def walls_for(conn: asyncpg.Connection, listing_ids: Sequence[str]) -> Dict[str, List[Tuple[str, bytes]]]:
    """{listing_id: [(image_key, walls), ...]} for the plans of these
    listings that have a wall map, in key order."""
    rows = await conn.fetch(
        """SELECT listing_id, image_key, walls FROM listing_floorplans
           WHERE listing_id = ANY($1::text[]) AND walls IS NOT NULL
           ORDER BY listing_id, image_key""",
        list(listing_ids),
    )
    result: Dict[str, List[Tuple[str, bytes]]] = {}
    for r in rows:
        result.setdefault(r["listing_id"], []).append((r["image_key"], bytes(r["walls"])))
    return result


async def to_map(conn: asyncpg.Connection, everything: bool = False,
                 limit: Optional[int] = None) -> List[Tuple[str, str]]:
    """(listing_id, image_key) of the plans without a wall map, or of
    every plan."""
    rows = await conn.fetch(
        """SELECT listing_id, image_key FROM listing_floorplans
           WHERE $1 OR walls IS NULL
           ORDER BY listing_id, image_key
           LIMIT $2""",
        everything, limit,
    )
    return [(r["listing_id"], r["image_key"]) for r in rows]


async def set_walls(conn: asyncpg.Connection, listing_id: str, image_key: str, walls: Optional[bytes]) -> None:
    await conn.execute(
        "UPDATE listing_floorplans SET walls = $3 WHERE listing_id = $1 AND image_key = $2",
        listing_id, image_key, walls,
    )


async def to_read(conn: asyncpg.Connection, everything: bool = False,
                  limit: Optional[int] = None, without_total: bool = False,
                  garage_unknown: bool = False) -> List[Tuple[str, str]]:
    """(listing_id, image_key) of the plans without a floor area, with
    without_total also those with only their rooms' sum, with
    garage_unknown also those whose rooms name a garage and whose area is
    not known to count it or not (Alembic 043), or of every plan (FR-7.19)."""
    rows = await conn.fetch(
        """SELECT listing_id, image_key FROM listing_floorplans
           WHERE $1 OR area_sqft IS NULL OR ($3 AND area_source = 'ROOMS')
              OR ($4 AND area_excludes_garage IS NULL AND rooms @> '[{"kind": "garage"}]')
           ORDER BY listing_id, image_key
           LIMIT $2""",
        everything, limit, without_total, garage_unknown,
    )
    return [(r["listing_id"], r["image_key"]) for r in rows]


async def set_area(conn: asyncpg.Connection, listing_id: str, image_key: str,
                   area_sqft: Optional[int], area_source: Optional[str],
                   excludes_garage: Optional[bool] = None, garage_sqft: Optional[int] = None,
                   with_parts_sqft: Optional[int] = None) -> None:
    """Store a plan's floor area, whether it leaves the garage out, the
    garage's own area and the total with the parts printed apart (all None
    with no area)."""
    known = area_sqft is not None
    await conn.execute(
        """UPDATE listing_floorplans SET area_sqft = $3, area_source = $4, area_excludes_garage = $5,
                                         area_garage_sqft = $6, area_with_parts_sqft = $7
           WHERE listing_id = $1 AND image_key = $2""",
        listing_id, image_key, area_sqft, area_source, excludes_garage if known else None,
        garage_sqft if known else None, with_parts_sqft if known else None,
    )


async def areas_for(conn: asyncpg.Connection,
                    listing_ids: Sequence[str]) -> Dict[str, List[Tuple[str, Optional[int], Optional[str]]]]:
    """{listing_id: [(image_key, area_sqft, area_source), ...]} for every
    stored plan of these listings, read or not, in key order."""
    rows = await conn.fetch(
        """SELECT listing_id, image_key, area_sqft, area_source FROM listing_floorplans
           WHERE listing_id = ANY($1::text[])
           ORDER BY listing_id, image_key""",
        list(listing_ids),
    )
    result: Dict[str, List[Tuple[str, Optional[int], Optional[str]]]] = {}
    for r in rows:
        result.setdefault(r["listing_id"], []).append((r["image_key"], r["area_sqft"], r["area_source"]))
    return result


async def rooms_to_read(conn: asyncpg.Connection, everything: bool = False,
                        limit: Optional[int] = None) -> List[Tuple[str, str]]:
    """(listing_id, image_key) of the plans whose rooms are not read yet,
    or of every plan (FR-7.21)."""
    rows = await conn.fetch(
        """SELECT listing_id, image_key FROM listing_floorplans
           WHERE $1 OR rooms IS NULL
           ORDER BY listing_id, image_key
           LIMIT $2""",
        everything, limit,
    )
    return [(r["listing_id"], r["image_key"]) for r in rows]


async def set_rooms(conn: asyncpg.Connection, listing_id: str, image_key: str,
                    rooms: Optional[List[Dict[str, Any]]]) -> None:
    """Store a plan's rooms as JSON objects; [] when it names none."""
    await conn.execute(
        "UPDATE listing_floorplans SET rooms = $3::jsonb WHERE listing_id = $1 AND image_key = $2",
        listing_id, image_key, None if rooms is None else json.dumps(rooms),
    )


# A floor the room graph names as a building apart from the house, as
# outbuilding_m2 knows one (db/estimate_price.sql).
APART_FLOOR = (r"out ?-?build|building ?[2-9]|external|summer ?house|log cabin"
               r"|garden (office|room|studio|building)|detached (office|studio|building|room)")


async def graphs_to_read(conn: asyncpg.Connection, everything: bool = False, limit: Optional[int] = None,
                         listing_ids: Optional[Sequence[str]] = None) -> List[Tuple[str, str]]:
    """(listing_id, image_key) of the plans whose room graph is not read
    yet, or of every plan, or of these listings' plans (FR-7.23): those of
    listings still on the market first. A graph read before the sizes of
    the buildings apart were, or whether the total counts them (FR-12.21),
    is read again where it has one."""
    rows = await conn.fetch(
        """SELECT f.listing_id, f.image_key FROM listing_floorplans f
           LEFT JOIN v_listing_latest v ON v.listing_id = f.listing_id
           LEFT JOIN statuses st ON st.id = v.status_id
           WHERE ($1 OR f.room_graph IS NULL
                  OR (jsonb_typeof(f.room_graph -> 'apart') = 'array' AND f.room_graph -> 'apart' <> '[]'
                      AND NOT f.room_graph ? 'apart_counted')
                  OR (NOT f.room_graph ? 'apart' AND EXISTS (
                      SELECT 1 FROM jsonb_array_elements(CASE WHEN jsonb_typeof(f.room_graph -> 'floors') = 'array'
                                                              THEN f.room_graph -> 'floors' ELSE '[]' END) fl
                      WHERE fl ->> 'floor' ~* $4)))
             AND ($3::text[] IS NULL OR f.listing_id = ANY($3::text[]))
           ORDER BY coalesce(upper(st.name) = 'OFF THE MARKET', false), f.listing_id, f.image_key
           LIMIT $2""",
        everything or listing_ids is not None, limit, None if listing_ids is None else list(listing_ids),
        APART_FLOOR,
    )
    return [(r["listing_id"], r["image_key"]) for r in rows]


async def graph_costs(conn: asyncpg.Connection) -> Tuple[int, Dict[str, Tuple[int, int]]]:
    """How many plans have their room graph read, and the tokens their
    readings took, by model: (plans, {model: (input, output)})."""
    plans = await conn.fetchval("SELECT count(*) FROM listing_floorplans WHERE room_graph ? 'tokens'")
    rows = await conn.fetch(
        """SELECT t.key AS model, sum((t.value ->> 0)::bigint) AS sent, sum((t.value ->> 1)::bigint) AS got
           FROM listing_floorplans f, jsonb_each(f.room_graph -> 'tokens') t
           WHERE jsonb_typeof(f.room_graph -> 'tokens') = 'object'
           GROUP BY t.key""")
    return plans, {r["model"]: (int(r["sent"] or 0), int(r["got"] or 0)) for r in rows}


async def set_graph(conn: asyncpg.Connection, listing_id: str, image_key: str, graph: Optional[Dict[str, Any]]) -> None:
    """Store a plan's room graph (utils/floorplan_graph.py: RoomGraph.as_json)."""
    await conn.execute(
        "UPDATE listing_floorplans SET room_graph = $3::jsonb WHERE listing_id = $1 AND image_key = $2",
        listing_id, image_key, None if graph is None else json.dumps(graph),
    )


async def rooms_for(conn: asyncpg.Connection,
                    listing_ids: Sequence[str]) -> Dict[str, List[Tuple[str, Optional[List[Dict[str, Any]]]]]]:
    """{listing_id: [(image_key, rooms or None), ...]} for every stored plan
    of these listings, read or not, in key order."""
    rows = await conn.fetch(
        """SELECT listing_id, image_key, rooms::text AS rooms FROM listing_floorplans
           WHERE listing_id = ANY($1::text[])
           ORDER BY listing_id, image_key""",
        list(listing_ids),
    )
    result: Dict[str, List[Tuple[str, Optional[List[Dict[str, Any]]]]]] = {}
    for r in rows:
        result.setdefault(r["listing_id"], []).append(
            (r["image_key"], None if r["rooms"] is None else json.loads(r["rooms"])))
    return result


# FR-4.14, FR-7.19: the size a listing's plans give it, which the
# location rule prefers to the agent's figure. A plan's total is its own
# drawing's: GIRAFFE360 draws a house one floor per image, each with its
# own "Approximate total area", so the largest total of a listing can be
# one floor. A listing's plans give a size only when every one of them
# printed a total and they agree within SIZE_AGREE (one drawing, or one
# total repeated), or when the largest stands for the whole house: it is
# the sum of the others, or two plans or more print it and the others
# print nothing or less; or when the plans add up as GIRAFFE360 draws a
# house with a garage or outbuilding apart (_of_house); else the agent's
# size counts. Measured on 26
# November 2026: six listings had a floor's area taken for the house's,
# 344 to 541 sq ft against agents' 721 to 1,279.
SIZE_AGREE = 0.02


def _all_totals(f: str) -> str:
    return f"count(*) = count(*) FILTER (WHERE {f}.area_source = 'TOTAL')"


def _totals_agree(f: str) -> str:
    return f"max({f}.area_sqft) <= min({f}.area_sqft) * {1 + SIZE_AGREE}"


def _largest_sums_the_rest(f: str) -> str:
    """A house drawn one floor per plan with one plan of the whole house
    besides (GIRAFFE360: Floor 0 481 ft², Floor 1 427 ft², both 908 ft²):
    three plans or more, the largest total the sum of the others within
    SIZE_AGREE."""
    return (f"count(*) >= 3 AND abs(2 * max({f}.area_sqft) - sum({f}.area_sqft)) "
            f"<= {SIZE_AGREE} * max({f}.area_sqft)")


def _largest_repeated(f: str) -> str:
    """The plan of the whole house printed twice or more, with plans that
    print no area or a smaller total besides (a floor, an outbuilding): the
    largest total on two plans or more within SIZE_AGREE, and no plan's
    figure a sum of its rooms."""
    return (f"count(*) FILTER (WHERE {f}.area_source = 'ROOMS') = 0 AND count({f}.area_sqft) >= 2 "
            f"AND (array_agg({f}.area_sqft ORDER BY {f}.area_sqft DESC NULLS LAST))[2] * {1 + SIZE_AGREE} "
            f">= max({f}.area_sqft)")


def _whole_house(f: str) -> str:
    """The largest plan stands for the house (_largest_sums_the_rest,
    _largest_repeated)."""
    return f"(({_all_totals(f)} AND {_largest_sums_the_rest(f)}) OR {_largest_repeated(f)})"


def _of_largest(f: str, value: str) -> str:
    """value on the plan with the largest total."""
    return f"(array_agg({value} ORDER BY {f}.area_sqft DESC NULLS LAST))[1]"


# GIRAFFE360 draws a house with a garage or outbuilding as plans of each
# floor, of the house (Building 1, the floors' sum), of the garage
# (Building 2) and of all the buildings, the largest: 368, 334, 702, 152
# and 854 sq ft on 93596820. At least this many plans: two floors, the
# house, a part and all.
HOUSE_AND_PARTS_PLANS = 5


def _of_house(f: str, value: str) -> str:
    """value on the plan of the house, when a listing's plans are drawn
    so: HOUSE_AND_PARTS_PLANS or more, every one printing a total, and one
    of them, the house, at least half the largest, with the totals adding
    up to twice the largest plus the house's within SIZE_AGREE of the
    largest (the floors add up to the house, the house and the parts to
    the largest); else NULL."""
    # count(*) would count the subquery's rows: the plans' test stays outside it.
    return (f"CASE WHEN {_all_totals(f)} AND count(*) >= {HOUSE_AND_PARTS_PLANS} THEN "
            f"(SELECT t.v FROM unnest(array_agg({f}.area_sqft), array_agg({value})) AS t(a, v) "
            f"WHERE t.a < max({f}.area_sqft) AND 2 * t.a >= max({f}.area_sqft) "
            f"AND abs(sum({f}.area_sqft) - 2 * max({f}.area_sqft) - t.a) <= {SIZE_AGREE} * max({f}.area_sqft) "
            f"ORDER BY t.a DESC LIMIT 1) END")


def _per_plan(f: str, value: str, of_house: Optional[str] = None) -> str:
    """value when the listing's plans give its size: of every plan, when
    their totals agree and so does value; of the plan of the whole house
    (_whole_house); or, when the plans draw the house with its parts apart,
    of_house, by default value on the house's plan (_of_house); else
    NULL."""
    return (f"CASE WHEN {_all_totals(f)} AND {_totals_agree(f)} THEN "
            f"CASE WHEN count(*) = count({value}) AND max({value}) <= min({value}) * {1 + SIZE_AGREE} "
            f"THEN max({value}) END "
            f"WHEN {_whole_house(f)} THEN {_of_largest(f, value)} "
            f"ELSE {of_house or _of_house(f, value)} END")


def measured_size_sql(alias: str = "f") -> str:
    """The aggregate that gives a listing's measured size over its rows of
    listing_floorplans (named alias), or NULL: every plan prints a total
    and the totals agree within SIZE_AGREE, or the largest stands for the
    house (_whole_house); or the house's plan, when the plans draw it with
    its parts apart (_of_house)."""
    f = alias
    return (f"CASE WHEN ({_all_totals(f)} AND {_totals_agree(f)}) OR {_whole_house(f)} "
            f"THEN max({f}.area_sqft) ELSE {_of_house(f, f'{f}.area_sqft')} END")


def measured_living_sql(alias: str = "f") -> str:
    """The aggregate that gives a listing's measured living area over its
    rows of listing_floorplans, or NULL: when its plans give its size
    (measured_size_sql), the living area (Alembic 043) of every plan,
    agreeing within SIZE_AGREE, or of the plan of the whole house."""
    f = alias
    return _per_plan(f, f"{f}.living_area_sqft")


def measured_gross_sql(alias: str = "f") -> str:
    """The aggregate that gives a listing's measured size with the parts
    its plans print apart over its rows of listing_floorplans, or NULL:
    when its plans give its size (measured_size_sql), each plan's total
    with those parts (Alembic 045, "Approximate Area = 814 sq ft /
    Outbuilding = 357 sq ft / Total = 1171 sq ft"), or else its total
    with the garage when it states the total without the garage and
    prints the garage's own area (Alembic 044, "Approximate total area
    1018 ft² / Garage 152 ft²"), as _per_plan takes it; or the plan of
    all the buildings, when the plans draw the house with its parts apart
    (_of_house). Agents often quote that figure."""
    f = alias
    gross = (f"coalesce({f}.area_with_parts_sqft, "
             f"CASE WHEN {f}.area_excludes_garage THEN {f}.area_sqft + {f}.area_garage_sqft END)")
    all_buildings = f"CASE WHEN {_of_house(f, f'{f}.area_sqft')} IS NOT NULL THEN max({f}.area_sqft) END"
    return _per_plan(f, gross, all_buildings)


def plan_sizes_view_sql() -> str:
    """v_plan_sizes: each listing with a stored plan, with the size and the
    living area its plans give it (measured_size_sql, measured_living_sql),
    NULL where they do not. db/estimate_price.sql values a house by them,
    or else by the agent's size. Alembic creates the view (revision 047)
    from this rule as it stood: a change to the rule needs a revision that
    creates it again, which tests/unit/db/test_plan_sizes_view.py asks for."""
    return ("CREATE OR REPLACE VIEW v_plan_sizes AS\n"
            f"SELECT f.listing_id,\n       {measured_size_sql()} AS size_sqft,\n"
            f"       {measured_living_sql()} AS living_sqft\n"
            "FROM listing_floorplans f\nGROUP BY f.listing_id")


async def measured_grosses(conn: asyncpg.Connection, listing_ids: Sequence[str]) -> Dict[str, Optional[int]]:
    """{listing_id: the size with its garage its plans give, or None} for
    the listings with a stored plan (measured_gross_sql)."""
    rows = await conn.fetch(
        f"""SELECT f.listing_id, {measured_gross_sql()} AS gross FROM listing_floorplans f
            WHERE f.listing_id = ANY($1::text[]) GROUP BY f.listing_id""",
        list(listing_ids),
    )
    return {r["listing_id"]: r["gross"] for r in rows}


async def measured_livings(conn: asyncpg.Connection, listing_ids: Sequence[str]) -> Dict[str, Optional[int]]:
    """{listing_id: the living area its plans give, or None} for the
    listings with a stored plan (measured_living_sql)."""
    rows = await conn.fetch(
        f"""SELECT f.listing_id, {measured_living_sql()} AS living FROM listing_floorplans f
            WHERE f.listing_id = ANY($1::text[]) GROUP BY f.listing_id""",
        list(listing_ids),
    )
    return {r["listing_id"]: r["living"] for r in rows}


async def measured_sizes(conn: asyncpg.Connection, listing_ids: Sequence[str]) -> Dict[str, Optional[int]]:
    """{listing_id: the size its plans give, or None} for the listings with
    a stored plan (measured_size_sql)."""
    rows = await conn.fetch(
        f"""SELECT f.listing_id, {measured_size_sql()} AS measured FROM listing_floorplans f
            WHERE f.listing_id = ANY($1::text[]) GROUP BY f.listing_id""",
        list(listing_ids),
    )
    return {r["listing_id"]: r["measured"] for r in rows}


def area_text(area_sqft: Optional[int], area_source: Optional[str]) -> str:
    """'874 sq ft printed', '612 sq ft from its rooms', or 'no floor area'."""
    if area_sqft is None:
        return "no floor area"
    return f"{area_sqft:,} sq ft " + ("printed" if area_source == "TOTAL" else "from its rooms")


async def with_walls(conn: asyncpg.Connection) -> List[str]:
    """The listings with at least one plan that has a wall map."""
    rows = await conn.fetch(
        "SELECT DISTINCT listing_id FROM listing_floorplans WHERE walls IS NOT NULL ORDER BY listing_id")
    return [r["listing_id"] for r in rows]


# FR-7.17: pairs of listings known to be one house, because they are in
# one dwelling, with a wall map on both sides; for the threshold.
SAME_HOUSE_PAIRS_SQL = """
    SELECT a.listing_id AS listing_id_a, b.listing_id AS listing_id_b
    FROM listings a
    JOIN listings b ON b.dwelling_id = a.dwelling_id AND b.listing_id > a.listing_id
    WHERE EXISTS (SELECT 1 FROM listing_floorplans f WHERE f.listing_id = a.listing_id AND f.walls IS NOT NULL)
      AND EXISTS (SELECT 1 FROM listing_floorplans f WHERE f.listing_id = b.listing_id AND f.walls IS NOT NULL)
    ORDER BY 1, 2
"""

# Pairs rejected or marked as neighbours by hand: different houses, with a
# wall map on both sides.
MARKED_APART_SQL = """
    SELECT m.listing_id_a, m.listing_id_b, m.status
    FROM listing_matches m
    WHERE m.status <> 'active'
      AND EXISTS (SELECT 1 FROM listing_floorplans f WHERE f.listing_id = m.listing_id_a AND f.walls IS NOT NULL)
      AND EXISTS (SELECT 1 FROM listing_floorplans f WHERE f.listing_id = m.listing_id_b AND f.walls IS NOT NULL)
    ORDER BY 1, 2
"""


async def same_house_pairs(conn: asyncpg.Connection) -> List[Tuple[str, str]]:
    return [(r["listing_id_a"], r["listing_id_b"]) for r in await conn.fetch(SAME_HOUSE_PAIRS_SQL)]


async def marked_apart(conn: asyncpg.Connection) -> Dict[Tuple[str, str], str]:
    """{(listing, listing): 'rejected' or 'neighbour'}, the pair in ID order."""
    return {(r["listing_id_a"], r["listing_id_b"]): r["status"] for r in await conn.fetch(MARKED_APART_SQL)}


async def to_backfill(conn: asyncpg.Connection, limit: Optional[int] = None) -> List[str]:
    """Listings to read the floorplans of (BACKFILL_SQL)."""
    rows = await conn.fetch(BACKFILL_SQL, limit)
    return [r["listing_id"] for r in rows]
