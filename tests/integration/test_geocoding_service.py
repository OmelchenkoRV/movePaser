"""
Reverse geocoding end to end against the test database and a stand-in for
postcodes.io served on localhost: an address with coordinates gets its
place chain (county, town, locality, postcode) and an enriched display
address; a failed or empty lookup leaves it for the next batch; and an
address that turns out to be another one already geocoded, at the same
coordinates or with the same building and place, is merged into it.

Everything is named Geotest and sits at latitudes no other test uses, so
the stand-in answers only these addresses (any other gets a 404 and is
left alone), and the cleanup removes exactly what the tests made.
"""
import aiohttp
import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from db.config import DB_CONFIG
from db.places import PlaceRepository
from workers.geocoding import geocoding
from workers.geocoding.api_client import PostcodesIOClient
from workers.geocoding.models import AddressToGeocode
from workers.geocoding.repositories import AddressRepository
from workers.geocoding.services import GeocodingService

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.asyncio]

FOUND, EMPTY, FAILING, NO_POSTCODE, REFUSED, GARBLED = 51.111, 51.222, 51.333, 51.444, 51.555, 51.666
LON = -1.111
PLACE = {"postcode": "ZZ9 9GA", "admin_county": "Geotestshire", "admin_district": "Geotest District",
         "admin_ward": "Geotest Ward"}


async def _postcodes(request):
    """GET /postcodes?lat=&lon=: postcodes.io's reverse lookup, by latitude."""
    lat = round(float(request.query["lat"]), 3)
    if lat == FOUND:
        return web.json_response({"status": 200, "result": [PLACE]})
    if lat == EMPTY:
        return web.json_response({"status": 200, "result": None})
    if lat == FAILING:
        return web.json_response({"status": 500, "error": "Internal"}, status=500)
    if lat == NO_POSTCODE:
        return web.json_response({"status": 200, "result": [{**PLACE, "postcode": None}]})
    if lat == REFUSED:
        return web.json_response({"status": 400, "error": "Invalid longitude/latitude submitted"})
    if lat == GARBLED:
        return web.json_response({"status": 200, "result": ["not a postcode"]})
    return web.json_response({"status": 404, "error": "Not found"}, status=404)


@pytest.fixture
async def postcodes_io(monkeypatch):
    app = web.Application()
    app.router.add_get("/postcodes", _postcodes)
    server = TestServer(app, host="127.0.0.1")
    await server.start_server()
    url = str(server.make_url("")).rstrip("/")
    monkeypatch.setattr(PostcodesIOClient, "BASE_URL", url)   # also for clients the code makes itself
    yield url
    await server.close()


@pytest.fixture
async def conn():
    c = await asyncpg.connect(**DB_CONFIG)
    await _clean(c)
    yield c
    await _clean(c)
    await c.close()


async def _clean(c):
    await c.execute("DELETE FROM listing_snapshots WHERE listing_id LIKE 'GEOTEST%'")
    await c.execute("DELETE FROM addresses WHERE building LIKE '%Geotest%'")
    for kind in ("postcode", "locality", "town", "county"):
        await c.execute("DELETE FROM places WHERE place_type = $1 AND (name LIKE 'Geotest%' OR name = 'ZZ9 9GA')",
                        kind)


async def _address(c, building, lat, *, place_id=None, listing="GEOTEST1", display=None):
    """An address with one snapshot at (lat, LON)."""
    address_id = await c.fetchval(
        "INSERT INTO addresses (building, display_address, place_id) VALUES ($1, $2, $3) RETURNING id",
        building, display or f"{building}, {lat}", place_id)
    await c.execute(
        """INSERT INTO listing_snapshots (listing_id, latitude, longitude, address_id, created_at)
           VALUES ($1, $2, $3, $4, now() - make_interval(secs => $5))""",
        listing, lat, LON, address_id, address_id % 1000)
    return address_id


def _service(c, session, url):
    client = PostcodesIOClient(session=session)
    return GeocodingService(client, PlaceRepository(c), AddressRepository(c))


async def _chain(c, address_id):
    return await c.fetch(
        """WITH RECURSIVE up AS (
               SELECT p.id, p.name, p.place_type, p.parent_id FROM places p
               JOIN addresses a ON a.place_id = p.id WHERE a.id = $1
               UNION ALL
               SELECT p.id, p.name, p.place_type, p.parent_id FROM places p JOIN up ON p.id = up.parent_id)
           SELECT place_type, name FROM up""", address_id)


