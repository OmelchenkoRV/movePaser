"""
The watchlist: one row per watched house, keyed by dwelling (FR-1).

The watchlist is read and written only through this module, so a later
per-user version has one place to add its user filter (NFR-15). That
includes the nightly deactivation, whose SQL lives here and is run by
the cleanup task.
"""
import json
import logging
from datetime import datetime, timedelta
from typing import Dict, List, Optional

import asyncpg

from db.repositories.neighbours import neighbours_of_dwellings

logger = logging.getLogger(__name__)

DEFAULT_CHECK_EVERY = timedelta(hours=8)        # FR-1.3
HOT_CHECK_EVERY = timedelta(hours=1)            # FR-1.4
OFF_MARKET_CHECK_EVERY = timedelta(hours=24)    # FR-2.3
WATCH_INACTIVE_AFTER_DAYS = 90                  # FR-1.9
MAX_WATCHED_HOUSES = 20                         # NFR-1
MAX_HOT_HOUSES = 10                             # NFR-1
FULL_SCRAPE_EVERY = timedelta(hours=24)         # FR-2.14
CHECK_FAILING_AFTER = 5                         # FR-2.13, FR-6.2

# FR-2.2, FR-2.3: the listings of watched houses that are due a light
# check, oldest check first. A live listing is due when it is completed
# and its last check is older than the house's effective interval (the
# hot interval inside a hot window); a listing stored as OFF THE MARKET is
# due once a day. A listing with no snapshot yet is not due: it waits idle
# for its first scrape. The columns match fetch_candidates() in the
# freshness audit, so each row can go to decide_and_apply().
# Bind $1 = now, $2 = hot interval, $3 = off-market interval.
DUE_LISTINGS_SQL = """
    SELECT vll.listing_id,
           vll.price AS latest_price,
           s.name    AS latest_status_name,
           ls.last_checked_at,
           w.dwelling_id
    FROM watchlist w
    JOIN listings l           ON l.dwelling_id  = w.dwelling_id
    JOIN v_listing_latest vll ON vll.listing_id = l.listing_id
    JOIN listing_state ls     ON ls.listing_id  = l.listing_id
    LEFT JOIN statuses s      ON s.id = vll.status_id
    WHERE w.active
      AND ls.scrape_status = 'completed'
      AND (ls.last_checked_at IS NULL
           OR ls.last_checked_at < $1::timestamptz - CASE
                  WHEN LOWER(COALESCE(s.name, '')) = 'off the market' THEN $3::interval
                  WHEN w.hot_until > $1::timestamptz                THEN $2::interval
                  ELSE w.check_every END)
    ORDER BY ls.last_checked_at NULLS FIRST, vll.listing_id
"""

# FR-2.14: live listings of watched houses with no full scrape in the last
# $2 (interval) before $1 (now). Any listing_scrapes row counts, failed
# ones too, so a page that keeps failing is tried once a day, not on every
# run. A listing with no snapshot yet counts as live. The watchlist check
# adds these to its targeted scrape.
FULL_SCRAPE_DUE_SQL = """
    SELECT l.listing_id
    FROM watchlist w
    JOIN listings l              ON l.dwelling_id = w.dwelling_id
    LEFT JOIN v_listing_latest v ON v.listing_id = l.listing_id
    LEFT JOIN statuses st        ON st.id = v.status_id
    WHERE w.active
      AND (st.name IS NULL OR UPPER(st.name) <> 'OFF THE MARKET')
      AND NOT EXISTS (
          SELECT 1 FROM listing_scrapes sc
          WHERE sc.listing_id = l.listing_id
            AND sc.scraped_at > $1::timestamptz - $2::interval
      )
    ORDER BY l.listing_id
"""

# FR-2.13: light-check errors in a row, per listing. An error adds one; any
# other result sets the count back to zero.
RECORD_CHECK_ERROR_SQL = """
    UPDATE listings SET check_errors = check_errors + 1
    WHERE listing_id = $1
    RETURNING check_errors
"""
CLEAR_CHECK_ERRORS_SQL = "UPDATE listings SET check_errors = 0 WHERE listing_id = $1 AND check_errors <> 0"

