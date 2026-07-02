"""
Schema-contract test for db/database.py get_or_create_place()

Regression guard for Alembic 016/017: the two ON CONFLICT clauses in
get_or_create_place require schema objects the pre-016 migrations never
created - the partial postcode index (016) and the UNIQUE NULLS NOT
DISTINCT constraint (017, replacing 016's COALESCE expression index).
On a database missing them, every call below fails with 42P10 ("no
unique or exclusion constraint matching the ON CONFLICT specification")
- this test is what makes that drift visible in CI instead of in
production.

Run with pytest:
    pytest tests/integration/test_places_schema_contract.py -v
"""
import uuid

import asyncpg
import pytest

from db.database import DatabaseConnector

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_db,
    pytest.mark.asyncio,
]


@pytest.fixture
async def db():
    connector = DatabaseConnector()
    await connector.connect()
    try:
        yield connector
    finally:
        await connector.disconnect()


async def _cleanup_places(db, place_ids):
    """Delete test places children-first (parent_id FK is CASCADE, but
    explicit ordering keeps the intent obvious)."""
    async with db.pool.acquire() as conn:
        for place_id in place_ids:
            if place_id is not None:
                await conn.execute(
                    "DELETE FROM places WHERE id = $1", place_id
                )


async def test_get_or_create_place_null_parent_is_idempotent(db):
    """County rows (parent_id IS NULL) conflict like any other row under
    the 017 UNIQUE NULLS NOT DISTINCT constraint - the historical
    NULLs-are-distinct hole allowed duplicate counties."""
    county_name = f"TestCounty-{uuid.uuid4().hex[:8]}"
    first = None
    try:
        first = await db.get_or_create_place(county_name, 'county', parent_id=None)
        assert first is not None

        second = await db.get_or_create_place(county_name, 'county', parent_id=None)
        assert second == first, (
            "Repeated get_or_create_place for the same NULL-parent county "
            "must return the existing row, not create a duplicate"
        )
    finally:
        await _cleanup_places(db, [first])


async def test_get_or_create_place_child_is_idempotent(db):
    """Non-postcode child rows go through the plain
    (name, place_type, parent_id) ON CONFLICT target."""
    suffix = uuid.uuid4().hex[:8]
    county_id = town_id = None
    try:
        county_id = await db.get_or_create_place(
            f"TestCounty-{suffix}", 'county', parent_id=None
        )
        town_id = await db.get_or_create_place(
            f"TestTown-{suffix}", 'town', parent_id=county_id
        )
        assert town_id is not None

        again = await db.get_or_create_place(
            f"TestTown-{suffix}", 'town', parent_id=county_id
        )
        assert again == town_id
    finally:
        await _cleanup_places(db, [town_id, county_id])


async def test_null_parent_duplicate_insert_raises(db):
    """The A3 hole: under the old NULLS-DISTINCT constraint, two raw
    inserts of the same county both succeeded. With 017's UNIQUE NULLS
    NOT DISTINCT constraint the second insert must raise - this is what
    protects the geocoding path's find-then-insert race."""
    county_name = f"TestCounty-{uuid.uuid4().hex[:8]}"
    county_id = None
    try:
        async with db.pool.acquire() as conn:
            county_id = await conn.fetchval(
                "INSERT INTO places (name, place_type, parent_id) "
                "VALUES ($1, 'county', NULL) RETURNING id",
                county_name,
            )
            with pytest.raises(asyncpg.UniqueViolationError):
                await conn.execute(
                    "INSERT INTO places (name, place_type, parent_id) "
                    "VALUES ($1, 'county', NULL)",
                    county_name,
                )
    finally:
        await _cleanup_places(db, [county_id])


async def test_get_or_create_postcode_unique_across_parents(db):
    """Postcodes are unique on (name, place_type) regardless of parent -
    requires the 016 partial index. A second call with a different
    parent must return the existing row."""
    suffix = uuid.uuid4().hex[:6].upper()
    postcode_name = f"ZZ9 {suffix}"
    county_id = other_county_id = postcode_id = None
    try:
        county_id = await db.get_or_create_place(
            f"TestCountyA-{suffix}", 'county', parent_id=None
        )
        other_county_id = await db.get_or_create_place(
            f"TestCountyB-{suffix}", 'county', parent_id=None
        )

        postcode_id = await db.get_or_create_place(
            postcode_name, 'postcode', parent_id=county_id
        )
        assert postcode_id is not None

        same = await db.get_or_create_place(
            postcode_name, 'postcode', parent_id=other_county_id
        )
        assert same == postcode_id, (
            "Same postcode under a different parent must resolve to the "
            "existing row via the partial (name, place_type) index"
        )
    finally:
        await _cleanup_places(
            db, [postcode_id, county_id, other_county_id]
        )
