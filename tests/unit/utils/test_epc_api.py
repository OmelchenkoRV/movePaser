"""
The EPC register's API client (FR-12.2): a postcode's certificates page by
page, a certificate's floor area, and what a refused token, a 404 and a
429 do.
"""
from datetime import date

import httpx
import pytest

from utils.epc_api import BASE_URL, EpcApiClient

pytestmark = [pytest.mark.unit]


def _row(n, postcode="ZZ9+9AA"):
    return {"certificateNumber": f"0000-0000-0000-0000-000{n}", "addressLine1": f"{n} Itest Road",
            "addressLine2": None, "addressLine3": None, "addressLine4": None, "postcode": postcode,
            "registrationDate": "2024-02-01", "uprn": 100012345678, "schemaType": "RdSAP-Schema-21.0.0"}


def _client(handler, sleeps=None):
    async def sleep(seconds):
        sleeps.append(seconds)
    http = httpx.AsyncClient(base_url=BASE_URL, transport=httpx.MockTransport(handler))
    return EpcApiClient("t0ken", client=http, sleep=sleep)


@pytest.mark.asyncio
async def test_a_postcode_s_certificates_come_page_by_page():
    asked = []

    def handler(request):
        asked.append(dict(request.url.params))
        assert request.headers["Authorization"] == "Bearer t0ken"
        assert request.headers["Accept"] == "application/json"
        page = int(request.url.params["current_page"])
        return httpx.Response(200, json={"data": [_row(page)], "pagination": {
            "totalRecords": 2, "currentPage": page, "totalPages": 2, "nextPage": 2 if page == 1 else None}})

    async with _client(handler) as client:
        found = await client.certificates("ZZ9 9AA")
    assert [(c.certificate_id, c.postcode, c.address1, c.uprn, c.lodged_on, c.floor_m2) for c in found] == [
        ("0000-0000-0000-0000-0001", "ZZ9 9AA", "1 Itest Road", "100012345678", date(2024, 2, 1), None),
        ("0000-0000-0000-0000-0002", "ZZ9 9AA", "2 Itest Road", "100012345678", date(2024, 2, 1), None)]
    assert [(a["postcode"], a["current_page"], a["page_size"]) for a in asked] == [
        ("ZZ9 9AA", "1", "5000"), ("ZZ9 9AA", "2", "5000")]


@pytest.mark.asyncio
async def test_a_postcode_without_certificates_is_a_404_and_gives_none():
    async with _client(lambda request: httpx.Response(404, json={"error": "none"})) as client:
        assert await client.certificates("ZZ9 9AB") == []


@pytest.mark.asyncio
async def test_a_certificate_s_floor_area():
    def handler(request):
        assert request.url.path == "/api/certificate"
        assert request.url.params["certificate_number"] == "0000-0000-0000-0000-0001"
        return httpx.Response(200, json={"data": {"total_floor_area": 97, "uprn": 100012345678}})

    async with _client(handler) as client:
        assert await client.floor_area("0000-0000-0000-0000-0001") == 97.0


@pytest.mark.asyncio
async def test_fr1210_a_certificate_s_form():
    def handler(request):
        if request.url.params["certificate_number"] == "0000-0000-0000-0000-0002":
            return httpx.Response(404, json={"error": "none"})
        return httpx.Response(200, json={"data": {"total_floor_area": 65, "built_form": "Mid-Terrace",
                                                  "property_type": "House", "number_habitable_rooms": 4}})

    async with _client(handler) as client:
        found = await client.details("0000-0000-0000-0000-0001")
        assert (found.floor_m2, found.kind, found.habitable_rooms) == (65.0, "T", 4)
        assert await client.details("0000-0000-0000-0000-0002") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 403])
async def test_a_refused_token_raises_permission_error(status):
    async with _client(lambda request: httpx.Response(status)) as client:
        with pytest.raises(PermissionError, match=str(status)):
            await client.certificates("ZZ9 9AA")


@pytest.mark.asyncio
async def test_too_many_requests_waits_as_asked_then_goes_on():
    answers = [httpx.Response(429, headers={"Retry-After": "2"}), httpx.Response(429),
               httpx.Response(200, json={"data": {"total_floor_area": 61.5}})]
    sleeps = []
    async with _client(lambda request: answers.pop(0), sleeps) as client:
        assert await client.floor_area("0000-0000-0000-0000-0001") == 61.5
    assert sleeps == [2.0, 10.0]


def test_the_token_comes_from_the_environment(monkeypatch):
    monkeypatch.delenv("EPC_API_TOKEN", raising=False)
    with pytest.raises(PermissionError, match="EPC_API_TOKEN is not set"):
        EpcApiClient.from_env()
    monkeypatch.setenv("EPC_API_TOKEN", " abc ")
    assert EpcApiClient.from_env().token == "abc"
