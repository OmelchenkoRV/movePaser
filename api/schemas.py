"""
The API's request and response bodies: its contract, as the OpenAPI
schema at /api/docs shows it (with API_DOCS=true).

Every answer is built from one of these models, so FastAPI checks it
against the model before it is sent, and tests/unit/api/test_contract.py
fails when a field the contract promises is renamed or dropped. A field
may be added without a new API version; renaming or removing one, or
changing its type or meaning, breaks clients.

Times are London time with their offset (ISO 8601; a zero offset is
written "Z"). check_every is the CLI's form ("8h", "2d"). is_auction is
null until a full scrape has read Rightmove's auction flag for the
listing (FR-3.8).
"""
from datetime import date, datetime
from typing import Annotated, List, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, JsonValue, StrictFloat, StrictInt, StrictStr

from api.types import ListingId
from scraper.search_urls import HOUSE_TYPES

# The outcomes of the watchlist commands (db/watchlist_commands.py).
SuccessOutcome = Literal["added", "reactivated", "updated", "deactivated", "hot_set", "hot_cleared", "interval_set"]
RefusalOutcome = Literal["not_watched", "limit_reached", "listing_not_found", "listing_removed", "no_agent",
                         "fetch_failed", "invalid", "area_exists", "area_not_found", "setting_not_found",
                         "no_house", "viewing_not_found", "storage_unavailable", "photo_not_found",
                         "finding_not_found"]


# Requests

class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class WatchIn(_Body):
    listing_id: ListingId
    reason: Optional[str] = Field(None, max_length=2000, description="At most 500 characters once trimmed")
    every: Optional[str] = Field(None, max_length=40, examples=["8h"],
                                 description="Check interval, at least 1h; 8h when not given")


class IntervalIn(_Body):
    every: str = Field(max_length=40, examples=["4h"], description="Check interval, at least 1h")


class HotIn(_Body):
    until: str = Field(max_length=40, examples=["2026-12-03", "2026-12-02T18:00", "48h"],
                       description="A date (the start of that day, London time), a date and time, "
                                   "a duration from now, or off")


# Responses

class Health(BaseModel):
    status: Literal["ok", "unavailable"]


class Listing(BaseModel):
    """One agent's listing of a house, as v_dwelling_latest lists it."""
    listing_id: str
    agent: Optional[str] = None
    branch_id: Optional[str] = Field(None, description="Rightmove branch ID of the agent")
    status: Optional[str] = Field(None, description="Rightmove's sale status; null when available")
    price: Optional[int] = None
    live: bool = Field(description="False once the listing is off the market")
    is_auction: Optional[bool] = Field(None, description="Sold by auction; null until read (FR-3.8)")


class House(BaseModel):
    """A watched house and its listings (FR-1.8)."""
    dwelling_id: int
    address: Optional[str] = None
    postcode: Optional[str] = None
    active: bool
    reason: Optional[str] = None
    check_every: str = Field(examples=["8h"])
    hot_until: Optional[datetime] = None
    hot: bool = Field(description="Checked hourly now: active, with hot_until in the future")
    added_via_listing_id: str
    added_at: datetime
    deactivated_at: Optional[datetime] = None
    live_listings: int
    listings: List[Listing]


class Watchlist(BaseModel):
    houses: List[House]
    active: int = Field(description="Houses watched now")


class FirstSight(BaseModel):
    """FR-1.5: what the light fetch of a never-scraped listing found."""
    agent: str
    queued: bool = Field(description="False when it was already queued for its first full scrape")


class Changed(BaseModel):
    """The answer to a write that went through."""
    outcome: SuccessOutcome
    listing_id: str
    house: Optional[House] = None
    first_sight: Optional[FirstSight] = None


class Refused(BaseModel):
    """The answer to a write the rules refused. FastAPI's own 422 for a
    malformed request has its own shape (detail is a list)."""
    outcome: RefusalOutcome
    detail: str


class ValidationIssue(BaseModel):
    loc: List[Union[str, int]]
    msg: str
    type: str


class Malformed(BaseModel):
    """FastAPI's own 422, for a request whose body or path does not fit
    the models: a missing field, a wrong type, a listing ID that is not
    digits only."""
    detail: List[ValidationIssue]


# Search areas (FR-10.8)

class SearchAreaIn(_Body):
    area: str = Field(max_length=60, examples=["Reading"],
                      description="As in displayLocationIdentifier, without .html: letters and hyphens")
    region_id: int = Field(examples=[1114], description="From a Rightmove search URL: REGION%5E1114 is 1114")
    max_price: int = Field(examples=[400000])
    min_bedrooms: int = 3
    max_bedrooms: Optional[int] = Field(None, examples=[2], description="null: no upper limit")
    property_types: List[str] = Field(default_factory=lambda: list(HOUSE_TYPES),
                                      description="Rightmove's propertyTypes values")
    enabled: bool = True
    name: Optional[str] = Field(None, max_length=60, examples=["Reading-2-bed-semis"],
                                description="For a second search of an area: letters, digits and hyphens. "
                                            "null: the area")
    notify: bool = Field(True, description="false: the listings are stored and left out of the daily email")


