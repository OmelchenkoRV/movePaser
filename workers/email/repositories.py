"""
Database operations for email/notification system

Repository pattern: isolates database logic from business logic.
Each repository handles a specific domain (properties, users, notifications).
"""
import json
import logging

import asyncpg
from typing import Dict, List
from datetime import datetime, timedelta

from db.repositories.app_settings import load_app_settings
from db.repositories.neighbours import neighbours_of_listings
from db.repositories.viewings import viewing_summaries
from db.repositories.search_areas import quiet_listings
from db.repositories.relations import POSSIBLE_MATCH, relations_with_sources
from db.repositories.verdicts import REJECT, rejected_possible_matches, verdicts_for
from db.repositories.watchlist import CHECK_FAILING_AFTER, FAILING_CHECKS_SQL, WATCHED_LISTINGS_SQL
from .models import PropertySnapshot, EmailRecipient, ChangeType, order_for_email

logger = logging.getLogger(__name__)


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
                -- FR-3.4, FR-3.6: what an offer-type or description-flag
                -- change changed from
                prev_ot.name as previous_offer_type,
                prev.description as previous_description,
                -- FR-3.8, FR-3.9: the auction flag, and what it was
                p.is_auction,
                prev.is_auction as previous_is_auction,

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
                SELECT id, price, status_id, offer_type_id, description, is_auction
                FROM listing_snapshots
                WHERE listing_id = p.listing_id
                  AND created_at < p.created_at
                ORDER BY created_at DESC
                LIMIT 1
            ) prev ON true
            LEFT JOIN statuses prev_st ON prev.status_id = prev_st.id
            LEFT JOIN offer_types prev_ot ON prev.offer_type_id = prev_ot.id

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

        # Convert rows to PropertySnapshot objects, with the flag phrases
        # as they stand now (FR-10.4).
        flags = (await load_app_settings(self.conn)).flag_phrases
        snapshots = []
        for row in rows:
            row_dict = dict(row)
            # Convert change_type string to enum
            row_dict['change_type'] = ChangeType(row_dict['change_type'])
            snapshots.append(PropertySnapshot(**row_dict, flags=flags))

        snapshots = await self._leave_out_quiet(snapshots)
        snapshots = await self._apply_verdicts(snapshots)
        await self._mark_watched(snapshots)
        await self._mark_relations(snapshots)
        await self._mark_neighbours(snapshots)
        await self._mark_viewed(snapshots)
        return order_for_email(snapshots)

    async def _leave_out_quiet(self, snapshots: List[PropertySnapshot]) -> List[PropertySnapshot]:
        """FR-10.8: leave out the listings only searches with notify off
        found. Their snapshots stay unsent, so switching notify on brings in
        those of the lookback window, and no older ones."""
        quiet = await quiet_listings(self.conn, [s.listing_id for s in snapshots])
        kept = [s for s in snapshots if s.listing_id not in quiet]
        if len(kept) < len(snapshots):
            logger.info(
                "Cards of quiet searches left out of the email",
                extra={"left_out": len(snapshots) - len(kept)},
            )
        return kept

    async def _apply_verdicts(self, snapshots: List[PropertySnapshot]) -> List[PropertySnapshot]:
        """FR-6.3, FR-8.13: leave out the cards of houses with a REJECT
        verdict, read through v_listing_verdicts, so a relist matched to a
        rejected house is left out too. Any other verdict goes on the card.
        The left-out snapshots stay unsent, so clearing the verdict brings
        back those still in the lookback window."""
        verdicts = await verdicts_for(self.conn, [s.listing_id for s in snapshots])
        kept = []
        for snapshot in snapshots:
            verdict = verdicts.get(snapshot.listing_id)
            if verdict is not None and verdict['verdict'] == REJECT:
                continue
            snapshot.verdict = verdict['verdict'] if verdict else None
            kept.append(snapshot)
        if len(kept) < len(snapshots):
            logger.info(
                "Cards of rejected houses left out of the email",
                extra={"left_out": len(snapshots) - len(kept)},
            )
        return kept

    async def get_failing_checks(self, at_least: int = CHECK_FAILING_AFTER) -> List[Dict]:
        """FR-6.2: listings of watched houses whose last `at_least` or
        more light checks failed in a row. The SQL lives in the watchlist
        repository (NFR-15)."""
        return [dict(r) for r in await self.conn.fetch(FAILING_CHECKS_SQL, at_least)]

    async def _mark_relations(self, snapshots: List[PropertySnapshot]) -> None:
        """FR-4.12: on the card of a new listing, say whether its house was
        listed before, is listed by another agent now, or may match
        another listing. Derived from the dwelling (FR-4.9)."""
        new = [s for s in snapshots if s.change_type == ChangeType.NEW]
        if not new:
            return
        relations, sources = await relations_with_sources(self.conn, [s.listing_id for s in new])
        for snapshot in new:
            snapshot.relations = relations.get(snapshot.listing_id, [])
            snapshot.relisted_from = sources.get(snapshot.listing_id)
        # FR-6.3: a possible match to a rejected house is still shown, with
        # a note naming the rejected listing.
        possible = [s.listing_id for s in new if POSSIBLE_MATCH in s.relations]
        rejected = await rejected_possible_matches(self.conn, possible) if possible else {}
        for snapshot in new:
            snapshot.rejected_matches = rejected.get(snapshot.listing_id, [])

    async def _mark_neighbours(self, snapshots: List[PropertySnapshot]) -> None:
        """FR-4.13: on the card of a house marked as a neighbour of
        another, that house's listings with their price and status, as a
        comparable."""
        if not snapshots:
            return
        found = await neighbours_of_listings(self.conn, [s.listing_id for s in snapshots])
        for snapshot in snapshots:
            snapshot.neighbours = found.get(snapshot.listing_id, [])

    async def _mark_viewed(self, snapshots: List[PropertySnapshot]) -> None:
        """FR-11.8: on the card of each listing of a viewed house, what the
        viewings found, for its VIEWED badge."""
        if not snapshots:
            return
        found = await viewing_summaries(self.conn, [s.listing_id for s in snapshots])
        for snapshot in snapshots:
            snapshot.viewing = found.get(snapshot.listing_id)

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
