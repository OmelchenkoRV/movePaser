"""
PropertyStateManager.get_properties_by_ids() against the test database:
the rows a targeted scrape works on (FR-2.9).
"""
import asyncpg
import pytest

from db.config import DB_CONFIG
from db.property_state_v2 import PropertyStateManager

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.asyncio]

IDS = {"completed": "99100001", "failed": "99100002", "pending": "99100003", "idle": "99100004"}
UNKNOWN = "99100009"


@pytest.fixture
async def pool():
    pool = await asyncpg.create_pool(**DB_CONFIG, min_size=1, max_size=2)
    async with pool.acquire() as conn:
        for status, listing_id in IDS.items():
            await conn.execute(
                """INSERT INTO listing_state (listing_id, url, scrape_status, retry_count, last_error)
                   VALUES ($1, $2, $3, $4, $5)""",
                listing_id, f"https://www.rightmove.co.uk/properties/{listing_id}", status,
                5 if status == "failed" else 0, "boom" if status == "failed" else None)
    try:
        yield pool
    finally:
        async with pool.acquire() as conn:
            await conn.execute("DELETE FROM listing_state WHERE listing_id = ANY($1::text[])", list(IDS.values()))
        await pool.close()


async def test_targeted_rows_in_order_made_claimable(pool):
    manager = PropertyStateManager(pool)
    wanted = [IDS["pending"], IDS["failed"], UNKNOWN, IDS["completed"], IDS["idle"], IDS["failed"]]

    rows = await manager.get_properties_by_ids(wanted)

    assert [r["listing_id"] for r in rows] == [IDS["pending"], IDS["failed"], IDS["completed"], IDS["idle"]]
    status = {r["listing_id"]: (r["scrape_status"], r["retry_count"], r["last_error"]) for r in rows}
    assert status[IDS["completed"]] == ("idle", 0, None)
    assert status[IDS["failed"]] == ("idle", 0, None)     # retry limit cleared: the request is explicit
    assert status[IDS["pending"]][0] == "pending"         # being scraped now; the claim will skip it
    assert status[IDS["idle"]][0] == "idle"

    # Each claimable row can now be claimed by the scraper.
    for listing_id in (IDS["completed"], IDS["failed"], IDS["idle"]):
        assert await manager.claim_property(listing_id) is not None
    assert await manager.claim_property(IDS["pending"]) is None