# FR-2.13, FR-6.2: listings of watched houses whose last $1 or more checks
# failed in a row, with what an alert or the daily email names. {where}
# picks the rows.
_FAILING_CHECKS_SQL = """
    SELECT l.listing_id,
           l.check_errors,
           w.dwelling_id,
           w.reason,
           COALESCE(w.hot_until > now(), false) AS hot,
           d.street,
           a.display_address,
           ag.name AS agent
    FROM watchlist w
    JOIN listings l              ON l.dwelling_id = w.dwelling_id
    JOIN dwellings d             ON d.id = w.dwelling_id
    LEFT JOIN agents ag          ON ag.id = l.agent_id
    LEFT JOIN v_listing_latest v ON v.listing_id = l.listing_id
    LEFT JOIN addresses a        ON a.id = v.address_id
    WHERE w.active
      AND {where}
    ORDER BY l.check_errors DESC, l.listing_id
"""
FAILING_CHECKS_SQL = _FAILING_CHECKS_SQL.format(where="l.check_errors >= $1")

# The same rows for the listings in $1 (text[]) that still fail, to build a
# "check failing" push; a listing whose checks recovered drops out.
FAILING_CHECKS_BY_LISTING_SQL = _FAILING_CHECKS_SQL.format(
    where="l.listing_id = ANY($1::text[]) AND l.check_errors > 0")

# FR-5.1, FR-5.3 to FR-5.7: snapshots of watched houses with what a push
# needs to describe them: the previous snapshot of the same listing, the
# watch's reason and hot window, the listing's agent, and the house's
# listings from v_dwelling_latest. {where} picks the snapshots.
_SNAPSHOT_EVENTS_SQL = """
    SELECT s.id::text              AS snapshot_id,
           s.listing_id,
           s.created_at,
           s.price,
           st.name                 AS status,
           ot.name                 AS offer_type,
           s.description,
           a.display_address,
           prev.id IS NOT NULL     AS has_previous,
           prev.price              AS previous_price,
           prev_st.name            AS previous_status,
           prev_ot.name            AS previous_offer_type,
           prev.description        AS previous_description,
           s.is_auction,
           prev.is_auction         AS previous_is_auction,
           w.dwelling_id,
           w.reason,
           COALESCE(w.hot_until > now(), false) AS hot,
           d.street,
           ag.name                 AS agent,
           dv.listings             AS house_listings
    FROM watchlist w
    JOIN dwellings d          ON d.id = w.dwelling_id
    JOIN listings l           ON l.dwelling_id = w.dwelling_id
    JOIN listing_snapshots s  ON s.listing_id = l.listing_id
    LEFT JOIN statuses st     ON st.id = s.status_id
    LEFT JOIN offer_types ot  ON ot.id = s.offer_type_id
    LEFT JOIN addresses a     ON a.id = s.address_id
    LEFT JOIN agents ag       ON ag.id = l.agent_id
    LEFT JOIN v_dwelling_latest dv ON dv.dwelling_id = w.dwelling_id
    LEFT JOIN LATERAL (
        SELECT p.id, p.price, p.status_id, p.offer_type_id, p.description, p.is_auction
        FROM listing_snapshots p
        WHERE p.listing_id = s.listing_id
          AND p.created_at < s.created_at
        ORDER BY p.created_at DESC
        LIMIT 1
    ) prev ON true
    LEFT JOIN statuses prev_st ON prev_st.id = prev.status_id
    LEFT JOIN offer_types prev_ot ON prev_ot.id = prev.offer_type_id
    WHERE w.active
      AND {where}
    ORDER BY s.created_at, s.listing_id
"""

