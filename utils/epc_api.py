"""
The Energy Performance of Buildings register's developer API (FR-12.2),
the GOV.UK "Get energy performance of buildings data" service.

Every request is a GET with the bearer token from the account page of the
service (EPC_API_TOKEN) and Accept: application/json:

    GET /api/domestic/search?postcode=RG30 3HN&page_size=5000&current_page=1
        the domestic certificates of a postcode: certificateNumber,
        addressLine1 to addressLine4, postcode, registrationDate, uprn ...;
        404 when it has none; more than page_size come in pages
    GET /api/certificate?certificate_number=1111-2222-3333-4444-5555
        a full certificate, whose data holds total_floor_area, built_form,
        property_type and number_habitable_rooms

A refused token raises PermissionError, so a run stops at once; a 429
waits as long as Retry-After asks, a few times, before giving up.
"""
import asyncio
import os
from datetime import date
from typing import List, Optional

import httpx

from utils.epc import Certificate, Details, details_of

BASE_URL = "https://api.get-energy-performance-data.communities.gov.uk"
PAGE_SIZE = 5000
RETRIES = 3                 # waits after a 429 before giving up
DEFAULT_WAIT = 10.0         # seconds, when a 429 gives no Retry-After


def _date(value) -> Optional[date]:
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def certificate_of(row: dict) -> Optional[Certificate]:
    """A search result row as a Certificate, without its floor area."""
    number = row.get("certificateNumber")
    postcode = " ".join(str(row.get("postcode") or "").replace("+", " ").upper().split())
    if not number or not postcode:
        return None
    uprn = row.get("uprn")
    return Certificate(
        certificate_id=str(number), postcode=postcode,
        address1=row.get("addressLine1"), address2=row.get("addressLine2"), address3=row.get("addressLine3"),
        address4=row.get("addressLine4"), uprn=None if uprn is None else str(uprn), floor_m2=None,
        lodged_on=_date(row.get("registrationDate")))


class EpcApiClient:
    """The register's API: the certificates of a postcode, and a
    certificate's floor area."""

    def __init__(self, token: str, client: Optional[httpx.AsyncClient] = None, sleep=asyncio.sleep):
        self.token = token
        self._client = client
        self._owns = client is None
        self._sleep = sleep

    @classmethod
    def from_env(cls) -> "EpcApiClient":
        token = os.environ.get("EPC_API_TOKEN", "").strip()
        if not token:
            raise PermissionError("EPC_API_TOKEN is not set: add the token from the service's account page "
                                  "to .env.prod")
        return cls(token)

    async def __aenter__(self) -> "EpcApiClient":
        if self._client is None:
            self._client = httpx.AsyncClient(base_url=BASE_URL, timeout=httpx.Timeout(30.0))
        return self

    async def __aexit__(self, *exc) -> bool:
        if self._owns and self._client is not None:
            await self._client.aclose()
            self._client = None
        return False

    async def _get(self, path: str, params: dict) -> Optional[dict]:
        """The JSON of a GET, or None for a 404."""
        headers = {"Authorization": f"Bearer {self.token}", "Accept": "application/json"}
        for attempt in range(RETRIES + 1):
            response = await self._client.get(path, params=params, headers=headers)
            if response.status_code in (401, 403):
                raise PermissionError(f"HTTP {response.status_code}")
            if response.status_code == 404:
                return None
            if response.status_code == 429 and attempt < RETRIES:
                try:
                    wait = float(response.headers.get("Retry-After", DEFAULT_WAIT))
                except ValueError:
                    wait = DEFAULT_WAIT
                await self._sleep(wait)
                continue
            response.raise_for_status()
            return response.json()
        return None

    async def certificates(self, postcode: str) -> List[Certificate]:
        """The domestic certificates of a postcode, every page of them."""
        found: List[Certificate] = []
        page = 1
        while True:
            payload = await self._get("/api/domestic/search",
                                      {"postcode": postcode, "page_size": PAGE_SIZE, "current_page": page})
            if not payload:
                return found
            rows = payload.get("data") or []
            if isinstance(rows, dict):          # the documented example wraps the list in an object
                rows = next((v for v in rows.values() if isinstance(v, list)), [])
            found += [c for c in (certificate_of(r) for r in rows if isinstance(r, dict)) if c]
            next_page = (payload.get("pagination") or {}).get("nextPage")
            if not next_page or next_page == page:
                return found
            page = next_page

    async def details(self, certificate_id: str) -> Optional[Details]:
        """A certificate's floor area, built form, property type and
        habitable rooms; None when the register does not know the number."""
        payload = await self._get("/api/certificate", {"certificate_number": certificate_id})
        data = (payload or {}).get("data")
        return details_of(data) if isinstance(data, dict) else None

    async def floor_area(self, certificate_id: str) -> Optional[float]:
        """A certificate's total floor area in m2, or None when it has none
        or the register does not know the number."""
        found = await self.details(certificate_id)
        return found.floor_m2 if found else None
