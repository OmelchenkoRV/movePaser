"""
Business logic for email notifications

Orchestrates the notification flow:
1. Get users who need notifications
2. Get unsent property snapshots for each user
3. Render email templates
4. Send emails via SMTP
5. Mark snapshots as notified
"""
import asyncpg
from typing import List
from datetime import datetime
from .models import PropertySnapshot, NotificationStats, ChangeType
from .repositories import PropertyRepository, UserRepository, NotificationRepository
from .smtp_provider import SMTPProvider
from .template_service import TemplateService
from .constants import DEFAULT_LOOKBACK_MINUTES


class NotificationService:
    """Handles notification logic"""

    def __init__(
        self,
        smtp_provider: SMTPProvider,
        template_service: TemplateService,
        conn: asyncpg.Connection
    ):
        """
        Initialize notification service

        Args:
            smtp_provider: SMTP provider for sending emails
            template_service: Template service for rendering HTML
            conn: Async database connection
        """
        self.smtp = smtp_provider
        self.templates = template_service
        self.prop_repo = PropertyRepository(conn)
        self.user_repo = UserRepository(conn)
        self.notif_repo = NotificationRepository(conn)

    async def send_property_updates(
        self,
        lookback_minutes: int = DEFAULT_LOOKBACK_MINUTES
    ) -> NotificationStats:
        """
        Send property update emails to all users

        For each user:
        1. Get property snapshots they haven't been notified about
        2. Render email with those snapshots
        3. Send email via SMTP
        4. Mark snapshots as notified

        Args:
            lookback_minutes: Look back N minutes for updates

        Returns:
            NotificationStats with results
        """
        stats = NotificationStats()

        # Get recipients
        recipients = await self.user_repo.get_notification_recipients()
        stats.total_recipients = len(recipients)

        if not recipients:
            print("[EMAIL] No users with notifications enabled")
            return stats

        hours = lookback_minutes / 60

        # Send to each user
        for user in recipients:
            # Get unsent snapshots for this user
            snapshots = await self.prop_repo.get_unsent_snapshots_for_user(
                user_id=user.id,
                lookback_hours=hours
            )

            if not snapshots:
                print(f"[EMAIL] No new snapshots for {user.email}")
                continue

            # Build subject line
            subject = self._build_subject_line(snapshots)

            # Render email HTML
            html_content = self.templates.render_property_updates_email(
                recipient_name=user.display_name,
                snapshots=snapshots,
                generated_at=datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            )

            # Send email
            result = self.smtp.send([user.email], subject, html_content)

            if result.success:
                # Mark as notified
                await self.notif_repo.mark_snapshots_as_notified(
                    user_id=user.id,
                    snapshot_ids=[s.snapshot_id for s in snapshots],
                    email_subject=subject,
                    email_html=html_content
                )

                stats.emails_sent += 1
                stats.total_snapshots_sent += len(snapshots)

                print(f"[EMAIL] Sent to {user.email}: {len(snapshots)} snapshots")
            else:
                stats.failed_recipients += 1
                print(f"[EMAIL] Failed to send to {user.email}: {result.error_message}")

        return stats

    @staticmethod
    def _build_subject_line(snapshots: List[PropertySnapshot]) -> str:
        """
        Build email subject from snapshot types

        Args:
            snapshots: List of property snapshots

        Returns:
            Subject line (e.g., "Property Updates - 3 new, 2 price changes")
        """
        new_count = sum(1 for s in snapshots if s.is_new)
        price_count = sum(1 for s in snapshots if s.change_type == ChangeType.PRICE_CHANGE)
        status_count = sum(1 for s in snapshots if s.change_type == ChangeType.STATUS_CHANGE)
        other_count = sum(1 for s in snapshots if s.change_type == ChangeType.OTHER_CHANGE)

        parts = []
        if new_count > 0:
            parts.append(f"{new_count} new")
        if price_count > 0:
            parts.append(f"{price_count} price change{'s' if price_count > 1 else ''}")
        if status_count > 0:
            parts.append(f"{status_count} status update{'s' if status_count > 1 else ''}")
        if other_count > 0:
            parts.append(f"{other_count} update{'s' if other_count > 1 else ''}")

        return f"Property Updates - {', '.join(parts)}"
