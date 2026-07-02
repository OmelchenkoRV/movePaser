"""
Unit tests for db.places.PlaceRepository - the single places writer.

SQL-shape tests pin the conflict targets to the schema contract from
Alembic 016/017 (see db/places.py module docstring): non-postcode rows
arbitrate on the plain UNIQUE NULLS NOT DISTINCT constraint, postcodes
on the partial (name, place_type) index.
"""
import pytest
from unittest.mock import AsyncMock

from db.places import PlaceType, PlaceHierarchy, PlaceRepository

pytestmark = pytest.mark.unit


def _mock_conn(place_id=1, inserted=True):
    conn = AsyncMock()
    conn.fetchrow = AsyncMock(return_value=(place_id, inserted))
    return conn


class TestGetOrCreatePlaceSQLShape:
    """Pin the SQL to the post-016/017 schema contract"""

    @pytest.mark.asyncio
    async def test_non_postcode_uses_plain_conflict_target(self):
        """Non-postcode rows arbitrate on (name, place_type, parent_id)
        via the NULLS NOT DISTINCT constraint - no COALESCE expression"""
        conn = _mock_conn()
        repo = PlaceRepository(conn)

        await repo.get_or_create_place('Surrey', PlaceType.COUNTY, None)

        sql = conn.fetchrow.await_args.args[0]
        assert "ON CONFLICT (name, place_type, parent_id)" in sql
        assert "COALESCE" not in sql
        assert "RETURNING id, (xmax = 0) AS inserted" in sql

    @pytest.mark.asyncio
    async def test_postcode_uses_partial_index_conflict_target(self):
        """Postcodes arbitrate on the partial (name, place_type) index"""
        conn = _mock_conn()
        repo = PlaceRepository(conn)

        await repo.get_or_create_place(
            'KT19 9PR', PlaceType.POSTCODE, parent_id=5
        )

        sql = conn.fetchrow.await_args.args[0]
        assert (
            "ON CONFLICT (name, place_type) WHERE place_type = 'postcode'"
            in sql
        )

    @pytest.mark.asyncio
    async def test_postcode_keeps_parent_by_default(self):
        """Default (scraper path): existing postcode keeps its parent -
        the DO UPDATE is a no-op just to make RETURNING fire"""
        conn = _mock_conn()
        repo = PlaceRepository(conn)

        await repo.get_or_create_place(
            'KT19 9PR', PlaceType.POSTCODE, parent_id=5
        )

        sql = conn.fetchrow.await_args.args[0]
        assert "DO UPDATE SET name = EXCLUDED.name" in sql
        assert "parent_id = EXCLUDED.parent_id" not in sql

    @pytest.mark.asyncio
    async def test_postcode_reparents_when_flag_set(self):
        """Geocoding path: reparent_postcode=True re-parents an existing
        postcode to the newest most-specific parent"""
        conn = _mock_conn()
        repo = PlaceRepository(conn)

        await repo.get_or_create_place(
            'KT19 9PR', PlaceType.POSTCODE, parent_id=5,
            reparent_postcode=True
        )

        sql = conn.fetchrow.await_args.args[0]
        assert "DO UPDATE SET parent_id = EXCLUDED.parent_id" in sql

    @pytest.mark.asyncio
    async def test_accepts_string_place_type(self):
        """Callers may pass the raw string value instead of the enum"""
        conn = _mock_conn(place_id=42)
        repo = PlaceRepository(conn)

        place_id = await repo.get_or_create_place('Surrey', 'county', None)

        assert place_id == 42
        args = conn.fetchrow.await_args.args
        assert args[1:] == ('Surrey', 'county', None)


