"""
Email notification system

Modular email system with:
- Jinja2 templates for HTML emails
- Repository pattern for database operations
- SMTP-only provider (no SendGrid)
- Clean separation of concerns

Usage:
    from workers.email.repositories import PropertyRepository, UserRepository
    from workers.email.models import PropertySnapshot, EmailRecipient
"""

from .models import (
    PropertySnapshot,
    EmailRecipient,
    EmailResult,
    NotificationStats,
    ChangeType
)

from .repositories import (
    PropertyRepository,
    UserRepository,
    NotificationRepository
)

from .constants import (
    MAX_DESCRIPTION_LENGTH,
    DEFAULT_LOOKBACK_MINUTES,
    DAILY_DIGEST_HOURS,
    SMTP_PROVIDER_DETECTION,
    BADGE_STYLES
)

__all__ = [
    # Models
    'PropertySnapshot',
    'EmailRecipient',
    'EmailResult',
    'NotificationStats',
    'ChangeType',

    # Repositories
    'PropertyRepository',
    'UserRepository',
    'NotificationRepository',

    # Constants
    'MAX_DESCRIPTION_LENGTH',
    'DEFAULT_LOOKBACK_MINUTES',
    'DAILY_DIGEST_HOURS',
    'SMTP_PROVIDER_DETECTION',
    'BADGE_STYLES',
]
