"""
The API's contract (api/schemas.py): the fields each answer promises, the
outcomes it can carry, and the answers each route declares in its OpenAPI
schema.

A field may be added without a new API version, so these tests check
that the promised fields are still there, not that no others are. When
one of them fails, a field was renamed or dropped or a route lost an
answer: that breaks clients, so either keep the old name or say so in
the PR and update the Bruno collection with it.
"""
from datetime import datetime, timezone
from typing import get_args

import pytest

from api import schemas
from api.app import create_app
from api.settings import ApiSettings
from db import watchlist_commands as commands
from db.repositories.watchlist import LIMIT_REACHED, NOT_WATCHED

pytestmark = [pytest.mark.unit]

PROMISED = {
    schemas.Health: {"status"},
    schemas.Listing: {"listing_id", "agent", "branch_id", "status", "price", "live", "is_auction"},
    schemas.House: {"dwelling_id", "address", "postcode", "active", "reason", "check_every", "hot_until",
                    "hot", "added_via_listing_id", "added_at", "deactivated_at", "live_listings", "listings"},
    schemas.Watchlist: {"houses", "active"},
    schemas.FirstSight: {"agent", "queued"},
    schemas.Changed: {"outcome", "listing_id", "house", "first_sight"},
    schemas.Refused: {"outcome", "detail"},
    schemas.Message: {"detail"},
    schemas.SearchArea: {"name", "area", "region_id", "max_price", "min_bedrooms", "max_bedrooms", "property_types",
                         "enabled", "notify", "url", "created_at", "updated_at"},
    schemas.SearchAreas: {"areas", "enabled"},
    schemas.SearchAreaChanged: {"outcome", "area"},
    schemas.Setting: {"key", "stored_in", "description", "default", "value", "stored", "problem", "updated_at"},
    schemas.Settings: {"settings"},
    schemas.SettingChanged: {"outcome", "setting"},
    schemas.Viewing: {"id", "dwelling_id", "listing_id", "viewed_on", "attendees", "impression", "notes", "photos",
                      "created_at"},
    schemas.Viewings: {"viewings"},
    schemas.Photo: {"id", "file", "taken_at", "room_kind", "caption"},
    schemas.Photos: {"photos"},
    schemas.PhotoUpload: {"viewing_id", "stored", "skipped", "failed", "undated"},
    schemas.PhotoFailure: {"file", "detail"},
    schemas.Finding: {"id", "dwelling_id", "viewing_id", "room_kind", "category", "severity", "description", "fix",
                      "cost_low", "cost_high", "specialist", "optional", "status", "photos", "created_at",
                      "updated_at"},
    schemas.Estimate: {"low", "high", "findings", "provisional", "why"},
    schemas.Findings: {"findings", "estimate"},
    schemas.FindingsImported: {"dry_run", "added", "skipped"},
    schemas.FindingSkipped: {"category", "description"},
}

# Fields that may be null: a client has to handle it.
NULLABLE = {
    schemas.Listing: {"agent", "branch_id", "status", "price", "is_auction"},
    schemas.House: {"address", "postcode", "reason", "hot_until", "deactivated_at"},
    schemas.Changed: {"house", "first_sight"},
    schemas.SearchArea: {"max_bedrooms"},
    schemas.Setting: {"stored", "problem", "updated_at"},
    schemas.Viewing: {"listing_id", "attendees", "impression", "notes"},
    schemas.Photo: {"taken_at", "room_kind", "caption"},
    schemas.Finding: {"viewing_id", "room_kind", "fix", "cost_low", "cost_high", "specialist"},
}


@pytest.mark.parametrize("model", PROMISED, ids=lambda m: m.__name__)
def test_every_promised_field_is_there(model):
    assert PROMISED[model] <= set(model.model_fields)


@pytest.mark.parametrize("model", NULLABLE, ids=lambda m: m.__name__)
def test_the_nullable_fields_are_the_ones_a_client_expects(model):
    schema = model.model_json_schema()["properties"]
    nullable = {name for name, field in schema.items()
                if any(option.get("type") == "null" for option in field.get("anyOf", []))}
    assert nullable == NULLABLE[model]


def test_the_outcomes_are_the_commands_outcomes():
    assert set(get_args(schemas.SuccessOutcome)) == set(commands.SUCCEEDED)
    assert set(get_args(schemas.RefusalOutcome)) == {
        NOT_WATCHED, LIMIT_REACHED, commands.LISTING_NOT_FOUND, commands.LISTING_REMOVED,
        commands.NO_AGENT, commands.FETCH_FAILED, "invalid",
        "area_exists", "area_not_found",                     # the search area routes
        "setting_not_found",                                 # the settings routes
        "no_house", "viewing_not_found", "storage_unavailable", "photo_not_found",  # the viewing routes
        "finding_not_found"}                                 # the finding routes


def _answers():
    spec = create_app(ApiSettings(token="k" * 64, docs=True)).openapi()

    def name(schema):
        if "$ref" in schema:
            return schema["$ref"].rsplit("/", 1)[-1]
        return "|".join(sorted(name(s) for s in schema["anyOf"]))

    return {f"{method.upper()} {path}": {status: name(answer["content"]["application/json"]["schema"])
                                         for status, answer in operation["responses"].items()}
            for path, operations in spec["paths"].items() for method, operation in operations.items()}


GUARDED = {"401": "Message", "429": "Message", "503": "Message"}
REFUSED_OR_MALFORMED = "Malformed|Refused"