class TestGetOrCreatePlaceGuards:
    """Input validation and hierarchy rules"""

    @pytest.mark.asyncio
    async def test_empty_name_returns_none_without_query(self):
        conn = _mock_conn()
        repo = PlaceRepository(conn)

        assert await repo.get_or_create_place(None, PlaceType.COUNTY) is None
        assert await repo.get_or_create_place('', PlaceType.COUNTY) is None
        conn.fetchrow.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_county_with_parent_rejected(self):
        repo = PlaceRepository(_mock_conn())

        with pytest.raises(ValueError, match="County cannot have parent_id"):
            await repo.get_or_create_place('Surrey', PlaceType.COUNTY, 100)

    @pytest.mark.asyncio
    async def test_non_county_without_parent_rejected(self):
        repo = PlaceRepository(_mock_conn())

        with pytest.raises(ValueError, match="town requires parent_id"):
            await repo.get_or_create_place('Epsom', PlaceType.TOWN, None)

    @pytest.mark.asyncio
    async def test_invalid_place_type_rejected(self):
        repo = PlaceRepository(_mock_conn())

        with pytest.raises(ValueError):
            await repo.get_or_create_place('Surrey', 'region', None)


class TestBuildHierarchy:
    """Chain building: county -> town -> locality -> postcode"""

    @pytest.mark.asyncio
    async def test_full_chain_links_parents(self):
        repo = PlaceRepository(AsyncMock())
        repo.get_or_create_place = AsyncMock(side_effect=[1, 2, 3, 4])

        hierarchy = await repo.build_hierarchy(
            county='Surrey',
            town='Epsom and Ewell',
            locality='West Ewell',
            postcode='kt19 9pr',
            reparent_postcode=True,
        )

        assert hierarchy == PlaceHierarchy(1, 2, 3, 4)
        calls = repo.get_or_create_place.await_args_list
        assert calls[0].args == ('Surrey', PlaceType.COUNTY)
        assert calls[0].kwargs == {'parent_id': None}
        assert calls[1].args == ('Epsom and Ewell', PlaceType.TOWN)
        assert calls[1].kwargs == {'parent_id': 1}
        assert calls[2].args == ('West Ewell', PlaceType.LOCALITY)
        assert calls[2].kwargs == {'parent_id': 2}
        # Postcode normalized to stripped uppercase, parent = locality
        assert calls[3].args == ('KT19 9PR', PlaceType.POSTCODE)
        assert calls[3].kwargs == {
            'parent_id': 3, 'reparent_postcode': True
        }

    @pytest.mark.asyncio
    async def test_missing_town_skips_level_and_reparents_down(self):
        """No town: locality parents to county, postcode to locality"""
        repo = PlaceRepository(AsyncMock())
        repo.get_or_create_place = AsyncMock(side_effect=[1, 3, 4])

        hierarchy = await repo.build_hierarchy(
            county='Surrey',
            locality='West Ewell',
            postcode='KT19 9PR',
        )

        assert hierarchy == PlaceHierarchy(
            county_id=1, town_id=None, locality_id=3, postcode_id=4
        )
        calls = repo.get_or_create_place.await_args_list
        assert calls[1].kwargs == {'parent_id': 1}   # locality -> county
        assert calls[2].kwargs == {
            'parent_id': 3, 'reparent_postcode': False
        }

    @pytest.mark.asyncio
    async def test_no_county_yields_empty_hierarchy(self):
        """Without a county nothing can anchor - lenient scraper path"""
        repo = PlaceRepository(AsyncMock())
        repo.get_or_create_place = AsyncMock()

        hierarchy = await repo.build_hierarchy(
            town='Epsom', locality='West Ewell', postcode='KT19 9PR'
        )

        assert hierarchy == PlaceHierarchy()
        assert hierarchy.most_specific_id is None
        repo.get_or_create_place.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_county_only(self):
        repo = PlaceRepository(AsyncMock())
        repo.get_or_create_place = AsyncMock(return_value=1)

        hierarchy = await repo.build_hierarchy(county='Surrey')

        assert hierarchy == PlaceHierarchy(county_id=1)
        assert hierarchy.most_specific_id == 1
        assert hierarchy.depth == 1
