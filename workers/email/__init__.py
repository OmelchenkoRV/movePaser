"""
Email notification system

Modular email system with:
- Jinja2 templates for HTML emails
- Repository pattern for database operations
- Service layer for business logic
- SMTP-only provider (no SendGrid)
- Clean separation of concerns

Usage:
    # High-level usage with NotificationService
    from workers.email import NotificationService, SMTPProvider, TemplateService

    # Low-level usage with repositories
    from workers.email import PropertyRepository, UserRepository
    from workers.email import PropertySnapshot, EmailRecipient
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

from .smtp_provider import SMTPProvider
from .template_service import TemplateService
from .notification_service import NotificationService

# Import task functions for backward compatibility
from .tasks import send_new_snapshots_notification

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

    # Services
    'SMTPProvider',
    'TemplateService',
    'NotificationService',

    # Tasks (Public API)
    'send_new_snapshots_notification',

    # Constants
    'MAX_DESCRIPTION_LENGTH',
    'DEFAULT_LOOKBACK_MINUTES',
    'DAILY_DIGEST_HOURS',
    'SMTP_PROVIDER_DETECTION',
    'BADGE_STYLES',
]
