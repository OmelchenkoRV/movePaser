"""
Database operations for email/notification system

Repository pattern: isolates database logic from business logic.
Each repository handles a specific domain (properties, users, notifications).
"""
import json

import asyncpg
from typing import List
from datetime import datetime, timedelta

from db.repositories.relations import relations_for
from db.repositories.watchlist import WATCHED_LISTINGS_SQL
from .models import PropertySnapshot, EmailRecipient, ChangeType, order_for_email


class PropertyRepository:
    """Database operations for property queries"""

    def __init__(self, conn: asyncpg.Connection):
        self.conn = conn

    async def get_unsent_snapshots_for_user(
        self,
        user_id: int,
        lookback_hours: float = 24
    ) -> List[PropertySnapshot]:
        """
        Get property snapshots not yet notified to this user

        Includes:
        - New properties
        - Price changes
        - Status changes
        - Other updates

        Args:
            user_id: User ID to check notifications for
            lookback_hours: Look back N hours for snapshots

        Returns:
            List of PropertySnapshot objects
        """
        cutoff_time = datetime.now() - timedelta(hours=lookback_hours)

        rows = await self.conn.fetch("""
            SELECT
                p.id as snapshot_id,
                p.listing_id,
                'https://www.rightmove.co.uk/properties/' || p.listing_id as url,
                p.price,
                p.bedrooms,
                p.created_at,
                p.added_on,
                p.reduced_on,
                p.description,
                pt.name as property_type,
                ot.name as offer_type,
                st.name as status,
                a.display_address,

                -- Get previous snapshot to detect changes
                prev.price as previous_price,
                prev_st.name as previous_status,

                -- Detect change type
                CASE
                    WHEN prev.id IS NULL THEN 'new'
                    WHEN prev.price IS DISTINCT FROM p.price THEN 'price_change'
                    WHEN prev.status_id IS DISTINCT FROM p.status_id THEN 'status_change'
                    ELSE 'other_change'
                END as change_type
            FROM listing_snapshots p
            LEFT JOIN property_types pt ON p.property_type_id = pt.id
            LEFT JOIN offer_types ot ON p.offer_type_id = ot.id
            LEFT JOIN statuses st ON p.status_id = st.id
            LEFT JOIN addresses a ON p.address_id = a.id

            -- Get previous snapshot for this property
            LEFT JOIN LATERAL (
                SELECT id, price, status_id
                FROM listing_snapshots
                WHERE listing_id = p.listing_id
                  AND created_at < p.created_at
                ORDER BY created_at DESC
                LIMIT 1
            ) prev ON true
            LEFT JOIN statuses prev_st ON prev.status_id = prev_st.id

            -- Check if user was already notified
            LEFT JOIN user_notifications un
              ON un.listing_snapshot_id = p.id
              AND un.user_id = $1

            WHERE un.user_id IS NULL  -- Not yet notified
              AND p.created_at >= $2
              -- Suppress expected OFF THE MARKET notifications: once the
              -- user has received a SOLD STC / UNDER OFFER / LET AGREED /
              -- RESERVED badge for a property, the subsequent OFF THE
              -- MARKET snapshot is the expected end of that lifecycle,
              -- not new information. An available -> OFF THE MARKET
              -- transition (no prior inactive badge) still notifies,
              -- because that's the agent withdrawing a listing without
              -- a sale - genuinely useful.
              AND NOT (
                  UPPER(COALESCE(st.name, '')) = 'OFF THE MARKET'
                  AND prev_st.name IS NOT NULL
                  AND UPPER(prev_st.name) IN (
                      'SOLD STC', 'SSTC', 'SOLD',
                      'UNDER OFFER',
                      'LET AGREED',
                      'RESERVED'
                  )
              )
            ORDER BY p.created_at DESC
        """, user_id, cutoff_time)

        # Convert rows to PropertySnapshot objects
        snapshots = []
        for row in rows:
            row_dict = dict(row)
            # Convert change_type string to enum
            row_dict['change_type'] = ChangeType(row_dict['change_type'])
            snapshots.append(PropertySnapshot(**row_dict))

        await self._mark_watched(snapshots)
        await self._mark_relations(snapshots)
        return order_for_email(snapshots)

    async def _mark_relations(self, snapshots: List[PropertySnapshot]) -> None:
        """FR-4.12: on the card of a new listing, say whether its house was
        listed before, is listed by another agent now, or may match
        another listing. Derived from the dwelling (FR-4.9)."""
        new = [s for s in snapshots if s.change_type == ChangeType.NEW]
        if not new:
            return
        relations = await relations_for(self.conn, [s.listing_id for s in new])
        for snapshot in new:
            snapshot.relations = relations.get(snapshot.listing_id, [])

    async def _mark_watched(self, snapshots: List[PropertySnapshot]) -> None:
        """
        Give the cards of watched houses their watch data (FR-5.11 to
        FR-5.13): the reason, the agent and the house's other listings.

        The email keeps its rule and its filter: every unsent snapshot,
        watched or not, already pushed or not. This only adds to the
        cards. The SQL lives in the watchlist repository (NFR-15).
        """
        if not snapshots:
            return
        rows = await self.conn.fetch(
            WATCHED_LISTINGS_SQL, sorted({s.listing_id for s in snapshots})
        )
        watched = {row['listing_id']: row for row in rows}
        for snapshot in snapshots:
            row = watched.get(snapshot.listing_id)
            if row is None:
                continue
            house = row['house_listings']
            house = json.loads(house) if isinstance(house, str) else (house or [])
            snapshot.watched = True
            snapshot.watch_reason = row['reason']
            snapshot.agent = row['agent']
            snapshot.dwelling_id = row['dwelling_id']
            snapshot.other_listings = [x for x in house if x.get('listing_id') != snapshot.listing_id]


