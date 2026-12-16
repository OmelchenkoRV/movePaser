"""
listing_matches: one row per matched pair of listings, kept as evidence
(FR-4.5, FR-4.6).

A row holds the pair in ID order (listing_id_a < listing_id_b), its
confidence (MATCH or POSSIBLE), what it rests on (LOCATION, ADDRESS,
PHOTO_HASH, FLOORPLAN or MANUAL), the number of matching photo pairs when
photos were compared, the overlay of the two listings' floorplans when
they were compared, and whether it is active or was rejected by hand.
Later evidence updates the same row: it can raise a POSSIBLE to a MATCH
but never lowers a MATCH, a confirmation by hand keeps its MANUAL basis,
a floorplan match is not replaced by a location match, and a rejected
pair stays rejected until it is confirmed by hand.

The features the matcher compares come from each listing's latest
snapshot: bedrooms, property type, coordinates, size, and the street
text and postcode of its address; and from its floorplans the floor area
they print, when every plan prints one and they agree (measured_size,
FR-7.19, db/repositories/floorplans.py), the living area they give,
the total less the garage and porch (measured_living, Alembic 043), and
the total with the garage when they print it apart (measured_gross).
"""
import logging
from decimal import Decimal
from typing import Dict, List, Optional, Sequence, Tuple

import asyncpg

from db.repositories.floorplans import measured_gross_sql, measured_living_sql, measured_size_sql, overlay_text
from db.repositories.photos import share_text

logger = logging.getLogger(__name__)

MATCH = "MATCH"
POSSIBLE = "POSSIBLE"

# Candidates off the market longer than this are no longer compared,
# unless their house is watched (FR-4.2).
OFF_MARKET_CANDIDATE_DAYS = 90

# Position tolerance for a location match (FR-4.3), in degrees: about
# 33 m north-south and 35 m east-west at Reading's latitude. Settings
# (location.latitude_tolerance and location.longitude_tolerance,
# db/app_settings.py); these are their defaults.
LATITUDE_TOLERANCE = 0.0003
LONGITUDE_TOLERANCE = 0.0005

_FEATURES_SQL = """
    SELECT l.listing_id,
           l.dwelling_id,
           l.agent_id,
           v.bedrooms,
           v.property_type_id,
           v.latitude,
           v.longitude,
           v.size,
           (SELECT """ + measured_size_sql() + """ FROM listing_floorplans f
             WHERE f.listing_id = l.listing_id) AS measured_size,
           (SELECT """ + measured_living_sql() + """ FROM listing_floorplans f
             WHERE f.listing_id = l.listing_id) AS measured_living,
           (SELECT """ + measured_gross_sql() + """ FROM listing_floorplans f
             WHERE f.listing_id = l.listing_id) AS measured_gross,
           v.address_id,
           v.created_at            AS latest_at,
           a.building,
           CASE WHEN pl.place_type = 'postcode' THEN pl.name END AS address_postcode,
           st.name                 AS status,
           d.paon,
           d.postcode              AS dwelling_postcode,
           d.created_at            AS dwelling_created_at
    FROM listings l
    JOIN dwellings d          ON d.id = l.dwelling_id
    JOIN v_listing_latest v   ON v.listing_id = l.listing_id
    LEFT JOIN statuses st     ON st.id = v.status_id
    LEFT JOIN addresses a     ON a.id = v.address_id
    LEFT JOIN places pl       ON pl.id = a.place_id
"""

# A candidate is live, went off the market within $days, or belongs to a
# watched house ($watched, bigint[]) whatever its age (FR-4.2).
_CANDIDATE_FILTER = """
      AND d.merged_into IS NULL
      AND (UPPER(COALESCE(st.name, '')) <> 'OFF THE MARKET'
           OR v.created_at > now() - make_interval(days => {days})
           OR l.dwelling_id = ANY({watched}::bigint[]))
"""

LISTING_FEATURES_SQL = _FEATURES_SQL + " WHERE l.listing_id = $1"

# Same bedrooms and type, and the same address or a close position.
# $1 listing, $2 its dwelling, $3 bedrooms, $4 type, $5 address,
# $6 latitude, $7 longitude, $8 days, $9 watched dwellings, $10 and $11
# the latitude and longitude tolerances in degrees.
LOCATION_CANDIDATES_SQL = _FEATURES_SQL + """
    WHERE l.listing_id <> $1
      AND l.dwelling_id <> $2
      AND v.bedrooms = $3
      AND v.property_type_id = $4
      AND (v.address_id = $5
           OR (abs(v.latitude - $6::numeric) < $10::numeric AND abs(v.longitude - $7::numeric) < $11::numeric))
""" + _CANDIDATE_FILTER.format(days="$8", watched="$9")

