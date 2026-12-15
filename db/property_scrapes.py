"""
Property Scrapes Management

Provides functions for tracking scrape history and detecting content changes.
Follows PostgreSQL best practices from pg-aiguide.
"""
import asyncpg
import hashlib
import json
from typing import Optional, List, Dict
from datetime import datetime


class PropertyScrapesManager:
    """Manager for property scrape history and deduplication"""

    def __init__(self, pool: asyncpg.Pool):
        self.pool = pool

    @staticmethod
    def compute_hash(content: dict) -> str:
        """
        Compute SHA-256 hash of property content for deduplication

        Args:
            content: Dictionary containing property data

        Returns:
            Hex string of SHA-256 hash
        """
        # Sort keys for consistent hashing
        content_json = json.dumps(content, sort_keys=True)
        return hashlib.sha256(content_json.encode()).hexdigest()

    async def record_scrape(
        self,
        listing_id: str,
        content: Optional[dict] = None,
        scrape_status: str = 'success',
        error_message: Optional[str] = None
    ) -> int:
        """
        Record a scrape attempt

        Args:
            listing_id: Rightmove property ID
            content: Dictionary of scraped content (for hash computation)
            scrape_status: 'success', 'partial', or 'failed'
            error_message: Error message if scrape failed

        Returns:
            Scrape ID (auto-generated)
        """
        scrape_hash = self.compute_hash(content) if content else None

        async with self.pool.acquire() as conn:
            scrape_id = await conn.fetchval("""
                INSERT INTO listing_scrapes (
                    listing_id, scrape_hash, scrape_status, error_message
                )
                VALUES ($1, $2, $3, $4)
                RETURNING id
            """, listing_id, scrape_hash, scrape_status, error_message)

            return scrape_id

    async def get_scrape_history(
        self,
        listing_id: str,
        limit: int = 100
    ) -> List[Dict]:
        """
        Get scrape history for a property

        Args:
            listing_id: Rightmove property ID
            limit: Maximum number of scrapes to return

        Returns:
            List of scrape records
        """
        async with self.pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT id, listing_id, scrape_hash, scraped_at, scrape_status, error_message
                FROM listing_scrapes
                WHERE listing_id = $1
                ORDER BY scraped_at DESC
                LIMIT $2
            """, listing_id, limit)

            return [dict(row) for row in rows]

    async def get_latest_scrape(self, listing_id: str) -> Optional[Dict]:
        """
        Get the most recent scrape for a property

        Args:
            listing_id: Rightmove property ID

        Returns:
            Scrape record or None if never scraped
        """
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow("""
                SELECT id, listing_id, scrape_hash, scraped_at, scrape_status, error_message
                FROM listing_scrapes
                WHERE listing_id = $1
                ORDER BY scraped_at DESC
                LIMIT 1
            """, listing_id)

            return dict(row) if row else None

    async def has_content_changed(
        self,
        listing_id: str,
        new_content: dict
    ) -> bool:
        """
        Check if content has changed since last successful scrape

        Args:
            listing_id: Rightmove property ID
            new_content: New scraped content

        Returns:
            True if content changed or never scraped, False if unchanged
        """
        new_hash = self.compute_hash(new_content)

        async with self.pool.acquire() as conn:
            previous_hash = await conn.fetchval("""
                SELECT scrape_hash
                FROM listing_scrapes
                WHERE listing_id = $1
                AND scrape_status = 'success'
                AND scrape_hash IS NOT NULL
                ORDER BY scraped_at DESC
                LIMIT 1
            """, listing_id)

            if previous_hash is None:
                # Never scraped successfully before
                return True

            return new_hash != previous_hash

    async def get_properties_with_changes(
        self,
        since: Optional[datetime] = None,
        limit: int = 100
    ) -> List[Dict]:
        """
        Find properties where content changed between scrapes

        Args:
            since: Only consider scrapes after this timestamp
            limit: Maximum number of properties to return

        Returns:
            List of dicts with listing_id, latest_scrape, previous_scrape, hash_changed
        """
        # Inside latest_scrapes, where listing_scrapes has no alias: an
        # "ls." here failed every call with a since date.
        since_clause = "AND scraped_at >= $1" if since else ""
        params = [since, limit] if since else [limit]

        async with self.pool.acquire() as conn:
            rows = await conn.fetch(f"""
                WITH latest_scrapes AS (
                    SELECT DISTINCT ON (listing_id)
                        listing_id,
                        scrape_hash,
                        scraped_at
                    FROM listing_scrapes
                    WHERE scrape_status = 'success'
                    {since_clause}
                    ORDER BY listing_id, scraped_at DESC
                ),
                previous_scrapes AS (
                    SELECT DISTINCT ON (ps.listing_id)
                        ps.listing_id,
                        ps.scrape_hash,
                        ps.scraped_at
                    FROM listing_scrapes ps
                    INNER JOIN latest_scrapes ls ON ps.listing_id = ls.listing_id
                    WHERE ps.scraped_at < ls.scraped_at
                    AND ps.scrape_status = 'success'
                    ORDER BY ps.listing_id, ps.scraped_at DESC
                )
                SELECT
                    ls.listing_id,
                    ls.scraped_at as latest_scrape,
                    ps.scraped_at as previous_scrape,
                    (ls.scrape_hash != ps.scrape_hash OR ps.scrape_hash IS NULL) as hash_changed
                FROM latest_scrapes ls
                LEFT JOIN previous_scrapes ps ON ls.listing_id = ps.listing_id
                WHERE ls.scrape_hash != ps.scrape_hash OR ps.scrape_hash IS NULL
                ORDER BY ls.scraped_at DESC
                LIMIT ${len(params)}
            """, *params)

            return [dict(row) for row in rows]

    async def get_scrape_stats(
        self,
        since: Optional[datetime] = None
    ) -> Dict:
        """
        Get statistics about scrapes

        Args:
            since: Only consider scrapes after this timestamp

        Returns:
            Dictionary with scrape statistics
        """
        since_clause = "WHERE scraped_at >= $1" if since else ""
        params = [since] if since else []

        async with self.pool.acquire() as conn:
            stats = await conn.fetchrow(f"""
                SELECT
                    COUNT(*) as total_scrapes,
                    COUNT(DISTINCT listing_id) as unique_properties,
                    COUNT(*) FILTER (WHERE scrape_status = 'success') as successful_scrapes,
                    COUNT(*) FILTER (WHERE scrape_status = 'failed') as failed_scrapes,
                    COUNT(*) FILTER (WHERE scrape_status = 'partial') as partial_scrapes,
                    COUNT(DISTINCT scrape_hash) FILTER (WHERE scrape_hash IS NOT NULL) as unique_hashes,
                    MIN(scraped_at) as first_scrape,
                    MAX(scraped_at) as latest_scrape
                FROM listing_scrapes
                {since_clause}
            """, *params)

            return dict(stats)

    async def get_failed_scrapes(
        self,
        since: Optional[datetime] = None,
        limit: int = 100
    ) -> List[Dict]:
        """
        Get recent failed scrapes for analysis

        Args:
            since: Only consider scrapes after this timestamp
            limit: Maximum number of records to return

        Returns:
            List of failed scrape records
        """
        since_clause = "AND scraped_at >= $1" if since else ""
        params = [since, limit] if since else [limit]

        async with self.pool.acquire() as conn:
            rows = await conn.fetch(f"""
                SELECT
                    id,
                    listing_id,
                    scraped_at,
                    error_message
                FROM listing_scrapes
                WHERE scrape_status = 'failed'
                {since_clause}
                ORDER BY scraped_at DESC
                LIMIT ${len(params)}
            """, *params)

            return [dict(row) for row in rows]

    async def find_duplicate_content(self, limit: int = 100) -> List[Dict]:
        """
        Find properties with identical content (same hash)

        Useful for detecting duplicate listings or data issues.

        Args:
            limit: Maximum number of hash groups to return

        Returns:
            List of dicts with scrape_hash, listing_ids, scrape_count
        """
        async with self.pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT
                    scrape_hash,
                    array_agg(DISTINCT listing_id) as listing_ids,
                    COUNT(*) as scrape_count,
                    COUNT(DISTINCT listing_id) as property_count
                FROM listing_scrapes
                WHERE scrape_hash IS NOT NULL
                GROUP BY scrape_hash
                HAVING COUNT(DISTINCT listing_id) > 1
                ORDER BY property_count DESC, scrape_count DESC
                LIMIT $1
            """, limit)

            return [dict(row) for row in rows]

    async def get_scrape_frequency(
        self,
        listing_id: str
    ) -> Optional[Dict]:
        """
        Calculate scrape frequency for a property

        Args:
            listing_id: Rightmove property ID

        Returns:
            Dict with scrape_count, first_scrape, latest_scrape, avg_interval_hours
        """
        async with self.pool.acquire() as conn:
            stats = await conn.fetchrow("""
                WITH scrape_intervals AS (
                    SELECT
                        scraped_at,
                        LAG(scraped_at) OVER (ORDER BY scraped_at) as prev_scraped_at
                    FROM listing_scrapes
                    WHERE listing_id = $1
                    ORDER BY scraped_at
                )
                SELECT
                    (SELECT COUNT(*) FROM listing_scrapes WHERE listing_id = $1) as scrape_count,
                    (SELECT MIN(scraped_at) FROM listing_scrapes WHERE listing_id = $1) as first_scrape,
                    (SELECT MAX(scraped_at) FROM listing_scrapes WHERE listing_id = $1) as latest_scrape,
                    AVG(EXTRACT(EPOCH FROM (scraped_at - prev_scraped_at)) / 3600) as avg_interval_hours
                FROM scrape_intervals
                WHERE prev_scraped_at IS NOT NULL
            """, listing_id)

            return dict(stats) if stats else None

    async def cleanup_old_scrapes(
        self,
        older_than_days: int = 90,
        keep_latest_per_property: int = 5
    ) -> int:
        """
        Clean up old scrape records while keeping recent history

        Args:
            older_than_days: Delete scrapes older than this many days
            keep_latest_per_property: Keep at least this many recent scrapes per property

        Returns:
            Number of records deleted
        """
        async with self.pool.acquire() as conn:
            result = await conn.execute("""
                DELETE FROM listing_scrapes
                WHERE id IN (
                    SELECT id
                    FROM (
                        SELECT
                            id,
                            listing_id,
                            scraped_at,
                            ROW_NUMBER() OVER (
                                PARTITION BY listing_id
                                ORDER BY scraped_at DESC
                            ) as row_num
                        FROM listing_scrapes
                    ) ranked
                    WHERE scraped_at < now() - make_interval(days => $1)
                    AND row_num > $2
                )
            """, older_than_days, keep_latest_per_property)

            # Parse result string like "DELETE 42" to get count
            deleted_count = int(result.split()[-1]) if result.split() else 0
            return deleted_count

    async def get_scrape_timeline(
        self,
        listing_id: str
    ) -> List[Dict]:
        """
        Get timeline showing content changes for a property

        Args:
            listing_id: Rightmove property ID

        Returns:
            List of scrapes with content_changed flag
        """
        async with self.pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT
                    id,
                    listing_id,
                    scrape_hash,
                    scraped_at,
                    scrape_status,
                    scrape_hash != LAG(scrape_hash) OVER (ORDER BY scraped_at) as content_changed
                FROM listing_scrapes
                WHERE listing_id = $1
                ORDER BY scraped_at ASC
            """, listing_id)

            return [dict(row) for row in rows]
