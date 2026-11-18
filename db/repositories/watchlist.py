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

logger = logging.getLogger(__name__)

DEFAULT_CHECK_EVERY = timedelta(hours=8)        # FR-1.3
HOT_CHECK_EVERY = timedelta(hours=1)            # FR-1.4
WATCH_INACTIVE_AFTER_DAYS = 90                  # FR-1.9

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
    ) -> str:
        """Watch a house, or update the watch it already has.

        A new watch takes the default interval unless one is given. An
        inactive watch is reactivated through the listing named now. An
        active watch keeps its listing and its start date; a reason or an
        interval given now replaces the stored one.
        """
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                existing = await conn.fetchrow(
                    "SELECT active FROM watchlist WHERE dwelling_id = $1 FOR UPDATE",
                    dwelling_id,
                )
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

    async def set_hot_until(self, dwelling_id: int, until: Optional[datetime]) -> bool:
        """Set or clear the hot window (FR-1.4). Returns False when the
        house has no active watch."""
        async with self.pool.acquire() as conn:
            result = await conn.execute(
                "UPDATE watchlist SET hot_until = $2 WHERE dwelling_id = $1 AND active",
                dwelling_id, until,
            )
        return result.endswith(" 1")

    async def get(self, dwelling_id: int) -> Optional[Dict]:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow("SELECT * FROM watchlist WHERE dwelling_id = $1", dwelling_id)
        return dict(row) if row else None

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
            listings = watch.pop("listings")
            watch["listings"] = json.loads(listings) if isinstance(listings, str) else (listings or [])
            watches.append(watch)
        return watches
