"""
Processed Events Management

Provides functions for event deduplication and idempotent processing in distributed systems.
Follows PostgreSQL best practices from pg-aiguide.
"""
import asyncpg
import uuid
import json
import time
from typing import Optional, List, Dict, Any
from datetime import datetime, timedelta


class ProcessedEventsManager:
    """Manager for event processing deduplication and tracking"""

    def __init__(self, pool: asyncpg.Pool):
        self.pool = pool

    async def is_processed(self, event_id: uuid.UUID) -> bool:
        """
        Check if event was already processed (idempotency check)

        Args:
            event_id: UUID of the event

        Returns:
            True if event was already processed, False otherwise
        """
        async with self.pool.acquire() as conn:
            exists = await conn.fetchval(
                "SELECT EXISTS(SELECT 1 FROM processed_events WHERE event_id = $1)",
                event_id
            )
            return exists

    async def mark_processed(
        self,
        event_id: uuid.UUID,
        event_type: str,
        worker_name: str,
        event_payload: Optional[dict] = None,
        processing_status: str = 'success',
        duration_ms: Optional[int] = None,
        error_message: Optional[str] = None
    ) -> bool:
        """
        Mark an event as processed

        Args:
            event_id: Unique event identifier
            event_type: Type of event (e.g., 'property_scraped', 'price_updated')
            worker_name: Name of worker/service processing this event
            event_payload: Optional JSONB payload with event data
            processing_status: 'success', 'failed', or 'partial'
            duration_ms: Processing duration in milliseconds
            error_message: Error message if processing failed

        Returns:
            True if inserted (first time), False if already existed (duplicate)
        """
        # Convert dict to JSON string for asyncpg
        payload_json = json.dumps(event_payload) if event_payload else None

        async with self.pool.acquire() as conn:
            try:
                await conn.execute("""
                    INSERT INTO processed_events (
                        event_id, event_type, worker_name, event_payload,
                        processing_status, duration_ms, error_message
                    )
                    VALUES ($1, $2, $3, $4, $5, $6, $7)
                """, event_id, event_type, worker_name, payload_json,
                     processing_status, duration_ms, error_message)
                return True  # First time processing
            except asyncpg.UniqueViolationError:
                return False  # Already processed (duplicate)

    async def mark_processed_safe(
        self,
        event_id: uuid.UUID,
        event_type: str,
        worker_name: str,
        **kwargs
    ) -> bool:
        """
        Mark event as processed, ignoring duplicates (ON CONFLICT DO NOTHING)

        Args:
            event_id: Unique event identifier
            event_type: Type of event
            worker_name: Worker name
            **kwargs: Additional arguments passed to mark_processed

        Returns:
            True if inserted, False if already existed
        """
        # Convert dict to JSON string for asyncpg
        payload_json = json.dumps(kwargs.get('event_payload')) if kwargs.get('event_payload') else None

        async with self.pool.acquire() as conn:
            result = await conn.execute("""
                INSERT INTO processed_events (
                    event_id, event_type, worker_name, event_payload,
                    processing_status, duration_ms, error_message
                )
                VALUES ($1, $2, $3, $4, $5, $6, $7)
                ON CONFLICT (event_id) DO NOTHING
            """, event_id, event_type, worker_name, payload_json,
                 kwargs.get('processing_status', 'success'),
                 kwargs.get('duration_ms'),
                 kwargs.get('error_message'))

            # Parse result like "INSERT 0 1" or "INSERT 0 0"
            inserted = result.split()[-1] == '1' if result else False
            return inserted

    async def process_with_deduplication(
        self,
        event_id: uuid.UUID,
        event_type: str,
        worker_name: str,
        process_func,
        event_payload: Optional[dict] = None
    ) -> Dict[str, Any]:
        """
        Process event with automatic deduplication and timing

        This is a higher-level function that:
        1. Checks if event was already processed
        2. If not, calls process_func and tracks timing
        3. Marks event as processed
        4. Returns processing result

        Args:
            event_id: Unique event identifier
            event_type: Type of event
            worker_name: Worker name
            process_func: Async function to call for processing
            event_payload: Optional event data

        Returns:
            Dict with keys: already_processed, result, duration_ms, error
        """
        # Check if already processed
        if await self.is_processed(event_id):
            return {
                'already_processed': True,
                'result': None,
                'duration_ms': 0,
                'error': None
            }

        # Process event with timing
        start_time = time.time()
        error = None
        result = None
        status = 'success'

        try:
            result = await process_func()
        except Exception as e:
            error = str(e)
            status = 'failed'

        duration_ms = int((time.time() - start_time) * 1000)

        # Mark as processed
        await self.mark_processed_safe(
            event_id,
            event_type,
            worker_name,
            event_payload=event_payload,
            processing_status=status,
            duration_ms=duration_ms,
            error_message=error
        )

        return {
            'already_processed': False,
            'result': result,
            'duration_ms': duration_ms,
            'error': error
        }

    async def get_event(self, event_id: uuid.UUID) -> Optional[Dict]:
        """
        Get event processing record

        Args:
            event_id: UUID of the event

        Returns:
            Event record or None if not found
        """
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow("""
                SELECT
                    event_id, event_type, worker_name, processed_at,
                    event_payload, processing_status, duration_ms, error_message
                FROM processed_events
                WHERE event_id = $1
            """, event_id)

            if not row:
                return None

            return dict(row)

    async def get_events_by_type(
        self,
        event_type: str,
        limit: int = 100,
        since: Optional[datetime] = None
    ) -> List[Dict]:
        """
        Get events by type

        Args:
            event_type: Type of event to filter
            limit: Maximum number of events to return
            since: Only return events after this timestamp

        Returns:
            List of event records
        """
        since_clause = "AND processed_at >= $3" if since else ""
        params = [event_type, limit, since] if since else [event_type, limit]

        async with self.pool.acquire() as conn:
            rows = await conn.fetch(f"""
                SELECT
                    event_id, event_type, worker_name, processed_at,
                    event_payload, processing_status, duration_ms, error_message
                FROM processed_events
                WHERE event_type = $1
                {since_clause}
                ORDER BY processed_at DESC
                LIMIT $2
            """, *params)

            return [dict(row) for row in rows]

    async def get_events_by_worker(
        self,
        worker_name: str,
        limit: int = 100,
        since: Optional[datetime] = None
    ) -> List[Dict]:
        """
        Get events processed by a specific worker

        Args:
            worker_name: Name of worker to filter
            limit: Maximum number of events to return
            since: Only return events after this timestamp

        Returns:
            List of event records
        """
        since_clause = "AND processed_at >= $3" if since else ""
        params = [worker_name, limit, since] if since else [worker_name, limit]

        async with self.pool.acquire() as conn:
            rows = await conn.fetch(f"""
                SELECT
                    event_id, event_type, worker_name, processed_at,
                    event_payload, processing_status, duration_ms, error_message
                FROM processed_events
                WHERE worker_name = $1
                {since_clause}
                ORDER BY processed_at DESC
                LIMIT $2
            """, *params)

            return [dict(row) for row in rows]

    async def get_stats(
        self,
        since: Optional[datetime] = None
    ) -> Dict:
        """
        Get processing statistics

        Args:
            since: Only consider events after this timestamp

        Returns:
            Dictionary with statistics
        """
        since_clause = "WHERE processed_at >= $1" if since else ""
        params = [since] if since else []

        async with self.pool.acquire() as conn:
            stats = await conn.fetchrow(f"""
                SELECT
                    COUNT(*) as total_events,
                    COUNT(DISTINCT event_type) as unique_event_types,
                    COUNT(DISTINCT worker_name) as unique_workers,
                    COUNT(*) FILTER (WHERE processing_status = 'success') as successful,
                    COUNT(*) FILTER (WHERE processing_status = 'failed') as failed,
                    COUNT(*) FILTER (WHERE processing_status = 'partial') as partial,
                    AVG(duration_ms) as avg_duration_ms,
                    MIN(processed_at) as first_event,
                    MAX(processed_at) as latest_event
                FROM processed_events
                {since_clause}
            """, *params)

            return dict(stats)

    async def get_stats_by_type(
        self,
        since: Optional[datetime] = None,
        limit: int = 50
    ) -> List[Dict]:
        """
        Get statistics grouped by event type

        Args:
            since: Only consider events after this timestamp
            limit: Maximum number of event types to return

        Returns:
            List of dicts with per-type statistics
        """
        since_clause = "WHERE processed_at >= $1" if since else ""
        params = [since, limit] if since else [limit]

        async with self.pool.acquire() as conn:
            rows = await conn.fetch(f"""
                SELECT
                    event_type,
                    COUNT(*) as total_events,
                    COUNT(*) FILTER (WHERE processing_status = 'success') as successful,
                    COUNT(*) FILTER (WHERE processing_status = 'failed') as failed,
                    AVG(duration_ms) as avg_duration_ms,
                    MIN(processed_at) as first_event,
                    MAX(processed_at) as latest_event
                FROM processed_events
                {since_clause}
                GROUP BY event_type
                ORDER BY total_events DESC
                LIMIT ${len(params)}
            """, *params)

            return [dict(row) for row in rows]

    async def get_worker_activity(
        self,
        since: Optional[datetime] = None,
        limit: int = 50
    ) -> List[Dict]:
        """
        Get activity statistics grouped by worker

        Args:
            since: Only consider events after this timestamp
            limit: Maximum number of workers to return

        Returns:
            List of dicts with per-worker statistics
        """
        since_clause = "WHERE processed_at >= $1" if since else ""
        params = [since, limit] if since else [limit]

        async with self.pool.acquire() as conn:
            rows = await conn.fetch(f"""
                SELECT
                    worker_name,
                    COUNT(*) as events_processed,
                    COUNT(DISTINCT event_type) as event_types,
                    AVG(duration_ms) as avg_duration_ms,
                    MIN(processed_at) as first_event,
                    MAX(processed_at) as last_event
                FROM processed_events
                {since_clause}
                GROUP BY worker_name
                ORDER BY events_processed DESC
                LIMIT ${len(params)}
            """, *params)

            return [dict(row) for row in rows]

    async def find_duplicate_processing(
        self,
        since: Optional[datetime] = None,
        limit: int = 100
    ) -> List[Dict]:
        """
        Find events that were processed multiple times (duplicates)

        This shouldn't happen with proper idempotency, but useful for debugging.

        Args:
            since: Only consider events after this timestamp
            limit: Maximum number of duplicate groups to return

        Returns:
            List of dicts with event_id, workers, processing_times, count
        """
        since_clause = "AND processed_at >= $1" if since else ""
        params = [since, limit] if since else [limit]

        async with self.pool.acquire() as conn:
            rows = await conn.fetch(f"""
                SELECT
                    event_id,
                    event_type,
                    array_agg(worker_name) as workers,
                    array_agg(processed_at) as processing_times,
                    array_agg(processing_status) as statuses,
                    COUNT(*) as process_count
                FROM processed_events
                WHERE TRUE {since_clause}
                GROUP BY event_id, event_type
                HAVING COUNT(*) > 1
                ORDER BY process_count DESC
                LIMIT ${len(params)}
            """, *params)

            return [dict(row) for row in rows]

    async def get_failed_events(
        self,
        since: Optional[datetime] = None,
        limit: int = 100
    ) -> List[Dict]:
        """
        Get failed event processing attempts

        Args:
            since: Only return events after this timestamp
            limit: Maximum number of failed events to return

        Returns:
            List of failed event records
        """
        since_clause = "AND processed_at >= $1" if since else ""
        params = [since, limit] if since else [limit]

        async with self.pool.acquire() as conn:
            rows = await conn.fetch(f"""
                SELECT
                    event_id, event_type, worker_name, processed_at,
                    duration_ms, error_message
                FROM processed_events
                WHERE processing_status = 'failed'
                {since_clause}
                ORDER BY processed_at DESC
                LIMIT ${len(params)}
            """, *params)

            return [dict(row) for row in rows]

    async def cleanup_old_events(
        self,
        older_than_days: int = 90
    ) -> int:
        """
        Clean up old processed events (retention policy)

        Args:
            older_than_days: Delete events older than this many days

        Returns:
            Number of records deleted
        """
        async with self.pool.acquire() as conn:
            result = await conn.execute("""
                DELETE FROM processed_events
                WHERE processed_at < now() - interval '%s days'
            """ % older_than_days)

            # Parse result string like "DELETE 42" to get count
            deleted_count = int(result.split()[-1]) if result.split() else 0
            return deleted_count
