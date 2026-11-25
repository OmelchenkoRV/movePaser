"""
Sizes against the test database (FR-4.14, AC-46): the freshness audit
writes the size it read into the latest snapshot only, and revision 032
repairs the stored sizes by the same bounds as utils/sizes.py.

The rows use test-only listing IDs and the fixture deletes them. The
repair runs inside a transaction that is rolled back, so the other rows
of the test database keep their sizes.
"""
import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path

import asyncpg
import pytest

from db.config import DB_CONFIG
from db.repositories.snapshots import SnapshotRepository
from utils.sizes import trusted_size

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.asyncio]

PREFIX = "99032"
REVISION = Path(__file__).resolve().parents[2] / "alembic" / "versions" / "032_repair_implausible_sizes.py"


def _revision():
    spec = importlib.util.spec_from_file_location("revision_032", REVISION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
async def pool():
    pool = await asyncpg.create_pool(**DB_CONFIG, min_size=1, max_size=2)
    try:
        yield pool
    finally:
        await pool.execute("DELETE FROM listing_snapshots WHERE listing_id LIKE $1", PREFIX + "%")
        await pool.close()


async def _add(executor, listing_id, size, bedrooms="3", days_ago=0):
    created = datetime.now(timezone.utc) - timedelta(days=days_ago)
    return await executor.fetchval(
        """INSERT INTO listing_snapshots (listing_id, size, bedrooms, created_at)
           VALUES ($1, $2, $3, $4) RETURNING id""",
        listing_id, size, bedrooms, created.replace(tzinfo=None),
    )


async def _sizes(executor, listing_id):
    rows = await executor.fetch(
        "SELECT size FROM listing_snapshots WHERE listing_id = $1 ORDER BY created_at", listing_id)
    return [r["size"] for r in rows]


class TestCorrectSize:
    async def test_only_the_latest_snapshot_takes_the_size(self, pool):
        listing = PREFIX + "001"
        await _add(pool, listing, 81, days_ago=2)
        await _add(pool, listing, 81)
        snapshots = SnapshotRepository(pool)

        assert await snapshots.correct_size(listing, 872) is True
        assert await _sizes(pool, listing) == [81, 872]

        assert await snapshots.correct_size(listing, 872) is False
        assert await snapshots.correct_size(listing, None) is True
        assert await _sizes(pool, listing) == [81, None]
        assert await snapshots.correct_size(listing, None) is False

    async def test_a_listing_without_snapshots_changes_nothing(self, pool):
        assert await SnapshotRepository(pool).correct_size(PREFIX + "404", 928) is False


class TestRevision032:
    ROWS = [
        # (size, bedrooms): AC-46 first, then the edges of the bounds.
        (81, "3"), (915, "3"), (400, "3"), (399, "3"), (6000, "3"), (6001, "3"),
        (9280, "3"), (10890, "4"), (150, "Studio"), (1501, "Studio"), (99, None),
        (100, None), (50000, None), (99, "Ask agent"), (250, "1"), (199, "1"),
        (None, "3"),
    ]

    async def test_repair_agrees_with_the_scraper_rule(self, pool):
        async with pool.acquire() as conn:
            tr = conn.transaction()
            await tr.start()
            try:
                ids = {}
                for n, (size, bedrooms) in enumerate(self.ROWS):
                    ids[await _add(conn, f"{PREFIX}{n:03d}", size, bedrooms)] = (size, bedrooms)

                await conn.execute(_revision().REPAIR_SQL)

                rows = await conn.fetch("SELECT id, size FROM listing_snapshots WHERE id = ANY($1::uuid[])",
                                        list(ids))
                repaired = {(ids[r["id"]]): r["size"] for r in rows}
            finally:
                await tr.rollback()

        assert repaired == {(size, beds): trusted_size(size, beds) for size, beds in self.ROWS}
        assert repaired[(81, "3")] is None and repaired[(915, "3")] == 915
