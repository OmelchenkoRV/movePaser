"""
Sent Notifications Management

Provides functions for tracking sent notifications and preventing duplicates.
Follows PostgreSQL best practices from pg-aiguide.
"""
import asyncpg
import json
import uuid
from typing import Optional, List, Dict
from datetime import datetime, timedelta


class SentNotificationsManager:
    """Manager for notification tracking and deduplication"""

    def __init__(self, pool: asyncpg.Pool):
        self.pool = pool

    async def was_sent(
        self,
        user_id: int,
        property_id: str,
        template: str
    ) -> bool:
        """
        Check if notification was already sent (deduplication)

        Args:
            user_id: User ID
            property_id: Property ID
            template: Notification template/type

        Returns:
            True if notification was already sent, False otherwise
        """
        async with self.pool.acquire() as conn:
            exists = await conn.fetchval("""
                SELECT EXISTS(
                    SELECT 1 FROM sent_notifications
                    WHERE user_id = $1
                    AND property_id = $2
                    AND template = $3
                )
            """, user_id, property_id, template)

            return exists

    async def mark_sent(
        self,
        user_id: int,
        property_id: str,
        template: str,
        trigger_event_id: Optional[uuid.UUID] = None,
        delivery_status: str = 'sent',
        delivery_metadata: Optional[dict] = None,
        content: Optional[dict] = None
    ) -> bool:
        """
        Mark notification as sent

        Args:
            user_id: User ID
            property_id: Property ID
            template: Notification template/type
            trigger_event_id: Event that triggered this notification
            delivery_status: 'sent', 'delivered', 'failed', 'bounced'
            delivery_metadata: Delivery metadata (email ID, push ID, etc.)
            content: Notification content snapshot

        Returns:
            True if inserted (first time), False if already existed (duplicate)
        """
        # Convert dicts to JSON strings for asyncpg
        metadata_json = json.dumps(delivery_metadata) if delivery_metadata else None
        content_json = json.dumps(content) if content else None

        async with self.pool.acquire() as conn:
            try:
                await conn.execute("""
                    INSERT INTO sent_notifications (
                        user_id, property_id, template, trigger_event_id,
                        delivery_status, delivery_metadata, content
                    )
                    VALUES ($1, $2, $3, $4, $5, $6, $7)
                """, user_id, property_id, template, trigger_event_id,
                     delivery_status, metadata_json, content_json)
                return True  # First time
            except asyncpg.UniqueViolationError:
                return False  # Already sent (duplicate)

    async def mark_sent_safe(
        self,
        user_id: int,
        property_id: str,
        template: str,
        **kwargs
    ) -> bool:
        """
        Mark notification as sent, ignoring duplicates (ON CONFLICT DO NOTHING)

        Args:
            user_id: User ID
            property_id: Property ID
            template: Notification template/type
            **kwargs: Additional arguments

        Returns:
            True if inserted, False if already existed
        """
        # Convert dicts to JSON strings for asyncpg
        metadata_json = json.dumps(kwargs.get('delivery_metadata')) if kwargs.get('delivery_metadata') else None
        content_json = json.dumps(kwargs.get('content')) if kwargs.get('content') else None

        async with self.pool.acquire() as conn:
            result = await conn.execute("""
                INSERT INTO sent_notifications (
                    user_id, property_id, template, trigger_event_id,
                    delivery_status, delivery_metadata, content
                )
                VALUES ($1, $2, $3, $4, $5, $6, $7)
                ON CONFLICT (user_id, property_id, template) DO NOTHING
            """, user_id, property_id, template,
                 kwargs.get('trigger_event_id'),
                 kwargs.get('delivery_status', 'sent'),
                 metadata_json, content_json)

            # Parse result like "INSERT 0 1" or "INSERT 0 0"
            inserted = result.split()[-1] == '1' if result else False
            return inserted

    async def get_user_notifications(
        self,
        user_id: int,
        limit: int = 100,
        template: Optional[str] = None
    ) -> List[Dict]:
        """
        Get notification history for a user

        Args:
            user_id: User ID
            limit: Maximum number of notifications to return
            template: Filter by template type

        Returns:
            List of notification records
        """
        template_clause = "AND template = $3" if template else ""
        params = [user_id, limit, template] if template else [user_id, limit]

        async with self.pool.acquire() as conn:
            rows = await conn.fetch(f"""
                SELECT
                    user_id, property_id, template, trigger_event_id,
                    sent_at, delivery_status, delivery_metadata, content
                FROM sent_notifications
                WHERE user_id = $1
                {template_clause}
                ORDER BY sent_at DESC
                LIMIT $2
            """, *params)

            return [dict(row) for row in rows]

    async def get_property_notifications(
        self,
        property_id: str,
        limit: int = 100
    ) -> List[Dict]:
        """
        Get all notifications sent about a property

        Args:
            property_id: Property ID
            limit: Maximum number of notifications to return

        Returns:
            List of notification records
        """
        async with self.pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT
                    user_id, property_id, template, trigger_event_id,
                    sent_at, delivery_status
                FROM sent_notifications
                WHERE property_id = $1
                ORDER BY sent_at DESC
                LIMIT $2
            """, property_id, limit)

            return [dict(row) for row in rows]

    async def get_unnotified_users(
        self,
        property_id: str,
        template: str,
        is_active: bool = True
    ) -> List[Dict]:
        """
        Find users who haven't been notified about a property

        Args:
            property_id: Property ID
            template: Notification template/type
            is_active: Only return active users

        Returns:
            List of user records (id, email, name)
        """
        active_clause = "AND u.is_active = true" if is_active else ""

        async with self.pool.acquire() as conn:
            rows = await conn.fetch(f"""
                SELECT u.id, u.email, u.name
                FROM users u
                WHERE TRUE {active_clause}
                AND NOT EXISTS (
                    SELECT 1 FROM sent_notifications sn
                    WHERE sn.user_id = u.id
                    AND sn.property_id = $1
                    AND sn.template = $2
                )
                ORDER BY u.id
            """, property_id, template)

            return [dict(row) for row in rows]

    async def get_stats(
        self,
        since: Optional[datetime] = None
    ) -> Dict:
        """
        Get notification statistics

        Args:
            since: Only consider notifications after this timestamp

        Returns:
            Dictionary with statistics
        """
        since_clause = "WHERE sent_at >= $1" if since else ""
        params = [since] if since else []

        async with self.pool.acquire() as conn:
            stats = await conn.fetchrow(f"""
                SELECT
                    COUNT(*) as total_notifications,
                    COUNT(DISTINCT user_id) as unique_users,
                    COUNT(DISTINCT property_id) as unique_properties,
                    COUNT(DISTINCT template) as unique_templates,
                    COUNT(*) FILTER (WHERE delivery_status = 'sent') as sent,
                    COUNT(*) FILTER (WHERE delivery_status = 'delivered') as delivered,
                    COUNT(*) FILTER (WHERE delivery_status = 'failed') as failed,
                    COUNT(*) FILTER (WHERE delivery_status = 'bounced') as bounced,
                    MIN(sent_at) as first_notification,
                    MAX(sent_at) as latest_notification
                FROM sent_notifications
                {since_clause}
            """, *params)

            return dict(stats)

    async def get_stats_by_template(
        self,
        since: Optional[datetime] = None,
        limit: int = 50
    ) -> List[Dict]:
        """
        Get statistics grouped by notification template

        Args:
            since: Only consider notifications after this timestamp
            limit: Maximum number of templates to return

        Returns:
            List of dicts with per-template statistics
        """
        since_clause = "WHERE sent_at >= $1" if since else ""
        params = [since, limit] if since else [limit]

        async with self.pool.acquire() as conn:
            rows = await conn.fetch(f"""
                SELECT
                    template,
                    COUNT(*) as total_sent,
                    COUNT(DISTINCT user_id) as unique_users,
                    COUNT(DISTINCT property_id) as unique_properties,
                    COUNT(*) FILTER (WHERE delivery_status = 'delivered') as delivered,
                    COUNT(*) FILTER (WHERE delivery_status = 'failed') as failed,
                    MIN(sent_at) as first_sent,
                    MAX(sent_at) as latest_sent
                FROM sent_notifications
                {since_clause}
                GROUP BY template
                ORDER BY total_sent DESC
                LIMIT ${len(params)}
            """, *params)

            return [dict(row) for row in rows]

    async def get_failed_notifications(
        self,
        since: Optional[datetime] = None,
        limit: int = 100
    ) -> List[Dict]:
        """
        Get failed notifications for retry

        Args:
            since: Only return notifications after this timestamp
            limit: Maximum number of notifications to return

        Returns:
            List of failed notification records
        """
        since_clause = "AND sent_at >= $1" if since else ""
        params = [since, limit] if since else [limit]

        async with self.pool.acquire() as conn:
            rows = await conn.fetch(f"""
                SELECT
                    user_id, property_id, template, sent_at,
                    delivery_metadata, content
                FROM sent_notifications
                WHERE delivery_status = 'failed'
                {since_clause}
                ORDER BY sent_at DESC
                LIMIT ${len(params)}
            """, *params)

            return [dict(row) for row in rows]

    async def update_delivery_status(
        self,
        user_id: int,
        property_id: str,
        template: str,
        delivery_status: str,
        delivery_metadata: Optional[dict] = None
    ) -> bool:
        """
        Update delivery status of a notification

        Args:
            user_id: User ID
            property_id: Property ID
            template: Notification template/type
            delivery_status: New status ('sent', 'delivered', 'failed', 'bounced')
            delivery_metadata: Updated delivery metadata

        Returns:
            True if updated, False if notification not found
        """
        metadata_json = json.dumps(delivery_metadata) if delivery_metadata else None

        async with self.pool.acquire() as conn:
            if delivery_metadata:
                result = await conn.execute("""
                    UPDATE sent_notifications
                    SET delivery_status = $4,
                        delivery_metadata = $5
                    WHERE user_id = $1
                    AND property_id = $2
                    AND template = $3
                """, user_id, property_id, template, delivery_status, metadata_json)
            else:
                result = await conn.execute("""
                    UPDATE sent_notifications
                    SET delivery_status = $4
                    WHERE user_id = $1
                    AND property_id = $2
                    AND template = $3
                """, user_id, property_id, template, delivery_status)

            return result == "UPDATE 1"

    async def cleanup_old_notifications(
        self,
        older_than_days: int = 90
    ) -> int:
        """
        Clean up old notification records (retention policy)

        Args:
            older_than_days: Delete notifications older than this many days

        Returns:
            Number of records deleted
        """
        async with self.pool.acquire() as conn:
            result = await conn.execute("""
                DELETE FROM sent_notifications
                WHERE sent_at < now() - interval '%s days'
            """ % older_than_days)

            # Parse result string like "DELETE 42" to get count
            deleted_count = int(result.split()[-1]) if result.split() else 0
            return deleted_count

    async def get_notification_count_by_user(
        self,
        since: Optional[datetime] = None,
        limit: int = 50
    ) -> List[Dict]:
        """
        Get notification counts grouped by user

        Args:
            since: Only consider notifications after this timestamp
            limit: Maximum number of users to return

        Returns:
            List of dicts with user_id, email, notification_count
        """
        since_clause = "AND sn.sent_at >= $1" if since else ""
        params = [since, limit] if since else [limit]

        async with self.pool.acquire() as conn:
            rows = await conn.fetch(f"""
                SELECT
                    u.id as user_id,
                    u.email,
                    u.name,
                    COUNT(*) as notification_count,
                    COUNT(DISTINCT sn.property_id) as unique_properties,
                    COUNT(DISTINCT sn.template) as unique_templates
                FROM sent_notifications sn
                JOIN users u ON sn.user_id = u.id
                WHERE TRUE {since_clause}
                GROUP BY u.id, u.email, u.name
                ORDER BY notification_count DESC
                LIMIT ${len(params)}
            """, *params)

            return [dict(row) for row in rows]