# FR-5.7: snapshots written after the house was added to the watchlist and
# within the last $1 days, that have no push_log row yet. Adding a house
# therefore pushes none of its history, and a purged log row cannot bring
# back an old change.
NEW_SNAPSHOT_EVENTS_SQL = _SNAPSHOT_EVENTS_SQL.format(where="""s.created_at > w.added_at
      AND s.created_at > now() - make_interval(days => $1)
      AND NOT EXISTS (
          SELECT 1 FROM push_log pl WHERE pl.event_key = 'snapshot:' || s.id::text
      )""")

# The same rows for given snapshot IDs ($1, text[]), to rebuild a push that
# is still unsent from an earlier step.
SNAPSHOT_EVENTS_BY_ID_SQL = _SNAPSHOT_EVENTS_SQL.format(where="s.id::text = ANY($1::text[])")

# FR-5.8: matches that involve a listing of a watched house, with both
# listings and the house. Manual matches are left out: the person who
# confirmed one knows. One event per pair and confidence, so a POSSIBLE
# later confirmed by photos or address is pushed again. {where} picks
# the rows.
_MATCH_EVENTS_SQL = """
    SELECT 'match:' || m.listing_id_a || ':' || m.listing_id_b || ':' || m.confidence AS event_key,
           m.listing_id_a, m.listing_id_b, m.confidence, m.match_basis, m.photo_matches, m.photos_compared,
           m.floorplan_score, m.floorplan_rooms, m.floorplan_rooms_verdict, m.embedding_score, m.updated_at,
           w.dwelling_id,
           w.reason,
           COALESCE(w.hot_until > now(), false) AS hot,
           d.street,
           dv.listings AS house_listings,
           a_side.summary AS listing_a,
           b_side.summary AS listing_b
    FROM listing_matches m
    JOIN listings la ON la.listing_id = m.listing_id_a
    JOIN listings lb ON lb.listing_id = m.listing_id_b
    JOIN watchlist w ON w.active AND w.dwelling_id IN (la.dwelling_id, lb.dwelling_id)
    JOIN dwellings d ON d.id = w.dwelling_id
    LEFT JOIN v_dwelling_latest dv ON dv.dwelling_id = w.dwelling_id
    CROSS JOIN LATERAL (
        SELECT jsonb_build_object(
                   'listing_id', l.listing_id, 'dwelling_id', l.dwelling_id, 'agent', ag.name,
                   'price', v.price, 'status', st.name, 'building', a.building,
                   'is_auction', v.is_auction,
                   'first_seen', (SELECT min(created_at) FROM listing_snapshots s WHERE s.listing_id = l.listing_id)
               ) AS summary
        FROM listings l
        LEFT JOIN v_listing_latest v ON v.listing_id = l.listing_id
        LEFT JOIN agents ag          ON ag.id = l.agent_id
        LEFT JOIN statuses st        ON st.id = v.status_id
        LEFT JOIN addresses a        ON a.id = v.address_id
        WHERE l.listing_id = m.listing_id_a
    ) a_side
    CROSS JOIN LATERAL (
        SELECT jsonb_build_object(
                   'listing_id', l.listing_id, 'dwelling_id', l.dwelling_id, 'agent', ag.name,
                   'price', v.price, 'status', st.name, 'building', a.building,
                   'is_auction', v.is_auction,
                   'first_seen', (SELECT min(created_at) FROM listing_snapshots s WHERE s.listing_id = l.listing_id)
               ) AS summary
        FROM listings l
        LEFT JOIN v_listing_latest v ON v.listing_id = l.listing_id
        LEFT JOIN agents ag          ON ag.id = l.agent_id
        LEFT JOIN statuses st        ON st.id = v.status_id
        LEFT JOIN addresses a        ON a.id = v.address_id
        WHERE l.listing_id = m.listing_id_b
    ) b_side
    WHERE m.status = 'active'
      AND m.match_basis <> 'MANUAL'
      AND {where}
    ORDER BY m.updated_at, m.listing_id_a, m.listing_id_b
"""