# Same postcode, and the same house number on the dwelling or at the start
# of the street text. $1 listing, $2 its dwelling, $3 postcode (no
# spaces, upper case), $4 house number (normalised), $5 a regex for the
# number at the start of the street text, $6 days, $7 watched dwellings.
ADDRESS_CANDIDATES_SQL = _FEATURES_SQL + """
    WHERE l.listing_id <> $1
      AND l.dwelling_id <> $2
      AND (upper(replace(d.postcode, ' ', '')) = $3
           OR (pl.place_type = 'postcode' AND upper(replace(pl.name, ' ', '')) = $3))
      AND (upper(replace(d.paon, ' ', '')) = $4 OR a.building ~* $5)
""" + _CANDIDATE_FILTER.format(days="$6", watched="$7")

# FR-7.7: the wider candidates of photo matching: bedrooms at most one
# apart (agents disagree about a box room; db/matching.py holds a pair
# whose counts differ for review), the same type, and the same address or
# a position inside a box around the listing.
# The box is a prefilter; db/photo_matching.py checks the street and the
# distance. $1 listing, $2 its dwelling, $3 bedrooms, $4 type, $5 address,
# $6 latitude, $7 longitude, $8 half the box height and $9 half its width
# in degrees, $10 days, $11 watched dwellings.
WIDE_CANDIDATES_SQL = _FEATURES_SQL + """
    WHERE l.listing_id <> $1
      AND l.dwelling_id <> $2
      AND abs(NULLIF(regexp_replace(v.bedrooms, '[^0-9]', '', 'g'), '')::int
              - NULLIF(regexp_replace($3::text, '[^0-9]', '', 'g'), '')::int) <= 1
      AND v.property_type_id = $4
      AND (v.address_id = $5
           OR (abs(v.latitude - $6::numeric) <= $8::numeric AND abs(v.longitude - $7::numeric) <= $9::numeric))
""" + _CANDIDATE_FILTER.format(days="$10", watched="$11")

# Insert a pair, or update it with new evidence. A MATCH is never lowered
# to POSSIBLE, a MANUAL basis is kept, a POSSIBLE by FLOORPLAN or
# PHOTO_EMBEDDING stays one when the location rule finds the pair again,
# and a pair rejected or marked as neighbours by hand is left alone: then
# no row comes back. $5 is the number of matching photo pairs and $6 the
# photos compared on the smaller side, both NULL when photos were not
# compared.
_RECORD_SQL = """
    INSERT INTO listing_matches (listing_id_a, listing_id_b, confidence, match_basis, photo_matches,
                                 photos_compared)
    VALUES ($1, $2, $3, $4, $5, $6)
    ON CONFLICT (listing_id_a, listing_id_b) DO UPDATE
       SET confidence    = CASE WHEN listing_matches.confidence = 'MATCH' THEN 'MATCH'
                                ELSE EXCLUDED.confidence END,
           match_basis   = CASE WHEN listing_matches.match_basis = 'MANUAL'
                                  OR (listing_matches.confidence = 'MATCH' AND EXCLUDED.confidence <> 'MATCH')
                                  OR (listing_matches.match_basis IN ('FLOORPLAN', 'PHOTO_EMBEDDING')
                                      AND EXCLUDED.match_basis = 'LOCATION' AND EXCLUDED.confidence = 'POSSIBLE')
                                THEN listing_matches.match_basis ELSE EXCLUDED.match_basis END,
           photo_matches = COALESCE(EXCLUDED.photo_matches, listing_matches.photo_matches),
           photos_compared = CASE WHEN EXCLUDED.photo_matches IS NULL THEN listing_matches.photos_compared
                                  ELSE EXCLUDED.photos_compared END,
           updated_at    = CASE WHEN listing_matches.confidence = 'MATCH' OR listing_matches.confidence = EXCLUDED.confidence
                                THEN listing_matches.updated_at ELSE now() END
     WHERE listing_matches.status = 'active'
    RETURNING confidence, match_basis, status, photo_matches, photos_compared, (xmax = 0) AS inserted
"""

