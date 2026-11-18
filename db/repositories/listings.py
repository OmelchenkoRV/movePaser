"""
Listings and their dwellings: FR-4.1, FR-8.2, FR-9.4 and FR-9.6.

A listing is one agent's advert and a dwelling is the house. A listing
gets its listings row and its own new dwelling at its first live scrape,
and from then on each full scrape keeps its agent up to date. Rows that
revision 021 created for older listings carry pre_agent_capture and get
their agent from the first full scrape or light check that reads one.
"""
import logging
from typing import Optional

import asyncpg

from db.repositories.agents import AgentRepository
from utils.address_parts import split_house_number

logger = logging.getLogger(__name__)


# The street text and postcode of a listing's latest address ($1). The
# postcode is known only when the address points at a postcode place.
LATEST_ADDRESS_SQL = """
    SELECT a.building,
           CASE WHEN pl.place_type = 'postcode' THEN pl.name END AS postcode
    FROM listing_snapshots s
    JOIN addresses a    ON a.id = s.address_id
    LEFT JOIN places pl ON pl.id = a.place_id
    WHERE s.listing_id = $1
    ORDER BY s.created_at DESC
    LIMIT 1
"""

# Outcomes of record_live_scrape().
CREATED = "created"            # new listings row and dwelling
AGENT_SET = "agent_set"        # existing row, agent filled or changed
UNCHANGED = "unchanged"        # existing row, agent already right
NO_AGENT = "no_agent"          # new listing but no agent on the page: nothing written
NO_ROW = "no_row"              # record_checked_agent(): listing has no listings row


class ListingRepository:
    """Access to the listings and dwellings tables."""

    def __init__(self, pool: asyncpg.Pool):
        self.pool = pool

    async def ensure_listing_state(self, listing_id: str, url: str) -> bool:
        """Queue a never-scraped listing for its first full scrape (FR-1.5):
        insert it into listing_state as idle with its URL. Returns False if
        it was already there."""
        async with self.pool.acquire() as conn:
            result = await conn.execute(
                """INSERT INTO listing_state (listing_id, url, scrape_status)
                   VALUES ($1, $2, 'idle')
                   ON CONFLICT (listing_id) DO NOTHING""",
                listing_id,
                url,
            )
        return result.endswith(" 1")

    async def record_live_scrape(self, listing_id: str, agent_id: Optional[int]) -> str:
        """Make sure a live-scraped listing has its row and dwelling, and
        points to its agent.

        A new listing needs an agent: the database refuses a listings row
        without one (agent_required, FR-9.5), so without an agent nothing is
        written and the next scrape tries again. The new dwelling takes the
        street and postcode of the listing's latest address, as the
        revision 021 backfill does; a house number at the start of the
        street text becomes its PAON, with source LISTING (FR-8.6).
        """
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                # One writer per listing at a time, so two workers cannot
                # each create a dwelling for the same new listing.
                await conn.execute(
                    "SELECT pg_advisory_xact_lock(hashtext('listings:' || $1))",
                    listing_id,
                )
                row = await conn.fetchrow(
                    "SELECT dwelling_id, agent_id FROM listings WHERE listing_id = $1",
                    listing_id,
                )

                if row is not None:
                    if agent_id is None or row["agent_id"] == agent_id:
                        return UNCHANGED
                    await conn.execute(
                        "UPDATE listings SET agent_id = $2 WHERE listing_id = $1",
                        listing_id,
                        agent_id,
                    )
                    logger.info(
                        "Listing agent recorded",
                        extra={
                            "listing_id": listing_id,
                            "agent_id": agent_id,
                            "previous_agent_id": row["agent_id"],
                        },
                    )
                    return AGENT_SET

                if agent_id is None:
                    logger.warning(
                        "No agent on the page; listing row not created yet",
                        extra={"listing_id": listing_id},
                    )
                    return NO_AGENT

                address = await conn.fetchrow(LATEST_ADDRESS_SQL, listing_id)
                paon, street = split_house_number(address["building"] if address else None)
                dwelling_id = await conn.fetchval(
                    """INSERT INTO dwellings (paon, street, postcode, address_source)
                       VALUES ($1, $2, $3, CASE WHEN $1::text IS NOT NULL THEN 'LISTING' END)
                       RETURNING id""",
                    paon,
                    street,
                    address["postcode"] if address else None,
                )
                await conn.execute(
                    """INSERT INTO listings (listing_id, dwelling_id, agent_id)
                       VALUES ($1, $2, $3)""",
                    listing_id,
                    dwelling_id,
                    agent_id,
                )
        logger.info(
            "Created listing row and dwelling",
            extra={"listing_id": listing_id, "dwelling_id": dwelling_id, "agent_id": agent_id},
        )
        return CREATED

    async def record_checked_agent(
        self, listing_id: str, branch_id: str, branch_name: Optional[str],
    ) -> str:
        """FR-9.6: give an existing listing the agent that a light check
        read from the page it already fetched (the freshness audit and the
        watchlist check), so live listings get their agent without a
        re-scrape.

        Only existing listings rows are touched: a listing without one gets
        its row and dwelling at its next full scrape (FR-9.4). Returns
        AGENT_SET, UNCHANGED (the row already points to this branch) or
        NO_ROW. The common case is one read and no write.
        """
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """SELECT l.agent_id, a.rightmove_branch_id
                   FROM listings l
                   LEFT JOIN agents a ON a.id = l.agent_id
                   WHERE l.listing_id = $1""",
                listing_id,
            )
        if row is None:
            return NO_ROW
        if row["rightmove_branch_id"] == branch_id:
            return UNCHANGED

        agent_id = await AgentRepository(self.pool).get_or_create(branch_id, branch_name)
        async with self.pool.acquire() as conn:
            await conn.execute(
                "UPDATE listings SET agent_id = $2 WHERE listing_id = $1",
                listing_id,
                agent_id,
            )
        logger.info(
            "Listing agent recorded",
            extra={
                "listing_id": listing_id,
                "agent_id": agent_id,
                "previous_agent_id": row["agent_id"],
                "source": "light_check",
            },
        )
        return AGENT_SET
