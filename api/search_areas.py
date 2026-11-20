"""
Search area routes (FR-10.8): the searches of the daily scrape, the rows
of search_areas. Every route needs the token (app.py).

    GET   /api/search-areas            every search, with the URL it opens
    POST  /api/search-areas            {"area", "region_id", "max_price", ...}   add one
    PATCH /api/search-areas/{area}     {"enabled"?, "max_price"?}   switch one on or off, change its cap

A change takes effect at the next daily scrape, which reads the enabled
rows when it starts. The rules are SearchDefinition's
(scraper/search_urls.py), through the repository.

    201  added            200  updated
    404  no such area     409  the area has a search already
    422  a value the rules refuse, or a malformed request
"""
from typing import Dict, Union

from fastapi import APIRouter, Path, Request, Response
from fastapi.responses import JSONResponse

from api.schemas import (
    Malformed, Refused, SearchArea, SearchAreaChanged, SearchAreaIn, SearchAreaPatch, SearchAreas,
)
from db.repositories.search_areas import SearchAreaRepository, definition
from db.watchlist_commands import LONDON
from scraper.search_urls import SearchDefinition, build_url

router = APIRouter(prefix="/search-areas", tags=["search areas"])

AreaPath = Path(pattern=r"^[A-Za-z][A-Za-z-]*$", max_length=60, description="The area, in any case")

_INVALID = {422: {"model": Union[Refused, Malformed],
                  "description": "A value the rules refuse (outcome invalid) or a malformed request"}}


def area_of(row: Dict) -> SearchArea:
    return SearchArea(
        area=row["area"], region_id=row["region_id"], max_price=row["max_price"],
        min_bedrooms=row["min_bedrooms"], property_types=list(row["property_types"]), enabled=row["enabled"],
        url=build_url(definition(row)), created_at=row["created_at"].astimezone(LONDON),
        updated_at=row["updated_at"].astimezone(LONDON),
    )


def _refused(request: Request, outcome: str, detail: str, status: int) -> JSONResponse:
    request.state.result = outcome
    return JSONResponse(Refused(outcome=outcome, detail=detail).model_dump(), status_code=status)


@router.get("", response_model=SearchAreas)
async def list_areas(request: Request):
    """Every search, in the order they were added, with the URL each opens."""
    rows = await SearchAreaRepository(request.app.state.pool).all()
    return SearchAreas(areas=[area_of(r) for r in rows], enabled=sum(1 for r in rows if r["enabled"]))


@router.post("", response_model=SearchAreaChanged, status_code=201, responses={
    409: {"model": Refused, "description": "The area has a search already (outcome area_exists)"},
    **_INVALID,
})
async def add_area(request: Request, body: SearchAreaIn):
    """Add a search. Its region ID comes from a Rightmove search URL for the
    area: locationIdentifier=REGION%5E1114 is 1114."""
    try:
        search = SearchDefinition(area=body.area, region_id=body.region_id, max_price=body.max_price,
                                  min_bedrooms=body.min_bedrooms, property_types=tuple(body.property_types),
                                  enabled=body.enabled)
    except ValueError as e:
        return _refused(request, "invalid", str(e), 422)
    row = await SearchAreaRepository(request.app.state.pool).add(search)
    if row is None:
        return _refused(request, "area_exists", f"{body.area} has a search already: change it with PATCH.", 409)
    request.state.result = "added"
    return SearchAreaChanged(outcome="added", area=area_of(row))


@router.patch("/{area}", response_model=SearchAreaChanged, responses={
    404: {"model": Refused, "description": "No search for that area (outcome area_not_found)"},
    **_INVALID,
})
async def update_area(request: Request, response: Response, body: SearchAreaPatch, area: str = AreaPath):
    """Switch a search on or off, or change its price cap."""
    if body.enabled is None and body.max_price is None:
        return _refused(request, "invalid", "Give enabled, max_price or both.", 422)
    try:
        row = await SearchAreaRepository(request.app.state.pool).update(area, body.enabled, body.max_price)
    except ValueError as e:
        return _refused(request, "invalid", str(e), 422)
    if row is None:
        return _refused(request, "area_not_found", f"There is no search for {area}.", 404)
    request.state.result = "updated"
    return SearchAreaChanged(outcome="updated", area=area_of(row))