# FR-7.18, FR-7.20, FR-7.22: a floorplan match, stored with basis
# FLOORPLAN as POSSIBLE, or as MATCH when the final check merges it ($8),
# with its score ($5), the rooms that agree ($6) and the verdict by rooms
# ($7). On a pair stored before, a MATCH stays one; a POSSIBLE by LOCATION
# becomes one by FLOORPLAN, and a POSSIBLE becoming a MATCH takes the
# basis FLOORPLAN, unless set by hand; the score is updated. updated_at
# stays, so the pair is not pushed again, unless it becomes a MATCH. A pair rejected or marked as neighbours by hand is left alone:
# then no row comes back. $3 and $4 as in _RECORD_SQL: the matching
# photo pairs, however few, and the photos compared, both NULL when no
# photo matches.
_FLOORPLAN_RECORD_SQL = """
    INSERT INTO listing_matches (listing_id_a, listing_id_b, confidence, match_basis, photo_matches,
                                 photos_compared, floorplan_score, floorplan_rooms, floorplan_rooms_verdict)
    VALUES ($1, $2, $8, 'FLOORPLAN', $3, $4, $5, $6, $7)
    ON CONFLICT (listing_id_a, listing_id_b) DO UPDATE
       SET confidence      = CASE WHEN listing_matches.confidence = 'MATCH' THEN 'MATCH'
                                  ELSE EXCLUDED.confidence END,
           match_basis     = CASE WHEN listing_matches.match_basis = 'MANUAL' THEN 'MANUAL'
                                  WHEN listing_matches.confidence = 'POSSIBLE'
                                   AND (listing_matches.match_basis = 'LOCATION' OR EXCLUDED.confidence = 'MATCH')
                                  THEN 'FLOORPLAN' ELSE listing_matches.match_basis END,
           updated_at      = CASE WHEN listing_matches.confidence = 'POSSIBLE' AND EXCLUDED.confidence = 'MATCH'
                                  THEN now() ELSE listing_matches.updated_at END,
           photo_matches   = COALESCE(EXCLUDED.photo_matches, listing_matches.photo_matches),
           photos_compared = CASE WHEN EXCLUDED.photo_matches IS NULL THEN listing_matches.photos_compared
                                  ELSE EXCLUDED.photos_compared END,
           floorplan_score = EXCLUDED.floorplan_score,
           floorplan_rooms = EXCLUDED.floorplan_rooms,
           floorplan_rooms_verdict = EXCLUDED.floorplan_rooms_verdict
     WHERE listing_matches.status = 'active'
    RETURNING confidence, match_basis, status, photo_matches, photos_compared, floorplan_score,
              floorplan_rooms, floorplan_rooms_verdict, (xmax = 0) AS inserted
"""

# FR-7.10, FR-7.11: a tier 2 match, stored as POSSIBLE with basis
# PHOTO_EMBEDDING, its score ($3) and the photos compared on the smaller
# side ($4). On a pair stored before, the confidence stays, a POSSIBLE by
# LOCATION becomes one by PHOTO_EMBEDDING, any other basis stays, and the
# score is updated; updated_at stays, so the pair is not pushed again.
_EMBEDDING_RECORD_SQL = """
    INSERT INTO listing_matches (listing_id_a, listing_id_b, confidence, match_basis, photos_compared,
                                 embedding_score)
    VALUES ($1, $2, 'POSSIBLE', 'PHOTO_EMBEDDING', $4, $3)
    ON CONFLICT (listing_id_a, listing_id_b) DO UPDATE
       SET match_basis     = CASE WHEN listing_matches.match_basis = 'LOCATION'
                                   AND listing_matches.confidence = 'POSSIBLE'
                                  THEN 'PHOTO_EMBEDDING' ELSE listing_matches.match_basis END,
           photos_compared = COALESCE(listing_matches.photos_compared, EXCLUDED.photos_compared),
           embedding_score = EXCLUDED.embedding_score
     WHERE listing_matches.status = 'active'
    RETURNING confidence, match_basis, status, photo_matches, photos_compared, embedding_score,
              (xmax = 0) AS inserted
"""

