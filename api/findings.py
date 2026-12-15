"""
Finding routes (FR-11.9): what viewings saw on a house, over the same
repository as manage_viewings.py (db/repositories/viewings.py). Every
route needs the token (app.py).

    GET   /api/findings?listing_id=          the house's findings, oldest first, and its estimate
    POST  /api/findings                      {"listing_id", "category", "severity", "description", ...}
    PATCH /api/findings/{finding_id}         change a finding, dismiss it, or add the photos that show it
    POST  /api/findings/import?dry_run=      {"listing_id", "viewing"?, "findings": [...]}: an assessment
                                             made elsewhere, all of it or nothing

A house is named by any of its listing IDs. A finding points at the
photos that show it by id or by file name, among the photos of the
house's viewings. An import skips a finding whose category and
description, case and spacing aside, the house holds already, so the
same assessment sent again adds nothing.

    201  a finding added, or an import that stored one    200  any other answer
    404  no house is known for the listing, or no such finding
    422  a photo or viewing not of this house, a cost whose low figure is
         above its high one, an unknown room kind, nothing to change, a
         finding of an import that cannot be read (every one named), or
         a malformed request
"""
from typing import Dict, Union

from fastapi import APIRouter, Path, Query, Request, Response
from fastapi.responses import JSONResponse

from api.schemas import (
    Estimate, Finding, FindingIn, FindingPatch, Findings, FindingsImported, FindingsImportIn, FindingSkipped,
    Malformed, Refused,
)
from api.types import LISTING_ID_PATTERN
from db.repositories.viewings import NoHouse, ViewingRepository, findings_from_json
from db.watchlist_commands import LONDON

router = APIRouter(prefix="/findings", tags=["findings"])

FindingIdPath = Path(ge=1, le=2_147_483_647, description="The finding's id")

# A finding cannot be without these: null is refused for them.
_REQUIRED = ("category", "severity", "description", "optional", "status")

_NO_HOUSE = {404: {"model": Refused, "description": "No house is known for the listing (outcome no_house)"}}


def _invalid(what: str) -> dict:
    return {422: {"model": Union[Malformed, Refused], "description": f"{what} (outcome invalid), "
                                                                     f"or a malformed request"}}


def _refused(request: Request, outcome: str, detail: str, status: int) -> JSONResponse:
    request.state.result = outcome
    return JSONResponse(Refused(outcome=outcome, detail=detail).model_dump(), status_code=status)


def finding_of(row: Dict) -> Finding:
    return Finding(id=row["id"], dwelling_id=row["dwelling_id"], viewing_id=row["viewing_id"],
                   room_kind=row["room_kind"], category=row["category"], severity=row["severity"],
                   description=row["description"], fix=row["fix"], cost_low=row["cost_low"],
                   cost_high=row["cost_high"], specialist=row["specialist"], optional=row["optional"],
                   status=row["status"], photos=list(row["photo_ids"]),
                   created_at=row["created_at"].astimezone(LONDON), updated_at=row["updated_at"].astimezone(LONDON))


def estimate_of(row: Dict) -> Estimate:
    return Estimate(low=row["low"], high=row["high"], findings=row["findings"], provisional=row["provisional"],
                    why=list(row["why"]))


@router.get("", response_model=Findings, responses={
    **_NO_HOUSE, 422: {"model": Malformed, "description": "A malformed request"}})
async def list_findings(request: Request,
                        listing_id: str = Query(pattern=LISTING_ID_PATTERN, description="Any listing of the house")):
    """The findings on the house of listing_id, oldest first, and its
    refurbishment estimate."""
    repo = ViewingRepository(request.app.state.pool)
    try:
        rows = await repo.findings(listing_id)
        estimate = await repo.estimate(listing_id)
    except NoHouse as e:
        return _refused(request, "no_house", str(e), 404)
    return Findings(findings=[finding_of(r) for r in rows], estimate=estimate_of(estimate))


@router.post("", response_model=Finding, status_code=201, responses={
    **_NO_HOUSE, **_invalid("A photo or viewing not of this house, a cost's figures the wrong way round, "
                            "or an unknown room kind")})
async def add_finding(body: FindingIn, request: Request):
    """Record a finding on the house of listing_id, with the photos that
    show it."""
    values = body.model_dump(exclude={"listing_id"})
    values["photos"] = tuple(values["photos"])
    try:
        row = await ViewingRepository(request.app.state.pool).add_finding(body.listing_id, **values)
    except NoHouse as e:
        return _refused(request, "no_house", str(e), 404)
    except ValueError as e:
        return _refused(request, "invalid", str(e), 422)
    request.state.result = "added"
    return finding_of(row)


@router.patch("/{finding_id}", response_model=Finding, responses={
    404: {"model": Refused, "description": "No such finding (outcome finding_not_found)"},
    **_invalid("Nothing to change, null for a field a finding needs, a photo or viewing not of this house, "
               "a cost's figures the wrong way round, or an unknown room kind")})
async def change_finding(body: FindingPatch, request: Request, finding_id: int = FindingIdPath):
    """Change a finding's fields, dismiss it (status dismissed), or add
    the photos that show it."""
    changes = {field: getattr(body, field) for field in body.model_fields_set - {"photos"}}
    photos = tuple(body.photos)
    if not changes and not photos:
        return _refused(request, "invalid", "Nothing to change: give a field of the finding, or photos", 422)
    if isinstance(changes.get("description"), str):
        changes["description"] = changes["description"].strip()
    cleared = [field for field in _REQUIRED if field in changes and changes[field] in (None, "")]
    if cleared:
        return _refused(request, "invalid", f"A finding cannot be without its {', '.join(cleared)}", 422)
    try:
        row = await ViewingRepository(request.app.state.pool).update_finding(finding_id, photos=photos, **changes)
    except ValueError as e:
        return _refused(request, "invalid", str(e), 422)
    if row is None:
        return _refused(request, "finding_not_found", f"No finding {finding_id}", 404)
    request.state.result = "changed"
    return finding_of(row)


@router.post("/import", response_model=FindingsImported, status_code=201, responses={
    200: {"model": FindingsImported, "description": "Nothing stored: a dry run, or every finding held already"},
    **_NO_HOUSE,
    **_invalid("A finding that cannot be read, every one named by its number, a photo or viewing not of "
               "this house")})
async def import_findings(body: FindingsImportIn, request: Request, response: Response,
                          dry_run: bool = Query(False, description="Check everything and store nothing")):
    """Add an assessment's findings to the house of listing_id in one go:
    all of them, or on any problem none."""
    try:
        viewing, findings = findings_from_json({"viewing": body.viewing, "findings": body.findings})
        result = await ViewingRepository(request.app.state.pool).import_findings(
            body.listing_id, findings, viewing_id=viewing, dry_run=dry_run)
    except NoHouse as e:
        return _refused(request, "no_house", str(e), 404)
    except ValueError as e:
        return _refused(request, "invalid", str(e), 422)
    stored = bool(result["added"]) and not dry_run
    request.state.result = "dry_run" if dry_run else ("imported" if stored else "nothing_added")
    response.status_code = 201 if stored else 200
    return FindingsImported(dry_run=dry_run, added=[finding_of(r) for r in result["added"]],
                            skipped=[FindingSkipped(category=s["category"], description=s["description"])
                                     for s in result["skipped"]])
