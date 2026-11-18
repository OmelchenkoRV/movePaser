"""
Integration tests for the listings and agents repositories against the
test database (FR-4.1, FR-8.2, FR-9.3, FR-9.4, AC-23).

The repositories commit their own transactions, so every row here uses a
test-only ID and the fixture deletes what it created.
"""
import asyncpg
import pytest

from db.config import DB_CONFIG
from db.repositories.agents import AgentRepository
from db.repositories.listings import (
    AGENT_SET, CREATED, NO_AGENT, UNCHANGED, ListingRepository,
)

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.asyncio]

PREFIX = "ITEST-LR-"


@pytest.fixture
async def pool():
    pool = await asyncpg.create_pool(**DB_CONFIG, min_size=1, max_size=2)
    try:
        yield pool
    finally:
        async with pool.acquire() as conn:
            dwelling_ids = [r["dwelling_id"] for r in await conn.fetch(
                "SELECT dwelling_id FROM listings WHERE listing_id LIKE $1", PREFIX + "%")]
            await conn.execute("DELETE FROM listings WHERE listing_id LIKE $1", PREFIX + "%")
            await conn.execute("DELETE FROM dwellings WHERE id = ANY($1::bigint[])", dwelling_ids)
            await conn.execute("DELETE FROM listing_snapshots WHERE listing_id LIKE $1", PREFIX + "%")
            await conn.execute("DELETE FROM addresses WHERE display_address LIKE $1", PREFIX + "%")
            await conn.execute("DELETE FROM places WHERE name LIKE $1", PREFIX + "%")
            await conn.execute("DELETE FROM agents WHERE rightmove_branch_id LIKE $1", PREFIX + "%")
        await pool.close()


async def _listing_with_address(pool, listing_id, building, postcode=None):
    async with pool.acquire() as conn:
        place_id = None
        if postcode:
            county = await conn.fetchval(
                """INSERT INTO places (name, place_type, parent_id) VALUES ($1, 'county', NULL)
                   ON CONFLICT (name, place_type, parent_id) DO UPDATE SET name = EXCLUDED.name
                   RETURNING id""", PREFIX + "County")
            place_id = await conn.fetchval(
                "INSERT INTO places (name, place_type, parent_id) VALUES ($1, 'postcode', $2) RETURNING id",
                PREFIX + postcode, county)
        address_id = await conn.fetchval(
            "INSERT INTO addresses (building, place_id, display_address) VALUES ($1, $2, $3) RETURNING id",
            building, place_id, PREFIX + listing_id)
        await conn.execute(
            """INSERT INTO listing_snapshots (id, listing_id, address_id, price)
               VALUES (gen_random_uuid(), $1, $2, 300000)""",
            listing_id, address_id)


async def test_ac23_first_live_scrape_creates_listing_dwelling_and_agent(pool):
    agents, listings = AgentRepository(pool), ListingRepository(pool)
    first, second = PREFIX + "1", PREFIX + "2"
    await _listing_with_address(pool, first, "Pitford Road", postcode="RG5 9ZZ")
    await _listing_with_address(pool, second, "Other Road")

    agent_id = await agents.get_or_create(PREFIX + "6443", "Parkers, Woodley")
    assert await listings.record_live_scrape(first, agent_id) == CREATED

    # A second listing from the same branch reuses the agents row.
    assert await agents.get_or_create(PREFIX + "6443", "Parkers, Woodley") == agent_id
    assert await listings.record_live_scrape(second, agent_id) == CREATED

    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT l.listing_id, l.agent_id, l.pre_agent_capture, d.street, d.postcode,
                      a.name, a.rightmove_branch_id
               FROM listings l JOIN dwellings d ON d.id = l.dwelling_id JOIN agents a ON a.id = l.agent_id
               WHERE l.listing_id LIKE $1 ORDER BY l.listing_id""", PREFIX + "%")
    assert [(r["listing_id"], r["street"], r["postcode"]) for r in rows] == [
        (first, "Pitford Road", PREFIX + "RG5 9ZZ"),
        (second, "Other Road", None),
    ]
    assert {r["agent_id"] for r in rows} == {agent_id}
    assert all(r["name"] == "Parkers, Woodley" and not r["pre_agent_capture"] for r in rows)
    # Each listing has its own dwelling.
    async with pool.acquire() as conn:
        assert await conn.fetchval(
            "SELECT count(DISTINCT dwelling_id) FROM listings WHERE listing_id LIKE $1", PREFIX + "%") == 2


async def test_second_scrape_with_the_same_agent_changes_nothing(pool):
    agents, listings = AgentRepository(pool), ListingRepository(pool)
    listing_id = PREFIX + "3"
    await _listing_with_address(pool, listing_id, "Same Road")
    agent_id = await agents.get_or_create(PREFIX + "100", "Agent")

    assert await listings.record_live_scrape(listing_id, agent_id) == CREATED
    assert await listings.record_live_scrape(listing_id, agent_id) == UNCHANGED
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM listings WHERE listing_id = $1", listing_id) == 1


async def test_ac23_pre_capture_listing_gets_its_agent(pool):
    agents, listings = AgentRepository(pool), ListingRepository(pool)
    listing_id = PREFIX + "4"
    async with pool.acquire() as conn:
        dwelling_id = await conn.fetchval("INSERT INTO dwellings (street) VALUES ('Old Road') RETURNING id")
        await conn.execute(
            "INSERT INTO listings (listing_id, dwelling_id, pre_agent_capture) VALUES ($1, $2, true)",
            listing_id, dwelling_id)
    agent_id = await agents.get_or_create(PREFIX + "200", "Romans, Reading")

    assert await listings.record_live_scrape(listing_id, agent_id) == AGENT_SET
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT agent_id, dwelling_id FROM listings WHERE listing_id = $1", listing_id)
    assert (row["agent_id"], row["dwelling_id"]) == (agent_id, dwelling_id)


async def test_new_listing_without_agent_writes_nothing(pool):
    listings = ListingRepository(pool)
    listing_id = PREFIX + "5"
    await _listing_with_address(pool, listing_id, "No Agent Road")
    async with pool.acquire() as conn:
        dwellings_before = await conn.fetchval("SELECT count(*) FROM dwellings")

    assert await listings.record_live_scrape(listing_id, None) == NO_AGENT

    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM listings WHERE listing_id = $1", listing_id) == 0
        assert await conn.fetchval("SELECT count(*) FROM dwellings") == dwellings_before


async def test_agent_name_is_kept_once_known(pool):
    agents = AgentRepository(pool)
    agent_id = await agents.get_or_create(PREFIX + "300", None)
    assert await agents.get_or_create(PREFIX + "300", "Filled Later") == agent_id
    assert await agents.get_or_create(PREFIX + "300", None) == agent_id
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT name FROM agents WHERE id = $1", agent_id) == "Filled Later"