# FR-5.7, FR-5.8: matches found or raised after the house was added and
# within the last $1 days, not yet in push_log.
NEW_MATCH_EVENTS_SQL = _MATCH_EVENTS_SQL.format(where="""m.updated_at > w.added_at
      AND m.updated_at > now() - make_interval(days => $1)
      AND NOT EXISTS (
          SELECT 1 FROM push_log pl
          WHERE pl.event_key = 'match:' || m.listing_id_a || ':' || m.listing_id_b || ':' || m.confidence
      )""")

# The same rows for given event keys ($1, text[]), to rebuild an unsent push.
MATCH_EVENTS_BY_KEY_SQL = _MATCH_EVENTS_SQL.format(
    where="('match:' || m.listing_id_a || ':' || m.listing_id_b || ':' || m.confidence) = ANY($1::text[])")

# FR-5.11, FR-5.13: the watch data the daily email shows on a card, for the
# listings in $1 (text[]) that belong to a watched house.
WATCHED_LISTINGS_SQL = """
    SELECT l.listing_id,
           w.dwelling_id,
           w.reason,
           ag.name      AS agent,
           dv.listings  AS house_listings
    FROM listings l
    JOIN watchlist w          ON w.dwelling_id = l.dwelling_id AND w.active
    LEFT JOIN agents ag       ON ag.id = l.agent_id
    LEFT JOIN v_dwelling_latest dv ON dv.dwelling_id = l.dwelling_id
    WHERE l.listing_id = ANY($1::text[])
"""

# FR-1.6: when dwelling $2 (newer) is merged into $1 (older), its watch
# moves to the survivor unless the survivor is already watched. An active
# watch beats an inactive one. Run in order, inside the merge transaction.
MERGE_WATCH_SQL = (
    """DELETE FROM watchlist o
       WHERE o.dwelling_id = $1 AND NOT o.active
         AND EXISTS (SELECT 1 FROM watchlist n WHERE n.dwelling_id = $2 AND n.active)""",
    """UPDATE watchlist SET dwelling_id = $1
       WHERE dwelling_id = $2
         AND NOT EXISTS (SELECT 1 FROM watchlist WHERE dwelling_id = $1)""",
    "DELETE FROM watchlist WHERE dwelling_id = $2 AND dwelling_id <> $1",
)

# FR-1.7: after a rejected match splits dwelling $1, its watch follows the
# listing it was added through. Run inside the split transaction, after
# the listings have moved.
SPLIT_WATCH_SQL = """
    UPDATE watchlist w
       SET dwelling_id = l.dwelling_id
      FROM listings l
     WHERE w.dwelling_id = $1
       AND l.listing_id = w.added_via_listing_id
       AND l.dwelling_id <> $1
"""

# FR-4.2: watched houses, whose listings are match candidates whatever
# their age.
WATCHED_DWELLINGS_SQL = "SELECT dwelling_id FROM watchlist WHERE active"

# FR-1.9: deactivate an active watch once every listing of the house has
# been off the market for WATCH_INACTIVE_AFTER_DAYS. A listing counts as
# off the market from its latest snapshot when that snapshot is OFF THE
# MARKET; a listing with no snapshot yet (added through the CLI before its
# first scrape) counts as live. The row is kept, only marked inactive.
# Bind $1 = the number of days.
DEACTIVATE_STALE_WATCHES_SQL = """
    UPDATE watchlist w
       SET active = false,
           deactivated_at = now()
     WHERE w.active
       AND NOT EXISTS (
           SELECT 1
           FROM listings l
           LEFT JOIN v_listing_latest v ON v.listing_id = l.listing_id
           LEFT JOIN statuses st        ON st.id = v.status_id
           WHERE l.dwelling_id = w.dwelling_id
             AND (v.listing_id IS NULL
                  OR st.name IS NULL
                  OR UPPER(st.name) <> 'OFF THE MARKET'
                  OR v.created_at >= now() - make_interval(days => $1))
       )
"""

