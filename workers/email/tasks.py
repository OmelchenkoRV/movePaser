"""
Email notification tasks - Thin wrapper using service layer

This module provides backward-compatible task functions that use the new
service layer (repositories, services, templates).

Public API:
- send_new_snapshots_notification(minutes): Send property updates to users
"""
import asyncio
import logging

import asyncpg
from typing import Dict

from db.config import DB_CONFIG
from workers.email_config import (
    SMTP_HOST,
    SMTP_PORT,
    SMTP_USERNAME,
    SMTP_PASSWORD,
    SMTP_USE_TLS,
    FROM_EMAIL,
    FROM_NAME,
    EMAIL_SERVICE
)

from .smtp_provider import SMTPProvider
from .template_service import TemplateService
from .notification_service import NotificationService


logger = logging.getLogger(__name__)


def send_new_snapshots_notification(minutes: int = 60) -> Dict[str, any]:
    """
    Send email notification about new property snapshots to each user

    Uses user_notifications table to track which snapshots each user has seen.
    This is the main entry point for email notifications.

    Args:
        minutes: Look for snapshots added in the last N minutes (default: 60)

    Returns:
        Dict with status and statistics
    """
    if EMAIL_SERVICE != 'smtp':
        # Single error event with the required env-var list inline.
        # Operators reading Loki see one record explaining both the
        # failure and the fix rather than two unrelated lines.
        logger.error(
            "SMTP service not configured; required env vars: "
            "SMTP_HOST, SMTP_USERNAME, SMTP_PASSWORD",
            extra={"email_service": EMAIL_SERVICE},
        )
        return {
            "status": "error",
            "message": "SMTP service not configured"
        }

    logger.info(
        "Looking for new snapshots",
        extra={"window_minutes": minutes},
    )

    # Run async notification service
    try:
        stats = asyncio.run(_send_notifications_async(minutes))
    except RuntimeError as e:
        if "event loop is already running" in str(e):
            # Handle nest_asyncio for environments with running loop
            import nest_asyncio
            nest_asyncio.apply()
            stats = asyncio.run(_send_notifications_async(minutes))
        else:
            raise

    # Convert to dict for backward compatibility
    result = stats.to_dict()

    if stats.emails_sent > 0:
        # One structured event with all the run-summary counters.
        # Grafana queries can sum/filter on any of them without parsing
        # message text.
        logger.info(
            "Email run complete",
            extra={
                "window_minutes": minutes,
                "emails_sent": stats.emails_sent,
                "total_recipients": stats.total_recipients,
                "total_snapshots_sent": stats.total_snapshots_sent,
                "failed_recipients": stats.failed_recipients,
            },
        )
    else:
        logger.info(
            "Email run complete with no emails sent",
            extra={
                "window_minutes": minutes,
                "total_recipients": stats.total_recipients,
            },
        )

    return result


async def _send_notifications_async(minutes: int):
    """
    Internal async function to send notifications

    Args:
        minutes: Lookback period in minutes

    Returns:
        NotificationStats object
    """
    # Create SMTP provider
    smtp = SMTPProvider(
        host=SMTP_HOST,
        port=SMTP_PORT,
        username=SMTP_USERNAME,
        password=SMTP_PASSWORD,
        use_tls=SMTP_USE_TLS,
        from_email=FROM_EMAIL,
        from_name=FROM_NAME
    )

    # Create template service
    templates = TemplateService()

    # Connect to database
    conn = await asyncpg.connect(**DB_CONFIG)

    try:
        # Create notification service
        service = NotificationService(
            smtp_provider=smtp,
            template_service=templates,
            conn=conn
        )

        # Send property updates
        stats = await service.send_property_updates(
            lookback_minutes=minutes
        )

        return stats

    finally:
        await conn.close()


# Backward compatibility: Export old function name
__all__ = [
    'send_new_snapshots_notification',
]
