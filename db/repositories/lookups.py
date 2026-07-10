"""
Named lookup tables: offer_types, property_types, statuses, tenure_types.

All four tables share the same shape - `(id SERIAL, name VARCHAR UNIQUE)` -
and the same race-safe get-or-create semantics, so one generic method
serves them all.
"""
import logging
from typing import Optional

import asyncpg

logger = logging.getLogger(__name__)

# Whitelist of tables eligible for get_or_create. Postgres won't
# accept a parameterised table name (DDL identifiers are not bindable),
# so the table goes into the SQL via f-string - the whitelist prevents
# SQL injection. Every entry MUST have a UNIQUE constraint on `name`.
_NAMED_LOOKUP_TABLES = frozenset({
    "offer_types",
    "property_types",
    "statuses",
    "tenure_types",
})


class LookupRepository:
    """Get-or-create access to the named lookup tables."""

    def __init__(self, pool: asyncpg.Pool):
        self.pool = pool

    async def get_or_create(
        self, table: str, name: Optional[str],
    ) -> Optional[int]:
        """Get the id for a named lookup row, creating it if missing.

        Generic backend for the four typed get_or_create_<X> methods.

        Race-safe: uses `INSERT ... ON CONFLICT (name) DO UPDATE SET
        name = EXCLUDED.name RETURNING id`. The previous shape (SELECT
        then INSERT) had a TOCTOU window where two concurrent callers
        could both fall through the SELECT and one would crash with
        UniqueViolationError. The ON CONFLICT idiom is one round-trip
        and never races - the `DO UPDATE` is a no-op that exists only
        to make RETURNING fire on the conflict path.

        Returns None when `name` is None or empty (mirrors prior
        behaviour - callers rely on this to skip the FK).
        """
        if not name:
            return None
        if table not in _NAMED_LOOKUP_TABLES:
            # Defence-in-depth: the table goes into SQL via f-string so
            # only whitelisted values are accepted. Reaching this branch
            # is always a programming error, never user input.
            raise ValueError(f"Unknown lookup table: {table!r}")

        async with self.pool.acquire() as conn:
            row_id, inserted = await conn.fetchrow(
                # The CASE in the SELECT tells the caller whether the row
                # was newly inserted (the OR conflict-update path doesn't
                # distinguish), so we can log once per genuinely new entry.
                f"""WITH ins AS (
                        INSERT INTO {table} (name) VALUES ($1)
                        ON CONFLICT (name) DO UPDATE
                            SET name = EXCLUDED.name
                        RETURNING id, (xmax = 0) AS inserted
                    )
                    SELECT id, inserted FROM ins""",
                name,
            )

        if inserted:
            # `name` is a reserved key on logging.LogRecord (it stores
            # the logger name), so the column is logged as `lookup_name`
            # in `extra` - any other name collides and the call raises
            # KeyError "Attempt to overwrite 'name' in LogRecord".
            logger.info(
                "Created new named lookup row",
                extra={"table": table, "lookup_name": name, "id": row_id},
            )
        return row_id

    async def get_or_create_offer_type(self, offer_type_name: str) -> Optional[int]:
        return await self.get_or_create("offer_types", offer_type_name)

    async def get_or_create_property_type(self, property_type_name: str) -> Optional[int]:
        return await self.get_or_create("property_types", property_type_name)

    async def get_or_create_status(self, status_name: str) -> Optional[int]:
        return await self.get_or_create("statuses", status_name)

    async def get_or_create_tenure_type(self, tenure_name: str) -> Optional[int]:
        return await self.get_or_create("tenure_types", tenure_name)