# Outcomes of add().
ADDED = "added"
REACTIVATED = "reactivated"
UPDATED = "updated"
LIMIT_REACHED = "limit_reached"     # also returned by set_hot_until()

# Outcomes of set_hot_until().
HOT_SET = "hot_set"
HOT_CLEARED = "hot_cleared"
NOT_WATCHED = "not_watched"

# One writer at a time for the checks against the house limits.
_LIMITS_LOCK_SQL = "SELECT pg_advisory_xact_lock(hashtext('watchlist:limits'))"


class WatchlistRepository:
    """Access to the watchlist table."""

    def __init__(self, pool: asyncpg.Pool):
        self.pool = pool

    async def add(
        self,
        dwelling_id: int,
        via_listing_id: str,
        reason: Optional[str] = None,
        check_every: Optional[timedelta] = None,
        max_houses: int = MAX_WATCHED_HOUSES,
    ) -> str:
        """Watch a house, or update the watch it already has.

        A new watch takes the default interval unless one is given. An
        inactive watch is reactivated through the listing named now. An
        active watch keeps its listing and its start date; a reason or an
        interval given now replaces the stored one. A new or reactivated
        watch is refused with LIMIT_REACHED once max_houses houses are
        watched (NFR-1).
        """
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute(_LIMITS_LOCK_SQL)
                existing = await conn.fetchrow(
                    "SELECT active FROM watchlist WHERE dwelling_id = $1 FOR UPDATE",
                    dwelling_id,
                )
                if (existing is None or not existing["active"]) and (
                    await conn.fetchval("SELECT count(*) FROM watchlist WHERE active") >= max_houses
                ):
                    logger.info(
                        "Watchlist entry refused: house limit reached",
                        extra={"dwelling_id": dwelling_id, "max_houses": max_houses},
                    )
                    return LIMIT_REACHED
                if existing is None:
                    await conn.execute(
                        """INSERT INTO watchlist (dwelling_id, added_via_listing_id, reason, check_every)
                           VALUES ($1, $2, $3, $4)""",
                        dwelling_id, via_listing_id, reason, check_every or DEFAULT_CHECK_EVERY,
                    )
                    outcome = ADDED
                elif not existing["active"]:
                    await conn.execute(
                        """UPDATE watchlist
                              SET active = true,
                                  deactivated_at = NULL,
                                  added_via_listing_id = $2,
                                  added_at = now(),
                                  reason = COALESCE($3, reason),
                                  check_every = COALESCE($4, check_every)
                            WHERE dwelling_id = $1""",
                        dwelling_id, via_listing_id, reason, check_every,
                    )
                    outcome = REACTIVATED
                else:
                    await conn.execute(
                        """UPDATE watchlist
                              SET reason = COALESCE($2, reason),
                                  check_every = COALESCE($3, check_every)
                            WHERE dwelling_id = $1""",
                        dwelling_id, reason, check_every,
                    )
                    outcome = UPDATED
        logger.info(
            "Watchlist entry saved",
            extra={"dwelling_id": dwelling_id, "listing_id": via_listing_id, "outcome": outcome},
        )
        return outcome

    async def deactivate(self, dwelling_id: int) -> bool:
        """Stop watching a house without deleting its row (FR-1.2).
        Returns False when the house had no active watch."""
        async with self.pool.acquire() as conn:
            result = await conn.execute(
                """UPDATE watchlist
                      SET active = false, deactivated_at = now()
                    WHERE dwelling_id = $1 AND active""",
                dwelling_id,
            )
        return result.endswith(" 1")

    async def set_check_every(self, dwelling_id: int, check_every: timedelta) -> bool:
        """Change the interval of an active watch (FR-1.3). Returns False
        when the house has no active watch; it never starts one."""
        async with self.pool.acquire() as conn:
            result = await conn.execute(
                "UPDATE watchlist SET check_every = $2 WHERE dwelling_id = $1 AND active",
                dwelling_id, check_every,
            )
        return result.endswith(" 1")

    async def set_hot_until(
        self,
        dwelling_id: int,
        until: Optional[datetime],
        max_hot: int = MAX_HOT_HOUSES,
    ) -> str:
        """Set or clear the hot window (FR-1.4).

        Returns HOT_SET or HOT_CLEARED; NOT_WATCHED when the house has no
        active watch; LIMIT_REACHED when the house is not in a hot window
        yet and max_hot houses already are (NFR-1). Moving the end of a
        window that is already open is always allowed.
        """
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute(_LIMITS_LOCK_SQL)
                row = await conn.fetchrow(
                    """SELECT COALESCE(hot_until > now(), false) AS hot
                       FROM watchlist WHERE dwelling_id = $1 AND active FOR UPDATE""",
                    dwelling_id,
                )
                if row is None:
                    return NOT_WATCHED
                if until is not None and not row["hot"] and await conn.fetchval(
                    "SELECT count(*) FROM watchlist WHERE active AND hot_until > now()"
                ) >= max_hot:
                    logger.info(
                        "Hot window refused: hot house limit reached",
                        extra={"dwelling_id": dwelling_id, "max_hot": max_hot},
                    )
                    return LIMIT_REACHED
                await conn.execute(
                    "UPDATE watchlist SET hot_until = $2 WHERE dwelling_id = $1",
                    dwelling_id, until,
                )
        return HOT_CLEARED if until is None else HOT_SET

    async def watched_dwelling_ids(self) -> List[int]:
        async with self.pool.acquire() as conn:
            return [r["dwelling_id"] for r in await conn.fetch(WATCHED_DWELLINGS_SQL)]

    async def active_count(self) -> int:
        async with self.pool.acquire() as conn:
            return await conn.fetchval("SELECT count(*) FROM watchlist WHERE active")

    async def get(self, dwelling_id: int) -> Optional[Dict]:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow("SELECT * FROM watchlist WHERE dwelling_id = $1", dwelling_id)
        return dict(row) if row else None

    async def due_listings(self, now: datetime) -> List[Dict]:
        """The listings due a light check at `now` (DUE_LISTINGS_SQL)."""
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                DUE_LISTINGS_SQL, now, HOT_CHECK_EVERY, OFF_MARKET_CHECK_EVERY,
            )
        return [dict(r) for r in rows]

    async def new_snapshot_events(self, within_days: int) -> List[Dict]:
        """Snapshots of watched houses still to be pushed (FR-5.7)."""
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(NEW_SNAPSHOT_EVENTS_SQL, within_days)
        return [_event(row) for row in rows]

    async def snapshot_events(self, snapshot_ids: List[str]) -> List[Dict]:
        """The push data for these snapshots, if their house is still
        watched."""
        if not snapshot_ids:
            return []
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(SNAPSHOT_EVENTS_BY_ID_SQL, list(snapshot_ids))
        return [_event(row) for row in rows]

    async def new_match_events(self, within_days: int) -> List[Dict]:
        """Matches involving a watched house still to be pushed (FR-5.8),
        once per event key even when both houses are watched. Each event
        carries the watched house's neighbours (FR-4.13)."""
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(NEW_MATCH_EVENTS_SQL, within_days)
            return await _with_neighbours(conn, _match_events(rows))

    async def match_events(self, event_keys: List[str]) -> List[Dict]:
        if not event_keys:
            return []
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(MATCH_EVENTS_BY_KEY_SQL, list(event_keys))
            return await _with_neighbours(conn, _match_events(rows))

    async def full_scrape_due(self, now: datetime, every: timedelta = FULL_SCRAPE_EVERY) -> List[str]:
        """FR-2.14: live listings of watched houses not fully scraped
        within `every` before `now` (FULL_SCRAPE_DUE_SQL)."""
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(FULL_SCRAPE_DUE_SQL, now, every)
        return [r["listing_id"] for r in rows]

    async def record_check_error(self, listing_id: str) -> int:
        """FR-2.13: count one more light-check error in a row. Returns the
        count, or 0 for a listing with no listings row."""
        async with self.pool.acquire() as conn:
            return await conn.fetchval(RECORD_CHECK_ERROR_SQL, listing_id) or 0

    async def clear_check_errors(self, listing_id: str) -> bool:
        """FR-2.13: a check that worked ends the run of errors. Returns
        True when there was one."""
        async with self.pool.acquire() as conn:
            return (await conn.execute(CLEAR_CHECK_ERRORS_SQL, listing_id)).endswith(" 1")

    async def failing_checks(self, at_least: int = CHECK_FAILING_AFTER) -> List[Dict]:
        """FR-6.2: listings of watched houses whose last `at_least` or more
        checks failed in a row."""
        async with self.pool.acquire() as conn:
            return [dict(r) for r in await conn.fetch(FAILING_CHECKS_SQL, at_least)]

    async def failing_check_events(self, listing_ids: List[str]) -> List[Dict]:
        """The data of a "check failing" push for these listings, while
        their checks still fail and their house is watched."""
        if not listing_ids:
            return []
        async with self.pool.acquire() as conn:
            return [dict(r) for r in await conn.fetch(FAILING_CHECKS_BY_LISTING_SQL, list(listing_ids))]

    async def waiting_listings(self) -> List[str]:
        """Listings of watched houses that are idle: marked for a scrape
        that has not run yet, by an earlier check that could not start
        its targeted scrape, by the freshness audit, or by manage_watchlist
        for a listing never scraped. The watchlist check adds them to its
        targeted scrape."""
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """SELECT l.listing_id
                   FROM watchlist w
                   JOIN listings l       ON l.dwelling_id = w.dwelling_id
                   JOIN listing_state ls ON ls.listing_id = l.listing_id
                   WHERE w.active AND ls.scrape_status = 'idle'
                   ORDER BY l.listing_id"""
            )
        return [r["listing_id"] for r in rows]

    async def list(self, include_inactive: bool = False) -> List[Dict]:
        """Watched houses with their listings, agents, prices and statuses
        (FR-1.8), active ones first, oldest watch first."""
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT w.dwelling_id, w.added_via_listing_id, w.reason, w.check_every,
                       w.hot_until, w.active, w.added_at, w.deactivated_at,
                       d.paon, d.saon, d.street, d.postcode,
                       v.live_listings, v.listings
                FROM watchlist w
                JOIN dwellings d             ON d.id = w.dwelling_id
                LEFT JOIN v_dwelling_latest v ON v.dwelling_id = w.dwelling_id
                WHERE w.active OR $1
                ORDER BY w.active DESC, w.added_at
                """,
                include_inactive,
            )
        watches = []
        for row in rows:
            watch = dict(row)
            watch["listings"] = _jsonb(watch.pop("listings")) or []
            watches.append(watch)
        return watches


def _jsonb(value):
    """A jsonb value as Python: asyncpg returns jsonb as text."""
    return json.loads(value) if isinstance(value, str) else value


def _event(row) -> Dict:
    event = dict(row)
    event["house_listings"] = _jsonb(event.get("house_listings")) or []
    return event


async def _with_neighbours(conn, events: List[Dict]) -> List[Dict]:
    """FR-4.13: give each match event its watched house's neighbours."""
    if events:
        found = await neighbours_of_dwellings(conn, sorted({e["dwelling_id"] for e in events}))
        for event in events:
            event["neighbours"] = found.get(event["dwelling_id"], [])
    return events


def _match_events(rows) -> List[Dict]:
    events, seen = [], set()
    for row in rows:
        event = dict(row)
        if event["event_key"] in seen:
            continue
        seen.add(event["event_key"])
        event["house_listings"] = _jsonb(event.get("house_listings")) or []
        event["listing_a"] = _jsonb(event["listing_a"])
        event["listing_b"] = _jsonb(event["listing_b"])
        events.append(event)
    return events
