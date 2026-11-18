"""
Business logic for email notifications

Orchestrates the notification flow:
1. Get users who need notifications
2. Get unsent property snapshots for each user
3. Render email templates
4. Send emails via SMTP
5. Mark snapshots as notified
"""
import logging
import asyncpg
from typing import List
from datetime import datetime
from .models import PropertySnapshot, NotificationStats, summarize_badges
from .repositories import PropertyRepository, UserRepository, NotificationRepository
from .smtp_provider import SMTPProvider
from .template_service import TemplateService
from .constants import DEFAULT_LOOKBACK_MINUTES


logger = logging.getLogger(__name__)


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
            logger.info("No users with notifications enabled")
            return stats

        hours = lookback_minutes / 60

        # FR-6.2: one line in every email; a failure here costs the line,
        # not the email.
        try:
            failing_checks = await self.prop_repo.get_failing_checks()
        except Exception:
            logger.warning("Could not read failing watchlist checks; the email goes without them", exc_info=True)
            failing_checks = []

        # Send to each user
        for user in recipients:
            # Get unsent snapshots for this user
            snapshots = await self.prop_repo.get_unsent_snapshots_for_user(
                user_id=user.id,
                lookback_hours=hours
            )

            if not snapshots:
                logger.info(
                    "No new snapshots for user",
                    extra={"user_id": user.id, "user_email": user.email},
                )
                continue

            # Build subject line
            subject = self._build_subject_line(snapshots)

            # Render email HTML
            html_content = self.templates.render_property_updates_email(
                recipient_name=user.display_name,
                snapshots=snapshots,
                generated_at=datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                failing_checks=failing_checks,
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

                logger.info(
                    "Email sent to user",
                    extra={
                        "user_id": user.id,
                        "user_email": user.email,
                        "snapshot_count": len(snapshots),
                    },
                )
            else:
                stats.failed_recipients += 1
                # SMTP send failed for this recipient; the outer loop
                # continues with the next user. Warning (not error)
                # because the run as a whole still succeeds — only this
                # one recipient was lost.
                logger.warning(
                    "Failed to send email to user",
                    extra={
                        "user_id": user.id,
                        "user_email": user.email,
                        "error_message": result.error_message,
                    },
                )

        return stats

    @staticmethod
    def _build_subject_line(snapshots: List[PropertySnapshot]) -> str:
        """
        Build email subject from snapshot badges

        Args:
            snapshots: List of property snapshots

        Returns:
            Subject line (e.g., "Property Updates - 3 new, 2 Sold STC")
        """
        return f"Property Updates - {summarize_badges(snapshots)}"
