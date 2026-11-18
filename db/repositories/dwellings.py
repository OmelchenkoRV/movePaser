"""
Dwellings: one row per house (FR-8). A dwelling is reached through any
of its listings.
"""
import logging
from typing import Dict, Optional

import asyncpg

logger = logging.getLogger(__name__)


class DwellingRepository:
    """Read access to dwellings."""

    def __init__(self, pool: asyncpg.Pool):
        self.pool = pool

    async def for_listing(self, listing_id: str) -> Optional[Dict]:
        """The dwelling a listing belongs to, or None if the listing has no
        listings row yet."""
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """SELECT d.id, d.paon, d.saon, d.street, d.postcode, d.notes
                   FROM listings l
                   JOIN dwellings d ON d.id = l.dwelling_id
                   WHERE l.listing_id = $1""",
                listing_id,
            )
        return dict(row) if row else None
