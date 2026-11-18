"""
Agents: one row per Rightmove agent branch (FR-9.3).
"""
import logging
from typing import Optional

import asyncpg

logger = logging.getLogger(__name__)


class AgentRepository:
    """Get-or-create access to the agents table."""

    def __init__(self, pool: asyncpg.Pool):
        self.pool = pool

    async def get_or_create(self, branch_id: str, name: Optional[str] = None) -> int:
        """Return the agents.id for a branch, creating the row on first sight.

        The name is filled when it is first read and kept after that, so a
        page that shows no name never blanks a known one.
        """
        async with self.pool.acquire() as conn:
            agent_id, inserted = await conn.fetchrow(
                """INSERT INTO agents (rightmove_branch_id, name)
                   VALUES ($1, $2)
                   ON CONFLICT (rightmove_branch_id)
                   DO UPDATE SET name = COALESCE(agents.name, EXCLUDED.name)
                   RETURNING id, (xmax = 0) AS inserted""",
                branch_id,
                name,
            )
        if inserted:
            logger.info(
                "Created new agent",
                extra={"agent_id": agent_id, "branch_id": branch_id, "branch_name": name},
            )
        return agent_id