class SearchAreaPatch(_Body):
    notify: Optional[bool] = Field(None, description="Whether the daily email carries its listings")
    enabled: Optional[bool] = Field(None, description="false pauses the search from the next daily scrape")
    max_price: Optional[int] = Field(None, examples=[425000])


class SearchArea(BaseModel):
    name: str = Field(description="What PATCH finds it by: the area, unless it was given another")
    area: str
    region_id: int
    max_price: int
    min_bedrooms: int
    max_bedrooms: Optional[int]
    property_types: List[str]
    enabled: bool
    notify: bool = Field(description="false: its listings are stored and left out of the daily email")
    url: str = Field(description="The search URL the daily scrape opens")
    created_at: datetime
    updated_at: datetime


class SearchAreas(BaseModel):
    areas: List[SearchArea]
    enabled: int = Field(description="Searches the next daily scrape runs")


class SearchAreaChanged(BaseModel):
    outcome: Literal["added", "updated"]
    area: SearchArea


# Settings (FR-10.4 to FR-10.6)

# A setting's value: a number, a text such as "07:00", or a list of
# texts. Strict, so true is not read as 1.
SettingValue = Union[StrictInt, StrictFloat, StrictStr, List[StrictStr]]


class SettingIn(_Body):
    value: SettingValue = Field(examples=[0.6], description="Checked against the setting's rule before it is stored")


class Setting(BaseModel):
    key: str = Field(examples=["photo.white_canvas_share", "watchlist_check.daily_request_cap"])
    stored_in: Literal["app_settings", "task_payload"] = Field(
        description="app_settings for a cross-cutting setting, task_payload for one of the watchlist "
                    "schedule's (keys watchlist_check.*)")
    description: str
    default: SettingValue = Field(description="The value in the code")
    value: SettingValue = Field(description="The value the next run uses")
    stored: Optional[JsonValue] = Field(None, description="The value stored; null when none is and the default applies")
    problem: Optional[str] = Field(None, description="Why the stored value is not used; null when it is")
    updated_at: Optional[datetime] = Field(
        None, description="When the app_settings row was written; null without one, and for task_payload")


class Settings(BaseModel):
    settings: List[Setting] = Field(description="The app_settings ones first, then the watchlist schedule's")


class SettingChanged(BaseModel):
    outcome: Literal["updated", "reset"]
    setting: Setting


# Viewings (FR-11.1, FR-11.2, FR-11.9)

class ViewingIn(_Body):
    listing_id: ListingId = Field(description="Any listing of the house; the viewing was booked through it")
    viewed_on: date = Field(examples=["2026-12-13"])
    attendees: Optional[str] = Field(None, max_length=200)
    impression: Optional[Literal["go_on", "maybe", "no"]] = None
    notes: Optional[str] = Field(None, max_length=4000)


class Viewing(BaseModel):
    """A viewing of a house (dwelling), with the number of its photos."""
    id: int
    dwelling_id: int
    listing_id: Optional[str] = Field(None, description="The listing it was booked through")
    viewed_on: date
    attendees: Optional[str] = None
    impression: Optional[Literal["go_on", "maybe", "no"]] = None
    notes: Optional[str] = None
    photos: int
    created_at: datetime


class Viewings(BaseModel):
    viewings: List[Viewing] = Field(description="The house's viewings, newest first")


class Photo(BaseModel):
    """A viewing's photo. The file itself is private: no URL is given."""
    id: int
    file: str = Field(description="Its file name")
    taken_at: Optional[datetime] = Field(None, description="From its EXIF data; null when it has none")
    room_kind: Optional[str] = None
    caption: Optional[str] = None


class PhotoPatch(_Body):
    """What a photo shows. A field left out stays as it is; null clears it."""
    room_kind: Optional[str] = Field(None, max_length=20, examples=["bathroom"],
                                     description="kitchen, bedroom, bathroom, living, dining, hall ... "
                                                 "(the floorplan reader's room kinds), or outside: front, "
                                                 "rear, side, garden, roof")
    caption: Optional[str] = Field(None, max_length=500, examples=["Stain on the ceiling above the shower"])


class Photos(BaseModel):
    photos: List[Photo] = Field(description="In the order they were taken")


class PhotoFailure(BaseModel):
    file: str
    detail: str


class PhotoUpload(BaseModel):
    """What an upload did, by file name."""
    viewing_id: int
    stored: List[str]
    skipped: List[str] = Field(description="Names the viewing holds already: nothing is stored twice")
    failed: List[PhotoFailure] = Field(description="Not stored: not a photo, too large, or storage failed")
    undated: List[str] = Field(description="Stored without a time: their EXIF data has none")


# Findings (FR-11.3 to FR-11.5, FR-11.9)

Category = Literal["damp", "cracks", "roof", "heating", "electrics", "plumbing", "windows", "asbestos",
                   "garden_fences", "trees", "layout", "other"]
Severity = Literal["cosmetic", "moderate", "serious", "deal_breaker"]
FindingStatus = Literal["open", "confirmed", "dismissed", "fixed"]
Cost = Annotated[StrictInt, Field(ge=0, le=10_000_000)]
PhotoRef = Union[Annotated[StrictInt, Field(ge=1, le=2_147_483_647)], Annotated[StrictStr, Field(max_length=200)]]



