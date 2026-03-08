"""
Property State Management

Provides functions for tracking and querying scraping state for properties.
Follows PostgreSQL best practices from pg-aiguide.
"""
import asyncpg
from typing import Optional, List, Dict
from datetime import datetime, timedelta


class PropertyStateManager:
    """Manager for property scraping state tracking"""

    def __init__(self, pool: asyncpg.Pool):
        self.pool = pool

    async def get_state(self, property_id: str) -> Optional[Dict]:
        """Get current state for a property"""
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM property_state WHERE property_id = $1",
                property_id
            )
            return dict(row) if row else None

    async def create_or_update_state(
        self,
        property_id: str,
        status: str,
        last_error: Optional[str] = None
    ) -> None:
        """
        Create or update property state

        Args:
            property_id: Rightmove property ID
            status: Status value ('pending', 'success', 'failed', 'retrying', 'stale')
            last_error: Error message if status is 'failed' or 'retrying'
        """
        async with self.pool.acquire() as conn:
            await conn.execute("""
                INSERT INTO property_state (property_id, status, last_error)
                VALUES ($1, $2, $3)
                ON CONFLICT (property_id)
                DO UPDATE SET
                    status = EXCLUDED.status,
                    last_error = EXCLUDED.last_error,
                    updated_at = now()
            """, property_id, status, last_error)

    async def mark_success(self, property_id: str) -> None:
        """
        Mark property as successfully scraped

        Updates:
        - status = 'success'
        - last_scraped_at = now()
        - last_success_at = now()
        - retry_count = 0
        - next_retry_at = NULL
        - last_error = NULL
        """
        async with self.pool.acquire() as conn:
            await conn.execute("""
                INSERT INTO property_state (
                    property_id, status, last_scraped_at, last_success_at,
                    retry_count, next_retry_at, last_error
                )
                VALUES ($1, 'success', now(), now(), 0, NULL, NULL)
                ON CONFLICT (property_id)
                DO UPDATE SET
                    status = 'success',
                    last_scraped_at = now(),
                    last_success_at = now(),
                    retry_count = 0,
                    next_retry_at = NULL,
                    last_error = NULL
            """, property_id)

    async def mark_failed(
        self,
        property_id: str,
        error_message: str,
        max_retries: int = 5,
        base_delay_minutes: int = 5
    ) -> None:
        """
        Mark property scrape as failed and schedule retry with exponential backoff

        Args:
            property_id: Rightmove property ID
            error_message: Error message to store
            max_retries: Maximum number of retries before giving up
            base_delay_minutes: Base delay in minutes (doubled for each retry)

        Retry schedule example (base_delay_minutes=5):
        - Retry 1: 5 minutes
        - Retry 2: 10 minutes
        - Retry 3: 20 minutes
        - Retry 4: 40 minutes
        - Retry 5: 80 minutes
        """
        async with self.pool.acquire() as conn:
            # Get current retry count
            current_retry_count = await conn.fetchval(
                "SELECT retry_count FROM property_state WHERE property_id = $1",
                property_id
            ) or 0

            new_retry_count = current_retry_count + 1

            # Determine status based on retry count
            if new_retry_count >= max_retries:
                status = 'failed'
                next_retry_at = None  # Give up after max retries
            else:
                status = 'retrying'
                # Exponential backoff: base_delay * 2^retry_count
                delay_minutes = base_delay_minutes * (2 ** current_retry_count)
                next_retry_at = datetime.now() + timedelta(minutes=delay_minutes)

            await conn.execute("""
                INSERT INTO property_state (
                    property_id, status, last_scraped_at, retry_count,
                    next_retry_at, last_error
                )
                VALUES ($1, $2, now(), $3, $4, $5)
                ON CONFLICT (property_id)
                DO UPDATE SET
                    status = EXCLUDED.status,
                    last_scraped_at = now(),
                    retry_count = EXCLUDED.retry_count,
                    next_retry_at = EXCLUDED.next_retry_at,
                    last_error = EXCLUDED.last_error
            """, property_id, status, new_retry_count, next_retry_at, error_message)

    async def get_properties_to_scrape(
        self,
        limit: int = 100,
        include_stale: bool = False,
        stale_threshold_days: int = 7
    ) -> List[str]:
        """
        Get list of property IDs that need scraping

        Returns properties that are:
        1. pending (never scraped)
        2. retrying (failed but eligible for retry)
        3. stale (if include_stale=True, not scraped recently)

        Args:
            limit: Maximum number of properties to return
            include_stale: Include properties that haven't been scraped recently
            stale_threshold_days: Number of days before considering property stale

        Returns:
            List of property IDs to scrape
        """
        async with self.pool.acquire() as conn:
            if include_stale:
                # Include pending, retrying, and stale properties
                rows = await conn.fetch("""
                    SELECT property_id
                    FROM property_state
                    WHERE (
                        -- Pending or retrying with due retry time
                        (status IN ('pending', 'retrying')
                         AND (next_retry_at IS NULL OR next_retry_at <= now()))
                        OR
                        -- Successful but stale
                        (status = 'success'
                         AND last_scraped_at < now() - interval '%s days')
                    )
                    ORDER BY
                        CASE
                            WHEN status = 'pending' THEN 1
                            WHEN status = 'retrying' THEN 2
                            ELSE 3
                        END,
                        retry_count ASC,
                        last_scraped_at ASC NULLS FIRST
                    LIMIT $1
                """ % stale_threshold_days, limit)
            else:
                # Only pending and retrying
                rows = await conn.fetch("""
                    SELECT property_id
                    FROM property_state
                    WHERE status IN ('pending', 'retrying')
                    AND (next_retry_at IS NULL OR next_retry_at <= now())
                    ORDER BY retry_count ASC, last_scraped_at ASC NULLS FIRST
                    LIMIT $1
                """, limit)

            return [row['property_id'] for row in rows]

    async def get_failed_properties(self, limit: int = 100) -> List[Dict]:
        """
        Get properties that have failed permanently (exceeded max retries)

        Returns list of dicts with property_id, retry_count, last_error, last_scraped_at
        """
        async with self.pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT property_id, retry_count, last_error, last_scraped_at
                FROM property_state
                WHERE status = 'failed'
                ORDER BY last_scraped_at DESC
                LIMIT $1
            """, limit)
            return [dict(row) for row in rows]

    async def reset_failed_property(self, property_id: str) -> None:
        """Reset a failed property to pending state for manual retry"""
        async with self.pool.acquire() as conn:
            await conn.execute("""
                UPDATE property_state
                SET status = 'pending',
                    retry_count = 0,
                    next_retry_at = NULL,
                    last_error = NULL
                WHERE property_id = $1
            """, property_id)

    async def get_stats(self) -> Dict:
        """Get statistics about property scraping state"""
        async with self.pool.acquire() as conn:
            stats = await conn.fetchrow("""
                SELECT
                    COUNT(*) as total,
                    COUNT(*) FILTER (WHERE status = 'pending') as pending,
                    COUNT(*) FILTER (WHERE status = 'success') as success,
                    COUNT(*) FILTER (WHERE status = 'failed') as failed,
                    COUNT(*) FILTER (WHERE status = 'retrying') as retrying,
                    COUNT(*) FILTER (WHERE status = 'stale') as stale,
                    AVG(retry_count) FILTER (WHERE status = 'retrying') as avg_retry_count
                FROM property_state
            """)
            return dict(stats)

    async def bulk_create_pending(self, property_ids: List[str]) -> int:
        """
        Bulk create pending state for multiple properties

        Only creates records for properties that don't already have state.

        Args:
            property_ids: List of property IDs to initialize

        Returns:
            Number of new records created
        """
        async with self.pool.acquire() as conn:
            # Use INSERT ... ON CONFLICT DO NOTHING to only create new records
            result = await conn.execute("""
                INSERT INTO property_state (property_id, status)
                SELECT unnest($1::text[]), 'pending'
                ON CONFLICT (property_id) DO NOTHING
            """, property_ids)

            # Parse result string like "INSERT 0 42" to get count
            inserted_count = int(result.split()[-1]) if result else 0
            return inserted_count
