"""
Settings routes (FR-10.6): the cross-cutting settings of app_settings
(FR-10.4, db/app_settings.py) and the watchlist schedule's task_payload
(FR-10.5, PAYLOAD_KEYS in workers/watchlist.py), in one list. Every route
needs the token (app.py).

    GET    /api/settings            every setting: its default, the value the next run uses, the stored one
    GET    /api/settings/{key}      one setting
    PUT    /api/settings/{key}      {"value": ...}   change one
    DELETE /api/settings/{key}      reset one to its default

A key is group.name: photo.white_canvas_share, or
watchlist_check.daily_request_cap for a key of the watchlist schedule's
payload. A change takes effect at the next run, with no restart: each run
reads app_settings when it starts, and the scheduler copies the payload
into each check it enqueues (one already queued keeps its payload).

A value is checked against the setting's rule before it is stored, and a
watchlist payload as a whole (active_from before active_until), so a
refused value changes nothing. It is stored as the rule reads it: flag
phrases in lower case, "7:00:00" as "07:00".

    200  updated, or reset
    404  no such setting
    422  a value the rule refuses (outcome invalid), or a malformed request
"""
import logging
from typing import Any, Dict, Optional, Union

from fastapi import APIRouter, Path, Request
from fastapi.responses import JSONResponse

from api.schemas import Malformed, Refused, Setting, SettingChanged, SettingIn, Settings
from db.app_settings import SETTINGS, Resolved, as_json
from db.repositories.app_settings import AppSettingsRepository, read_app_settings
from db.repositories.schedules import REMOVE, WATCHLIST_SCHEDULE, ScheduleRepository
from workers.watchlist import LONDON, PAYLOAD_KEYS, CheckSettings, PayloadKey

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/settings", tags=["settings"])

PAYLOAD_PREFIX = "watchlist_check."

KeyPath = Path(pattern=r"^[a-z][a-z_]*\.[a-z][a-z_]*$", max_length=80,
               description="photo.white_canvas_share, watchlist_check.daily_request_cap, ...")

_NOT_FOUND = {404: {"model": Refused, "description": "No such setting (outcome setting_not_found)"}}
_INVALID = {422: {"model": Union[Refused, Malformed],
                  "description": "A value the setting's rule refuses (outcome invalid) or a malformed request"}}


def app_setting(resolved: Resolved, row: Optional[Dict]) -> Setting:
    """A setting of app_settings, as the next run reads it."""
    s = resolved.setting
    return Setting(
        key=s.key, stored_in="app_settings", description=s.description, default=as_json(s.default),
        value=as_json(resolved.value), stored=resolved.stored if row else None, problem=resolved.problem,
        updated_at=row["updated_at"].astimezone(LONDON) if row else None,
    )


def payload_setting(name: str, entry: PayloadKey, payload: Dict[str, Any]) -> Setting:
    """A key of the watchlist schedule's payload. A stored value the check
    refuses makes the whole check fail, which problem says."""
    value, problem = entry.default, None
    if name in payload:
        try:
            value = entry.dump(entry.parse(payload[name]))
        except (TypeError, ValueError) as e:
            problem = f"{e}: every watchlist check fails until it is changed or reset"
    return Setting(
        key=PAYLOAD_PREFIX + name, stored_in="task_payload", description=entry.description,
        default=entry.default, value=value, stored=payload.get(name), problem=problem,
    )


async def _settings(pool) -> Dict[str, Setting]:
    _, resolved, rows = await read_app_settings(pool)
    result = {key: app_setting(r, rows.get(key)) for key, r in resolved.items()}
    payload = await ScheduleRepository(pool).payload(WATCHLIST_SCHEDULE)
    if payload is not None:
        result.update({PAYLOAD_PREFIX + name: payload_setting(name, entry, payload)
                       for name, entry in PAYLOAD_KEYS.items()})
    return result


def _refused(request: Request, outcome: str, detail: str, status: int) -> JSONResponse:
    request.state.result = outcome
    return JSONResponse(Refused(outcome=outcome, detail=detail).model_dump(), status_code=status)


def _not_found(request: Request, key: str) -> JSONResponse:
    return _refused(request, "setting_not_found", f"There is no setting {key}.", 404)


def _known(key: str) -> bool:
    if key.startswith(PAYLOAD_PREFIX):
        return key[len(PAYLOAD_PREFIX):] in PAYLOAD_KEYS
    return key in SETTINGS


@router.get("", response_model=Settings)
async def list_settings(request: Request):
    """Every setting with its default, the value the next run uses and the
    stored one."""
    return Settings(settings=list((await _settings(request.app.state.pool)).values()))


@router.get("/{key}", response_model=Setting, responses={
    **_NOT_FOUND, 422: {"model": Malformed, "description": "A key that is not group.name"}})
async def get_setting(request: Request, key: str = KeyPath):
    """One setting."""
    setting = (await _settings(request.app.state.pool)).get(key)
    return setting if setting is not None else _not_found(request, key)


async def _write(request: Request, key: str, value: Any, outcome: str):
    pool = request.app.state.pool
    if not _known(key):
        return _not_found(request, key)
    before = (await _settings(pool)).get(key)
    if key.startswith(PAYLOAD_PREFIX):
        name = key[len(PAYLOAD_PREFIX):]
        entry = PAYLOAD_KEYS[name]
        try:
            stored = REMOVE if value is REMOVE else entry.dump(entry.parse(value))
            payload = await ScheduleRepository(pool).change_payload(
                WATCHLIST_SCHEDULE, name, stored, CheckSettings.from_payload)
        except (TypeError, ValueError) as e:
            return _refused(request, "invalid", f"{key}: {e}", 422)
        if payload is None:
            return _refused(request, "setting_not_found", f"There is no {WATCHLIST_SCHEDULE} schedule.", 404)
    else:
        repo = AppSettingsRepository(pool)
        try:
            await (repo.reset(key) if value is REMOVE else repo.set(key, value))
        except ValueError as e:
            return _refused(request, "invalid", f"{key}: {e}", 422)
    after = (await _settings(pool))[key]
    logger.info("Setting %s", outcome, extra={"setting": key, "from": before.value if before else None,
                                              "to": after.value, "stored": after.stored})
    request.state.result = outcome
    return SettingChanged(outcome=outcome, setting=after)


@router.put("/{key}", response_model=SettingChanged, responses={**_NOT_FOUND, **_INVALID})
async def change_setting(request: Request, body: SettingIn, key: str = KeyPath):
    """Change a setting. The next run uses the new value."""
    return await _write(request, key, body.value, "updated")


@router.delete("/{key}", response_model=SettingChanged, responses={**_NOT_FOUND, **_INVALID})
async def reset_setting(request: Request, key: str = KeyPath):
    """Reset a setting to its default: delete its row, or remove its key
    from the payload. Refused for a payload key whose default would leave
    active_from no earlier than active_until."""
    return await _write(request, key, REMOVE, "reset")