# Pairs with what a person needs to judge them, newest first; {where}
# picks them.
_PAIRS_SQL = """
    SELECT m.listing_id_a, m.listing_id_b, m.match_basis, m.detected_at, m.photo_matches,
           m.photos_compared, m.floorplan_score, m.floorplan_rooms, m.floorplan_rooms_verdict,
           m.embedding_score, a_side.summary AS a, b_side.summary AS b
    FROM listing_matches m
    CROSS JOIN LATERAL (
        SELECT jsonb_build_object(
                   'dwelling_id', l.dwelling_id, 'agent', ag.name, 'price', v.price,
                   'status', st.name, 'bedrooms', v.bedrooms, 'building', a.building) AS summary
        FROM listings l
        JOIN v_listing_latest v ON v.listing_id = l.listing_id
        LEFT JOIN agents ag     ON ag.id = l.agent_id
        LEFT JOIN statuses st   ON st.id = v.status_id
        LEFT JOIN addresses a   ON a.id = v.address_id
        WHERE l.listing_id = m.listing_id_a
    ) a_side
    CROSS JOIN LATERAL (
        SELECT jsonb_build_object(
                   'dwelling_id', l.dwelling_id, 'agent', ag.name, 'price', v.price,
                   'status', st.name, 'bedrooms', v.bedrooms, 'building', a.building) AS summary
        FROM listings l
        JOIN v_listing_latest v ON v.listing_id = l.listing_id
        LEFT JOIN agents ag     ON ag.id = l.agent_id
        LEFT JOIN statuses st   ON st.id = v.status_id
        LEFT JOIN addresses a   ON a.id = v.address_id
        WHERE l.listing_id = m.listing_id_b
    ) b_side
    WHERE {where}
    ORDER BY m.detected_at DESC
"""

# Possible matches still waiting for a decision.
POSSIBLE_MATCHES_SQL = _PAIRS_SQL.format(where="m.status = 'active' AND m.confidence = 'POSSIBLE'")

# FR-7.6: photo matches that merged on a share below $1, before that
# share held them back, and that nobody has confirmed since (a confirm
# makes the basis MANUAL). A match stored before revision 024 has no
# number compared and is listed too.
LOW_SHARE_MERGES_SQL = _PAIRS_SQL.format(where="""
        m.status = 'active' AND m.confidence = 'MATCH' AND m.match_basis = 'PHOTO_HASH'
        AND (COALESCE(m.photos_compared, 0) = 0 OR m.photo_matches::numeric / m.photos_compared < $1)""")


def rooms_text(rooms: Optional[int], verdict: Optional[str]) -> str:
    """The plans compared by their rooms (FR-7.22), for a person; empty
    when too few rooms were read to tell, or they were not compared."""
    if verdict == "same":
        return f"{rooms} rooms agree"
    if verdict == "mirrored":
        return f"plans are mirror images, {rooms} rooms agree: likely neighbours"
    if verdict == "different":
        return "rooms differ"
    return ""


def evidence_text(row: Dict) -> str:
    """What was measured for a stored pair, for a person: how well the
    floorplans overlay, what their rooms say, how many photos match and
    how alike tier 2 finds the others, as far as each was compared. Empty
    when none was."""
    parts = []
    if row.get("floorplan_score") is not None:
        parts.append(overlay_text(row["floorplan_score"]))
    if rooms_text(row.get("floorplan_rooms"), row.get("floorplan_rooms_verdict")):
        parts.append(rooms_text(row.get("floorplan_rooms"), row.get("floorplan_rooms_verdict")))
    if row.get("photo_matches"):
        parts.append(share_text(row["photo_matches"], row.get("photos_compared")))
    if row.get("embedding_score") is not None:
        parts.append(f"other photos alike at {row['embedding_score']:.2f} by tier 2")
    return "; ".join(parts)


def ordered_pair(listing_a: str, listing_b: str) -> Tuple[str, str]:
    """The pair as stored: listing_id_a < listing_id_b."""
    return (listing_a, listing_b) if listing_a < listing_b else (listing_b, listing_a)


