"""
app_settings: one row per changed cross-cutting setting (FR-10.4). The
keys, rules and defaults are in db/app_settings.py.

load_app_settings() is what a run calls when it starts: the values it
uses, each the table's or the default. It never fails over a value: a
refused one is ignored with a warning (db/app_settings.resolve()). Before
Alembic 031 has run there is no table, and every default applies.

AppSettingsRepository is what the API writes through: set() checks the
value against the setting's rule first, so a refused value is never
stored, and reset() deletes the row, so the default applies again.
"""
import json
import logging
from typing import Any, Dict, Optional, Tuple, Union

import asyncpg

from db.app_settings import SETTINGS, AppSettings, Resolved, resolve

logger = logging.getLogger(__name__)

Executor = Union[asyncpg.Pool, asyncpg.Connection]


async def stored_rows(executor: Executor) -> Dict[str, Dict]:
    """The rows by key, each with its value decoded from JSON."""
    rows = await executor.fetch("SELECT key, value, description, updated_at FROM app_settings")
    return {r["key"]: {**dict(r), "value": json.loads(r["value"])} for r in rows}


async def read_app_settings(executor: Executor) -> Tuple[AppSettings, Dict[str, Resolved], Dict[str, Dict]]:
    """The values, each setting as resolved, and the rows."""
    try:
        rows = await stored_rows(executor)
    except asyncpg.UndefinedTableError:
        logger.warning("app_settings does not exist yet: every default applies")
        rows = {}
    values, resolved = resolve({key: row["value"] for key, row in rows.items()})
    return values, resolved, rows


async def load_app_settings(executor: Executor) -> AppSettings:
    """The values a run uses (FR-10.4). Takes a pool or a connection."""
    values, _, _ = await read_app_settings(executor)
    return values


class AppSettingsRepository:
    def __init__(self, pool: asyncpg.Pool):
        self.pool = pool

    async def read(self) -> Tuple[AppSettings, Dict[str, Resolved], Dict[str, Dict]]:
        return await read_app_settings(self.pool)

    async def set(self, key: str, value: Any) -> Dict:
        """Store a value; returns the row. KeyError for an unknown key,
        ValueError when the setting's rule refuses the value: then nothing
        is written. The value is stored as the rule reads it: flag phrases
        in lower case, a whole number without its .0."""
        setting = SETTINGS[key]
        value = setting.check(value)
        row = await self.pool.fetchrow(
            """INSERT INTO app_settings (key, value, description, updated_at)
               VALUES ($1, $2::jsonb, $3, now())
               ON CONFLICT (key) DO UPDATE
                  SET value = EXCLUDED.value, description = EXCLUDED.description, updated_at = now()
               RETURNING key, value, description, updated_at""",
            key, json.dumps(value), setting.description,
        )
        return {**dict(row), "value": json.loads(row["value"])}

    async def reset(self, key: str) -> Optional[Dict]:
        """Delete the row, so the default applies. Returns the deleted row,
        or None when there was none. KeyError for an unknown key."""
        SETTINGS[key]
        row = await self.pool.fetchrow(
            "DELETE FROM app_settings WHERE key = $1 RETURNING key, value, description, updated_at", key)
        return {**dict(row), "value": json.loads(row["value"])} if row else None
