"""
Property State Management V2 - Crash-Safe Scraping
Supports two-phase scraping: URL discovery → Fast recheck with hash comparison
"""
import logging
import asyncpg
from typing import Optional, List, Dict


logger = logging.getLogger(__name__)


class PropertyStateManager:
    """Manages crash-safe scraping lifecycle with fast recheck support"""

    def __init__(self, pool: asyncpg.Pool):
        self.pool = pool

    # ========================================================================
    # PHASE 1: URL Discovery
    # ========================================================================

    async def insert_discovered_url(
        self,
        property_id: str,
        url: str
    ) -> bool:
        """
        Insert discovered property URL (Phase 1)
        Uses ON CONFLICT DO NOTHING for idempotency

        Args:
            property_id: Property ID
            url: Property URL

        Returns:
            True if inserted (new), False if already exists
        """
        async with self.pool.acquire() as conn:
            result = await conn.execute("""
                INSERT INTO property_state (property_id, url, scrape_status)
                VALUES ($1, $2, 'idle')
                ON CONFLICT (property_id) DO UPDATE
                    SET scrape_status = 'idle',
                        url = EXCLUDED.url
                    WHERE property_state.scrape_status = 'completed'
                      AND property_state.last_checked_at < now() - interval '24 hours'
            """, property_id, url)

            # Parse result like "INSERT 0 1" or "INSERT 0 0"
            inserted = result.split()[-1] == '1' if result else False
            return inserted

    async def insert_discovered_urls_batch(
        self,
        urls: List[tuple]
    ) -> int:
        """
        Batch insert discovered URLs for efficiency

        Args:
            urls: List of (property_id, url) tuples

        Returns:
            Number of new URLs inserted
        """
        if not urls:
            return 0

        async with self.pool.acquire() as conn:
            # Use COPY for maximum performance
            inserted = 0
            for property_id, url in urls:
                result = await conn.execute("""
                    INSERT INTO property_state (property_id, url, scrape_status)
                    VALUES ($1, $2, 'idle')
                    ON CONFLICT (property_id) DO UPDATE
                        SET scrape_status = 'idle',
                            url = EXCLUDED.url
                        WHERE property_state.scrape_status = 'completed'
                          AND property_state.last_checked_at < now() - interval '24 hours'
                """, property_id, url)
                if result.split()[-1] == '1':
                    inserted += 1

            return inserted

    async def insert_discovered_urls_batch_with_hash(
        self,
        cards: List[tuple]
    ) -> dict:
        """
        Batch insert/update discovered URLs using hash-based change detection.

        Replaces the 24h time-based cooldown with content-based comparison:
        - New property → insert as idle
        - Existing, hash changed → reset to idle (needs re-scrape)
        - Existing, hash same → leave as completed (skip)

        Implemented as a single INSERT ... ON CONFLICT statement: one
        round-trip for a whole batch instead of 1-2 per row. The
        ``xmax = 0`` Postgres idiom distinguishes a fresh insert from
        an ON-CONFLICT update so we can bucket the counts client-side;
        the ON CONFLICT WHERE clause restricts updates to the "completed
        and hash differs" case, so rows that are already idle/pending/
        failed (or completed with the same hash) are not touched and
        don't appear in RETURNING. Skipped count is therefore the
        difference between the input size and the returned rows.

        Args:
            cards: List of (property_id, url, scrape_hash) tuples

        Returns:
            Dict with counts: inserted (new), reset (hash changed), skipped (no change)
        """
        if not cards:
            return {'inserted': 0, 'reset': 0, 'skipped': 0}

        property_ids = [c[0] for c in cards]
        urls = [c[1] for c in cards]
        hashes = [c[2] for c in cards]

        async with self.pool.acquire() as conn:
            rows = await conn.fetch("""
                INSERT INTO property_state AS ps
                    (property_id, url, scrape_status, scrape_hash)
                SELECT property_id, url, 'idle', scrape_hash
                FROM unnest($1::text[], $2::text[], $3::text[])
                    AS t(property_id, url, scrape_hash)
                ON CONFLICT (property_id) DO UPDATE
                    SET url = EXCLUDED.url,
                        scrape_status = 'idle',
                        scrape_hash = EXCLUDED.scrape_hash,
                        retry_count = 0,
                        last_error = NULL
                    WHERE ps.scrape_status = 'completed'
                      AND ps.scrape_hash IS DISTINCT FROM EXCLUDED.scrape_hash
                RETURNING (xmax = 0) AS was_insert
            """, property_ids, urls, hashes)

        inserted = sum(1 for r in rows if r['was_insert'])
        reset = sum(1 for r in rows if not r['was_insert'])
        skipped = len(cards) - len(rows)

        return {'inserted': inserted, 'reset': reset, 'skipped': skipped}

    # ========================================================================
    # PHASE 2: Crash-Safe Scraping Lifecycle
    # ========================================================================

    async def claim_property(
        self,
        property_id: str
    ) -> Optional[Dict]:
        """
        Atomically claim a property for scraping (crash-safe)

        This ensures only ONE worker scrapes a property at a time.
        If property is already pending, returns None.

        Args:
            property_id: Property ID to claim

        Returns:
            Property record if claimed, None if already in progress
        """
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow("""
                UPDATE property_state
                SET scrape_status = 'pending',
                    last_checked_at = now()
                WHERE property_id = $1
                  AND scrape_status IN ('idle', 'failed')
                RETURNING *
            """, property_id)

            return dict(row) if row else None

    async def mark_completed(
        self,
        property_id: str,
        scrape_hash: Optional[str] = None
    ) -> bool:
        """
        Mark property scrape as completed.

        Guarded transition: only fires when the row is currently
        'pending'. This prevents a delayed worker from clobbering a row
        that recover_crashed_scrapes() already moved to 'failed' (or
        that a manual reset moved back to 'idle'). When the guard
        rejects the write the call is a no-op and returns False; the
        skip is logged so it's visible in Grafana.

        Returns:
            True if the row was updated, False if the guard rejected.
        """
        async with self.pool.acquire() as conn:
            result = await conn.execute("""
                UPDATE property_state
                SET scrape_status = 'completed',
                    retry_count = 0,
                    last_error = NULL,
                    scrape_hash = $2
                WHERE property_id = $1
                  AND scrape_status = 'pending'
            """, property_id, scrape_hash)

            updated = result == "UPDATE 1"
            if not updated:
                logger.warning(
                    "mark_completed skipped: row not in 'pending' state",
                    extra={"property_id": property_id, "result": result},
                )
            return updated

    async def mark_failed(
        self,
        property_id: str,
        error_message: str
    ) -> bool:
        """
        Mark property scrape as failed (increments retry count).

        Guarded transition: only fires from 'pending'. See
        mark_completed for the rationale.

        Returns:
            True if the row was updated, False if the guard rejected.
        """
        async with self.pool.acquire() as conn:
            result = await conn.execute("""
                UPDATE property_state
                SET scrape_status = 'failed',
                    retry_count = retry_count + 1,
                    last_error = $2
                WHERE property_id = $1
                  AND scrape_status = 'pending'
            """, property_id, error_message)

            updated = result == "UPDATE 1"
            if not updated:
                logger.warning(
                    "mark_failed skipped: row not in 'pending' state",
                    extra={"property_id": property_id, "result": result},
                )
            return updated

    # ========================================================================
    # Query Methods
    # ========================================================================

    async def get_properties_to_recheck(
        self,
        limit: int = 50,
        max_retries: int = 5
    ) -> List[Dict]:
        """
        Get properties that need rechecking (Phase 2)
        Returns idle/failed properties that haven't exceeded retry limit

        Args:
            limit: Maximum number of properties to return
            max_retries: Skip properties with retry_count >= this value

        Returns:
            List of property records (property_id, url, retry_count, etc.)
        """
        async with self.pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT property_id, url, scrape_status, retry_count,
                       last_checked_at, last_error, scrape_hash
                FROM property_state
                WHERE scrape_status IN ('idle', 'failed')
                  AND retry_count < $2
                ORDER BY last_checked_at NULLS FIRST, retry_count ASC
                LIMIT $1
            """, limit, max_retries)

            return [dict(row) for row in rows]

    async def get_property_state(
        self,
        property_id: str
    ) -> Optional[Dict]:
        """
        Get current state of a property

        Args:
            property_id: Property ID

        Returns:
            Property state record or None if not found
        """
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow("""
                SELECT *
                FROM property_state
                WHERE property_id = $1
            """, property_id)

            return dict(row) if row else None

    # ========================================================================
    # Crash Recovery
    # ========================================================================

    async def recover_crashed_scrapes(
        self,
        timeout_minutes: int = 30
    ) -> int:
        """
        Crash recovery: Mark stuck 'pending' scrapes as failed

        Call this on startup or periodically to recover from:
        - Container kills
        - Playwright crashes
        - Worker crashes

        Args:
            timeout_minutes: Consider scrape crashed after this many minutes

        Returns:
            Number of scrapes recovered
        """
        async with self.pool.acquire() as conn:
            result = await conn.execute("""
                UPDATE property_state
                SET scrape_status = 'failed',
                    last_error = 'Scrape timeout or crash (auto-recovered)'
                WHERE scrape_status = 'pending'
                  AND last_checked_at < now() - make_interval(mins => $1)
            """, timeout_minutes)

            # Parse result string like "UPDATE 42"
            recovered = int(result.split()[-1]) if result.split() else 0
            return recovered

    # ========================================================================
    # Statistics and Monitoring
    # ========================================================================

    async def get_stats(self) -> Dict:
        """
        Get scraping statistics

        Returns:
            Dictionary with statistics
        """
        async with self.pool.acquire() as conn:
            stats = await conn.fetchrow("""
                SELECT
                    COUNT(*) as total_properties,
                    COUNT(*) FILTER (WHERE scrape_status = 'idle') as idle,
                    COUNT(*) FILTER (WHERE scrape_status = 'pending') as pending,
                    COUNT(*) FILTER (WHERE scrape_status = 'completed') as completed,
                    COUNT(*) FILTER (WHERE scrape_status = 'failed') as failed,
                    COUNT(*) FILTER (WHERE retry_count >= 5) as max_retries_exceeded,
                    AVG(retry_count)::NUMERIC(10,2) as avg_retry_count,
                    MAX(last_checked_at) as last_activity,
                    COUNT(*) FILTER (WHERE last_checked_at > now() - interval '1 hour') as checked_last_hour,
                    COUNT(*) FILTER (WHERE scrape_hash IS NOT NULL) as with_hash
                FROM property_state
            """)

            return dict(stats)

    async def get_failed_properties(
        self,
        limit: int = 100
    ) -> List[Dict]:
        """
        Get failed properties for debugging

        Args:
            limit: Maximum number to return

        Returns:
            List of failed property records
        """
        async with self.pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT property_id, url, retry_count, last_checked_at, last_error
                FROM property_state
                WHERE scrape_status = 'failed'
                ORDER BY retry_count DESC, last_checked_at DESC
                LIMIT $1
            """, limit)

            return [dict(row) for row in rows]

    async def get_stuck_pending(
        self,
        minutes: int = 30
    ) -> List[Dict]:
        """
        Get scrapes stuck in 'pending' status (likely crashed)

        Args:
            minutes: Consider stuck if pending for this many minutes

        Returns:
            List of stuck scrape records
        """
        async with self.pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT property_id, url, last_checked_at,
                       EXTRACT(EPOCH FROM (now() - last_checked_at))/60 as minutes_stuck
                FROM property_state
                WHERE scrape_status = 'pending'
                  AND last_checked_at < now() - make_interval(mins => $1)
                ORDER BY last_checked_at ASC
            """, minutes)

            return [dict(row) for row in rows]

    # ========================================================================
    # Cleanup and Maintenance
    # ========================================================================

    async def reset_property(
        self,
        property_id: str
    ) -> bool:
        """
        Reset a property to idle state (for manual intervention)

        Args:
            property_id: Property ID

        Returns:
            True if reset
        """
        async with self.pool.acquire() as conn:
            result = await conn.execute("""
                UPDATE property_state
                SET scrape_status = 'idle',
                    retry_count = 0,
                    last_error = NULL
                WHERE property_id = $1
            """, property_id)

            return result == "UPDATE 1"

    async def reset_all_failed(
        self,
        max_retry_count: Optional[int] = None
    ) -> int:
        """
        Reset failed properties to idle (for bulk retry)

        Args:
            max_retry_count: Only reset if retry_count <= this value

        Returns:
            Number of properties reset
        """
        async with self.pool.acquire() as conn:
            if max_retry_count is not None:
                result = await conn.execute("""
                    UPDATE property_state
                    SET scrape_status = 'idle',
                        retry_count = 0,
                        last_error = NULL
                    WHERE scrape_status = 'failed'
                      AND retry_count <= $1
                """, max_retry_count)
            else:
                result = await conn.execute("""
                    UPDATE property_state
                    SET scrape_status = 'idle',
                        retry_count = 0,
                        last_error = NULL
                    WHERE scrape_status = 'failed'
                """)

            reset_count = int(result.split()[-1]) if result.split() else 0
            return reset_count

    async def delete_property(
        self,
        property_id: str
    ) -> bool:
        """
        Delete a property from tracking

        Args:
            property_id: Property ID

        Returns:
            True if deleted
        """
        async with self.pool.acquire() as conn:
            result = await conn.execute("""
                DELETE FROM property_state
                WHERE property_id = $1
            """, property_id)

            return result == "DELETE 1"