class MatchRepository:
    def __init__(self, pool: asyncpg.Pool):
        self.pool = pool

    async def features(self, listing_id: str) -> Optional[Dict]:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(LISTING_FEATURES_SQL, listing_id)
        return dict(row) if row else None

    async def location_candidates(self, target: Dict, watched: Sequence[int],
                                  latitude_tolerance: float = LATITUDE_TOLERANCE,
                                  longitude_tolerance: float = LONGITUDE_TOLERANCE) -> List[Dict]:
        if target["bedrooms"] is None or target["property_type_id"] is None:
            return []
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                LOCATION_CANDIDATES_SQL,
                target["listing_id"], target["dwelling_id"], target["bedrooms"],
                target["property_type_id"], target["address_id"],
                target["latitude"], target["longitude"],
                OFF_MARKET_CANDIDATE_DAYS, list(watched),
                Decimal(str(latitude_tolerance)), Decimal(str(longitude_tolerance)),
            )
        return [dict(r) for r in rows]

    async def wide_candidates(self, target: Dict, watched: Sequence[int], lat_degrees: float,
                              lon_degrees: float) -> List[Dict]:
        """FR-7.7: candidates inside a box of the given half-size."""
        if target["bedrooms"] is None or target["property_type_id"] is None:
            return []
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                WIDE_CANDIDATES_SQL,
                target["listing_id"], target["dwelling_id"], target["bedrooms"],
                target["property_type_id"], target["address_id"],
                target["latitude"], target["longitude"], lat_degrees, lon_degrees,
                OFF_MARKET_CANDIDATE_DAYS, list(watched),
            )
        return [dict(r) for r in rows]

    async def address_candidates(
        self, target: Dict, postcode: str, house_number: str, number_regex: str, watched: Sequence[int],
    ) -> List[Dict]:
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                ADDRESS_CANDIDATES_SQL,
                target["listing_id"], target["dwelling_id"], postcode, house_number, number_regex,
                OFF_MARKET_CANDIDATE_DAYS, list(watched),
            )
        return [dict(r) for r in rows]

    async def record(self, listing_a: str, listing_b: str, confidence: str, basis: str,
                     photo_matches: Optional[int] = None, photos_compared: Optional[int] = None) -> Optional[Dict]:
        """Store or update the evidence for a pair. None when the pair was
        rejected or marked as neighbours by hand and is left as it is."""
        a, b = ordered_pair(listing_a, listing_b)
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(_RECORD_SQL, a, b, confidence, basis, photo_matches, photos_compared)
        return dict(row) if row else None

    async def record_embedding(self, listing_a: str, listing_b: str, score: float,
                               photos_compared: Optional[int] = None) -> Optional[Dict]:
        """Store a tier 2 match (_EMBEDDING_RECORD_SQL): always POSSIBLE.
        None when the pair was rejected or marked as neighbours by hand."""
        a, b = ordered_pair(listing_a, listing_b)
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(_EMBEDDING_RECORD_SQL, a, b, score, photos_compared)
        return dict(row) if row else None

    async def record_floorplan(self, listing_a: str, listing_b: str, score: float,
                               photo_matches: Optional[int] = None,
                               photos_compared: Optional[int] = None,
                               rooms: Optional[int] = None, rooms_verdict: Optional[str] = None,
                               confidence: str = POSSIBLE) -> Optional[Dict]:
        """Store a floorplan match (_FLOORPLAN_RECORD_SQL): POSSIBLE, or
        MATCH when the final check merges it (db/merge_check.py). None
        when the pair was rejected or marked as neighbours by hand."""
        a, b = ordered_pair(listing_a, listing_b)
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(_FLOORPLAN_RECORD_SQL, a, b, photo_matches, photos_compared, score,
                                      rooms, rooms_verdict, confidence)
        return dict(row) if row else None

    async def get(self, listing_a: str, listing_b: str) -> Optional[Dict]:
        a, b = ordered_pair(listing_a, listing_b)
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM listing_matches WHERE listing_id_a = $1 AND listing_id_b = $2", a, b)
        return dict(row) if row else None

    async def for_listings(self, listing_ids: Sequence[str]) -> List[Dict]:
        """Every match that involves these listings, whatever its status."""
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """SELECT * FROM listing_matches
                   WHERE listing_id_a = ANY($1::text[]) OR listing_id_b = ANY($1::text[])
                   ORDER BY detected_at""",
                list(listing_ids),
            )
        return [dict(r) for r in rows]

    async def possible(self) -> List[Dict]:
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(POSSIBLE_MATCHES_SQL)
        return [dict(r) for r in rows]

    async def low_share_merges(self, min_share: float) -> List[Dict]:
        """Photo merges below min_share that nobody has confirmed (FR-7.6),
        to review: confirm or reject each."""
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(LOW_SHARE_MERGES_SQL, Decimal(str(min_share)))
        return [dict(r) for r in rows]