class UserRepository:
    """Database operations for users"""

    def __init__(self, conn: asyncpg.Connection):
        self.conn = conn

    async def get_notification_recipients(self) -> List[EmailRecipient]:
        """
        Get all users who should receive notifications

        Returns:
            List of EmailRecipient objects
        """
        rows = await self.conn.fetch("""
            SELECT id, email, name
            FROM users
            WHERE send_notification = true
              AND is_active = true
            ORDER BY email
        """)

        return [EmailRecipient(**dict(row)) for row in rows]


class NotificationRepository:
    """Database operations for notification tracking"""

    def __init__(self, conn: asyncpg.Connection):
        self.conn = conn

    async def mark_snapshots_as_notified(
        self,
        user_id: int,
        snapshot_ids: List[int],
        email_subject: str,
        email_html: str
    ) -> int:
        """
        Record that user was notified about these snapshots

        Creates an email batch record and links all snapshots to it.
        This allows for email audit trail and prevents duplicate notifications.

        Args:
            user_id: User ID
            snapshot_ids: List of property snapshot IDs
            email_subject: Email subject line (for audit)
            email_html: Email HTML content (for audit)

        Returns:
            Email batch ID
        """
        # Create email batch (stores HTML once for efficiency)
        batch_id = await self.conn.fetchval("""
            INSERT INTO email_batches (
                user_id, subject, html_content,
                snapshot_count, delivery_status
            )
            VALUES ($1, $2, $3, $4, 'sent')
            RETURNING id
        """, user_id, email_subject, email_html, len(snapshot_ids))

        # Link all snapshots to this batch
        for snapshot_id in snapshot_ids:
            await self.conn.execute("""
                INSERT INTO user_notifications (
                    user_id, listing_snapshot_id,
                    delivery_status, email_batch_id
                )
                VALUES ($1, $2, 'sent', $3)
                ON CONFLICT (user_id, listing_snapshot_id) DO NOTHING
            """, user_id, snapshot_id, batch_id)

        return batch_id