async def test_an_address_takes_its_place_chain_and_a_fuller_display_address(conn, postcodes_io):
    address_id = await _address(conn, "1 Geotest Road", FOUND)
    async with aiohttp.ClientSession() as session:
        stats = await _service(conn, session, postcodes_io).process_batch(batch_size=100000)
    assert stats.successfully_geocoded >= 1
    assert [tuple(r) for r in await _chain(conn, address_id)] == [
        ("postcode", "ZZ9 9GA"), ("locality", "Geotest Ward"), ("town", "Geotest District"),
        ("county", "Geotestshire")]
    assert await conn.fetchval("SELECT display_address FROM addresses WHERE id = $1", address_id) == \
        "1 Geotest Road, Geotest Ward, Geotest District, Geotestshire, ZZ9 9GA"


@pytest.mark.parametrize("lat", [EMPTY, FAILING, NO_POSTCODE, REFUSED, GARBLED])
async def test_a_failed_lookup_leaves_the_address_for_the_next_batch(conn, postcodes_io, lat):
    address_id = await _address(conn, "3 Geotest Road", lat)
    async with aiohttp.ClientSession() as session:
        service = _service(conn, session, postcodes_io)
        assert await service.geocode_address(AddressToGeocode(address_id, lat, LON, None, "3 Geotest Road")) is False
    assert await conn.fetchval("SELECT place_id FROM addresses WHERE id = $1", address_id) is None


async def test_an_address_at_the_coordinates_of_one_geocoded_is_merged_into_it(conn, postcodes_io):
    async with aiohttp.ClientSession() as session:
        service = _service(conn, session, postcodes_io)
        canonical = await _address(conn, "Geotest Road", FOUND, listing="GEOTEST1")
        assert await service.geocode_address(AddressToGeocode(canonical, FOUND, LON, None, "Geotest Road"))
        # The same house again, its street written differently: same pin, another building text.
        stub = await _address(conn, "Geotest Road, Geotown", FOUND, listing="GEOTEST2")
        assert await service.geocode_address(AddressToGeocode(stub, FOUND, LON, None, "Geotest Road, Geotown"))
    assert await conn.fetchval("SELECT count(*) FROM addresses WHERE id = $1", stub) == 0
    assert await conn.fetchval("SELECT address_id FROM listing_snapshots WHERE listing_id = 'GEOTEST2'") == canonical


async def test_an_address_with_the_building_and_place_of_another_is_merged_into_it(conn, postcodes_io):
    place = (await PlaceRepository(conn).build_hierarchy(
        county="Geotestshire", town="Geotest District", locality="Geotest Ward", postcode="ZZ9 9GA")).most_specific_id
    existing = await _address(conn, "2 Geotest Road", 52.0, place_id=place, listing="GEOTEST1",
                              display="2 Geotest Road, kept")
    stub = await _address(conn, "2 Geotest Road", FOUND, listing="GEOTEST2")
    async with aiohttp.ClientSession() as session:
        assert await _service(conn, session, postcodes_io).geocode_address(
            AddressToGeocode(stub, FOUND, LON, None, "2 Geotest Road"))
    assert await conn.fetchval("SELECT count(*) FROM addresses WHERE id = $1", stub) == 0
    assert await conn.fetchval("SELECT address_id FROM listing_snapshots WHERE listing_id = 'GEOTEST2'") == existing


async def test_one_address_by_its_id(conn, postcodes_io):
    address_id = await _address(conn, "4 Geotest Road", FOUND)
    assert await geocoding.reverse_geocode_single_address(address_id) is True
    assert await conn.fetchval("SELECT place_id FROM addresses WHERE id = $1", address_id) is not None
    assert await geocoding.reverse_geocode_single_address(-1) is False          # no such address


async def test_the_client_opens_its_own_session_and_reports_a_network_error(postcodes_io):
    async with PostcodesIOClient() as client:
        found = await client.batch_reverse_geocode([(FOUND, LON), (EMPTY, LON)])
        assert [r.postcode if r else None for r in found] == ["ZZ9 9GA", None]
        session = client._session
    assert session.closed and client._session is None

    unreachable = PostcodesIOClient()
    unreachable.BASE_URL = "http://127.0.0.1:9"        # nothing listens there
    async with unreachable:
        assert await unreachable.reverse_geocode(FOUND, LON) is None

    with pytest.raises(RuntimeError, match="Session not initialized"):
        await PostcodesIOClient().batch_reverse_geocode([(FOUND, LON)])
