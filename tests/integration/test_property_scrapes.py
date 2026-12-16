"""
The scrape audit feed (db/property_scrapes.py, listing_scrapes) against the
test database: each attempt is recorded with a hash of what it read, so
history, change detection, failures, duplicate content, frequency and
cleanup are all queries over it. The listings are SCRAPETEST-*, and
queries over the whole table are checked for those rows only.
"""
from datetime import datetime, timedelta, timezone

import asyncpg
import pytest

from db.config import DB_CONFIG
from db.property_scrapes import PropertyScrapesManager

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.asyncio]

A, B, C = "SCRAPETEST-A", "SCRAPETEST-B", "SCRAPETEST-C"
OLD = {"price": 350000, "status": None}
NEW = {"price": 340000, "status": None}


@pytest.fixture
async def scrapes():
    pool = await asyncpg.create_pool(**DB_CONFIG, min_size=1, max_size=2)
    await pool.execute("DELETE FROM listing_scrapes WHERE listing_id LIKE 'SCRAPETEST-%'")
    yield PropertyScrapesManager(pool), pool
    await pool.execute("DELETE FROM listing_scrapes WHERE listing_id LIKE 'SCRAPETEST-%'")
    await pool.close()


async def _aged(pool, scrape_id, days):
    await pool.execute("UPDATE listing_scrapes SET scraped_at = now() - make_interval(days => $2) WHERE id = $1",
                       scrape_id, days)


async def test_history_latest_and_whether_the_content_changed(scrapes):
    manager, pool = scrapes
    assert await manager.has_content_changed(A, OLD) is True              # never scraped
    first = await manager.record_scrape(A, OLD)
    await _aged(pool, first, 2)
    assert await manager.has_content_changed(A, OLD) is False
    assert await manager.has_content_changed(A, NEW) is True
    failed = await manager.record_scrape(A, None, "failed", "Target crashed")
    await _aged(pool, failed, 1)
    assert await manager.has_content_changed(A, OLD) is False            # a failure has no hash to compare
    latest = await manager.record_scrape(A, NEW)

    history = await manager.get_scrape_history(A)
    assert [h["id"] for h in history] == [latest, failed, first]
    assert history[0]["scrape_hash"] == PropertyScrapesManager.compute_hash(NEW)
    assert (await manager.get_latest_scrape(A))["id"] == latest
    assert await manager.get_latest_scrape("SCRAPETEST-NONE") is None

    timeline = await manager.get_scrape_timeline(A)
    assert [t["scrape_status"] for t in timeline] == ["success", "failed", "success"]


async def test_listings_whose_content_changed_and_failures(scrapes):
    manager, pool = scrapes
    for listing, contents in ((A, (OLD, NEW)), (B, (OLD, OLD)), (C, (OLD,))):
        for age, content in zip((2, 0), contents):
            await _aged(pool, await manager.record_scrape(listing, content), age) if age else \
                await manager.record_scrape(listing, content)
    await manager.record_scrape(B, None, "failed", "Timeout 120s")

    since = datetime.now(timezone.utc) - timedelta(days=3)
    changed = {r["listing_id"]: r["hash_changed"] for r in await manager.get_properties_with_changes(limit=100000)}
    assert changed.get(A) is True and B not in changed           # B read the same twice
    assert changed.get(C) is True                                # a first read counts as a change
    assert A in {r["listing_id"] for r in await manager.get_properties_with_changes(since=since, limit=100000)}

    failed = [r for r in await manager.get_failed_scrapes(since=since, limit=100000) if r["listing_id"] == B]
    assert [r["error_message"] for r in failed] == ["Timeout 120s"]
    assert B in {r["listing_id"] for r in await manager.get_failed_scrapes(limit=100000)}

    stats = await manager.get_scrape_stats(since=since)
    assert stats["failed_scrapes"] >= 1 and stats["successful_scrapes"] >= 5
    assert (await manager.get_scrape_stats())["total_scrapes"] >= 6

    groups = [g for g in await manager.find_duplicate_content(limit=100000)
              if set(g["listing_ids"]) >= {A, B, C}]
    assert groups and groups[0]["scrape_hash"] == PropertyScrapesManager.compute_hash(OLD)


async def test_how_often_a_listing_is_scraped_and_old_scrapes_cleared(scrapes):
    manager, pool = scrapes
    for days in (200, 150, 100, 2, 1, 0):
        await _aged(pool, await manager.record_scrape(A, {"day": days}), days)
    frequency = await manager.get_scrape_frequency(A)
    assert frequency["scrape_count"] == 6 and frequency["avg_interval_hours"] == pytest.approx(40 * 24, rel=0.01)

    # Older than 90 days and beyond the latest 3: the three oldest go, the newest are kept however old.
    deleted = await manager.cleanup_old_scrapes(older_than_days=90, keep_latest_per_property=3)
    assert deleted >= 3
    assert await pool.fetchval("SELECT count(*) FROM listing_scrapes WHERE listing_id = $1", A) == 3