DECLARED = {
    "GET /api/health": {"200": "Health", "429": "Message", "503": "Health"},
    "GET /api/watchlist": {"200": "Watchlist", **GUARDED},
    "POST /api/watchlist": {"201": "Changed", "200": "Changed", "409": "Refused", "422": REFUSED_OR_MALFORMED,
                            "502": "Refused", **GUARDED},
    "PATCH /api/watchlist/{listing_id}": {"200": "Changed", "404": "Refused", "422": REFUSED_OR_MALFORMED,
                                          **GUARDED},
    "PUT /api/watchlist/{listing_id}/hot": {"200": "Changed", "404": "Refused", "409": "Refused",
                                            "422": REFUSED_OR_MALFORMED, **GUARDED},
    "DELETE /api/watchlist/{listing_id}/hot": {"200": "Changed", "404": "Refused", "422": REFUSED_OR_MALFORMED,
                                               **GUARDED},
    "DELETE /api/watchlist/{listing_id}": {"200": "Changed", "404": "Refused", "422": REFUSED_OR_MALFORMED,
                                           **GUARDED},
    "GET /api/search-areas": {"200": "SearchAreas", **GUARDED},
    "POST /api/search-areas": {"201": "SearchAreaChanged", "409": "Refused", "422": REFUSED_OR_MALFORMED,
                               **GUARDED},
    "PATCH /api/search-areas/{name}": {"200": "SearchAreaChanged", "404": "Refused", "422": REFUSED_OR_MALFORMED,
                                       **GUARDED},
    "GET /api/settings": {"200": "Settings", **GUARDED},
    "GET /api/settings/{key}": {"200": "Setting", "404": "Refused", "422": "Malformed", **GUARDED},
    "PUT /api/settings/{key}": {"200": "SettingChanged", "404": "Refused", "422": REFUSED_OR_MALFORMED, **GUARDED},
    "DELETE /api/settings/{key}": {"200": "SettingChanged", "404": "Refused", "422": REFUSED_OR_MALFORMED,
                                   **GUARDED},
    "POST /api/viewings": {"201": "Viewing", "404": "Refused", "422": "Malformed", **GUARDED},
    "GET /api/viewings": {"200": "Viewings", "404": "Refused", "422": "Malformed", **GUARDED},
    "POST /api/viewings/{viewing_id}/photos": {"201": "PhotoUpload", "200": "PhotoUpload", "404": "Refused",
                                               "422": REFUSED_OR_MALFORMED, **GUARDED,
                                               "503": "Message|Refused"},
    "GET /api/viewings/{viewing_id}/photos": {"200": "Photos", "404": "Refused", "422": "Malformed", **GUARDED},
    "PATCH /api/viewings/{viewing_id}/photos/{photo_id}": {"200": "Photo", "404": "Refused",
                                                           "422": REFUSED_OR_MALFORMED, **GUARDED},
    "GET /api/findings": {"200": "Findings", "404": "Refused", "422": "Malformed", **GUARDED},
    "POST /api/findings": {"201": "Finding", "404": "Refused", "422": REFUSED_OR_MALFORMED, **GUARDED},
    "PATCH /api/findings/{finding_id}": {"200": "Finding", "404": "Refused", "422": REFUSED_OR_MALFORMED,
                                         **GUARDED},
    "POST /api/findings/import": {"201": "FindingsImported", "200": "FindingsImported", "404": "Refused",
                                  "422": REFUSED_OR_MALFORMED, **GUARDED},
}


def test_every_route_declares_its_answers():
    answers = _answers()
    assert set(answers) == set(DECLARED)
    for route, declared in DECLARED.items():
        assert declared.items() <= answers[route].items(), route


@pytest.mark.parametrize("moment, text", [
    (datetime(2026, 11, 19, 9, 0, tzinfo=timezone.utc), "2026-11-19T09:00:00Z"),           # GMT
    (datetime(2026, 7, 19, 9, 0, tzinfo=timezone.utc), "2026-07-19T10:00:00+01:00"),       # BST
])
def test_times_are_london_time_with_their_offset(moment, text):
    from api.watchlist import house_of
    house = house_of({
        "dwelling_id": 1, "active": True, "reason": None, "check_every": commands.MIN_CHECK_EVERY,
        "hot_until": None, "added_via_listing_id": "1", "added_at": moment, "deactivated_at": None,
        "listings": [],
    })
    assert house.model_dump(mode="json")["added_at"] == text


def test_search_area_times_are_london_time():
    from api.search_areas import area_of
    summer = datetime(2026, 7, 19, 9, 0, tzinfo=timezone.utc)
    area = area_of({"name": "Reading", "area": "Reading", "region_id": 1114, "max_price": 400000, "min_bedrooms": 3,
                    "max_bedrooms": None, "property_types": ["terraced"], "enabled": True, "notify": True, "created_at": summer, "updated_at": summer})
    assert area.model_dump(mode="json")["created_at"] == "2026-07-19T10:00:00+01:00"


@pytest.mark.parametrize("value", [8, 0.6, "07:00", ["auction", "no onward chain"]])
def test_a_setting_value_keeps_its_type(value):
    setting = schemas.Setting(key="a.b", stored_in="app_settings", description="", default=value, value=value)
    assert setting.model_dump(mode="json")["value"] == value
    assert type(setting.value) is type(value)


@pytest.mark.parametrize("value", [True, None, {"a": 1}])
def test_a_setting_request_takes_no_other_type(value):
    with pytest.raises(ValueError):
        schemas.SettingIn(value=value)