def _room():
    return Field(None, max_length=20, examples=["bathroom"],
                 description="One of the floorplan reader's room kinds, or outside: front, rear, side, garden, roof")


class FindingIn(_Body):
    """A finding on a house. A single cost figure stands for both ends of
    the range."""
    listing_id: ListingId = Field(description="Any listing of the house")
    category: Category
    severity: Severity
    description: str = Field(min_length=1, max_length=2000, examples=["Stain on the ceiling above the shower"])
    room_kind: Optional[str] = _room()
    fix: Optional[str] = Field(None, max_length=2000)
    cost_low: Optional[Cost] = None
    cost_high: Optional[Cost] = None
    specialist: Optional[str] = Field(None, max_length=100, examples=["roofer"],
                                      description="Who must look first; the estimate is provisional until then")
    optional: bool = Field(False, description="Listed, but not counted in the estimate")
    status: FindingStatus = "open"
    viewing_id: Optional[int] = Field(None, ge=1, le=2_147_483_647, description="The viewing that saw it")
    photos: List[PhotoRef] = Field([], max_length=50,
                                   description="Photos of the house's viewings that show it, by id or file name; "
                                               "a name on several viewings is looked for on viewing_id first")


class FindingPatch(_Body):
    """A change to a finding. A field left out stays as it is; null clears
    room_kind, fix, a cost, specialist or viewing_id. photos are added to
    the ones it has."""
    category: Optional[Category] = None
    severity: Optional[Severity] = None
    description: Optional[str] = Field(None, min_length=1, max_length=2000)
    room_kind: Optional[str] = _room()
    fix: Optional[str] = Field(None, max_length=2000)
    cost_low: Optional[Cost] = None
    cost_high: Optional[Cost] = None
    specialist: Optional[str] = Field(None, max_length=100)
    optional: Optional[bool] = None
    status: Optional[FindingStatus] = Field(None, description="dismissed takes it out of the estimate")
    viewing_id: Optional[int] = Field(None, ge=1, le=2_147_483_647)
    photos: List[PhotoRef] = Field([], max_length=50, description="Photos to add, by id or file name")


class FindingsImportIn(_Body):
    """An assessment made elsewhere, as manage_viewings.py import reads it
    from a file: the same findings, words read loosely ("Garden and
    fences", "deal-breaker"), a cost as a number, [low, high] or
    {"low", "high"}."""
    listing_id: ListingId = Field(description="Any listing of the house")
    viewing: Optional[int] = Field(None, ge=1, le=2_147_483_647,
                                   description="The viewing of the findings that name none")
    findings: List[JsonValue] = Field(min_length=1, max_length=200, examples=[[
        {"category": "roof", "severity": "moderate", "description": "Slipped tiles over the bay",
         "room": "loft", "cost": [400, 800], "photos": ["IMG_0001.jpg"]}]])


class Finding(BaseModel):
    """What a viewing saw on a house."""
    id: int
    dwelling_id: int
    viewing_id: Optional[int] = None
    room_kind: Optional[str] = None
    category: Category
    severity: Severity
    description: str
    fix: Optional[str] = None
    cost_low: Optional[int] = None
    cost_high: Optional[int] = None
    specialist: Optional[str] = None
    optional: bool
    status: FindingStatus
    photos: List[int] = Field(description="The ids of the photos that show it")
    created_at: datetime
    updated_at: datetime


class Estimate(BaseModel):
    """The house's refurbishment estimate (FR-11.4, FR-11.5): the sums of
    the low and the high costs of its open and confirmed findings,
    optional ones left out. offer_price takes it when no cost is passed."""
    low: int
    high: int
    findings: int = Field(description="The findings counted")
    provisional: bool = Field(description="A counted finding is serious or a deal-breaker, waits for a "
                                          "specialist, or has no cost")
    why: List[str] = Field(description="What makes it provisional")


class Findings(BaseModel):
    findings: List[Finding] = Field(description="Every finding on the house, oldest first, dismissed ones too")
    estimate: Estimate


class FindingSkipped(BaseModel):
    category: Category
    description: str


class FindingsImported(BaseModel):
    """What an import did. With dry_run nothing is stored: added lists what
    would be, with ids that are not kept."""
    dry_run: bool
    added: List[Finding]
    skipped: List[FindingSkipped] = Field(description="The house holds a finding of the same category and "
                                                      "description already, case and spacing aside")


class Message(BaseModel):
    """The answer of the token check and the rate limit: 401 without a
    valid token, 429 over 30 requests a minute (with Retry-After), 503
    when the deployment has no API_TOKEN."""
    detail: str


# Answers any route may give before it runs (security.py).
GUARD_RESPONSES = {
    429: {"model": Message, "description": "Over 30 requests a minute from this address; see Retry-After"},
}
TOKEN_RESPONSES = {
    401: {"model": Message, "description": "No valid bearer token"},
    **GUARD_RESPONSES,
    503: {"model": Message, "description": "The deployment has no API_TOKEN"},
}
