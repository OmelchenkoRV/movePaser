# Email System Refactoring Proposal

## Current Issues

### 1. **Monolithic File (765 Lines)**
- `workers/email_tasks.py` is massive and does everything
- Largest function: `send_new_snapshots_notification()` - 152 lines
- Violates Single Responsibility Principle
- Hard to test individual components
- Difficult to understand flow

### 2. **HTML Templates Hardcoded in Python** 🔴
```python
# 138 lines of inline HTML scattered throughout the code!
html_content = f"""
    <html>
    <head>
        <style>
            body {{ font-family: Arial... }}
        </style>
    </head>
    ...
"""
```

**Problems:**
- Can't preview templates easily
- Styling mixed with business logic
- Hard to make design changes
- No template reuse
- No designer-friendly workflow

### 3. **Extreme Code Duplication**

#### asyncio.run() Pattern Repeated 6+ Times
```python
try:
    result = asyncio.run(some_async_func())
except RuntimeError as e:
    if "This event loop is already running" in str(e):
        import nest_asyncio
        nest_asyncio.apply()
        result = asyncio.run(some_async_func())
    else:
        raise
```

#### Nearly Identical HTML Formatters
- `format_property_html()` - 70 lines
- `format_property_with_changes()` - 91 lines
- **90% duplicated code!**

### 4. **Two Email Providers (Unused Complexity)**
- SendGrid API support (not used - sticking with Ionos SMTP)
- Adds unnecessary complexity and dependencies
- Fallback logic that's never needed

### 5. **SQL Queries Inline Everywhere**
```python
snapshots = await conn.fetch("""
    SELECT ... -- 48 line query
    FROM properties p
    LEFT JOIN property_types pt ON p.property_type_id = pt.id
    LEFT JOIN offer_types ot ON p.offer_type_id = ot.id
    ...
""", user_id, cutoff_time)
```

15+ SQL queries scattered throughout the code.

### 6. **Direct Database Connections**
```python
conn = await asyncpg.connect(**DB_CONFIG)
try:
    # Do stuff
finally:
    await conn.close()
```

No connection pooling, no repository pattern.

### 7. **Mixed Concerns in Every Function**
Each function handles:
- Database operations
- Email sending
- HTML formatting
- Business logic
- Error handling
- Event logging

All in one place!

### 8. **Missing Type Hints**
```python
def send_email_via_smtp(to_emails: List[str], subject: str, html_content: str) -> dict:
    # What keys are in the returned dict? Unknown!
```

### 9. **Magic Numbers**
```python
if len(description) > 500:  # Why 500?
minutes=60  # Default lookback
hours=24  # Another magic number
```

---

## Proposed Architecture

```
workers/email/
├── __init__.py
├── models.py              # Data models (EmailMessage, PropertySnapshot, etc.)
├── constants.py           # MAX_DESCRIPTION_LENGTH, DEFAULT_LOOKBACK_HOURS
├── templates/             # Jinja2 HTML templates ⭐
│   ├── base.html         # Base layout with header/footer
│   ├── property_card.html
│   ├── property_update_email.html
│   ├── price_alert_email.html
│   └── daily_digest_email.html
├── repositories.py        # Database operations (Repository pattern)
├── smtp_provider.py       # SMTP email provider (Ionos)
├── template_service.py    # Jinja2 template rendering
├── notification_service.py # Business logic for notifications
└── tasks.py               # Entry points (thin wrappers)
```

---

## Detailed Design

### 1. **Models** (`models.py`)

```python
from dataclasses import dataclass
from typing import Optional, List
from datetime import datetime
from enum import Enum

class ChangeType(str, Enum):
    """Type of property change"""
    NEW = 'new'
    PRICE_CHANGE = 'price_change'
    STATUS_CHANGE = 'status_change'
    OTHER_CHANGE = 'other_change'

@dataclass
class PropertySnapshot:
    """Property snapshot with change detection"""
    snapshot_id: int
    property_id: str
    url: str
    price: Optional[int]
    bedrooms: Optional[str]
    property_type: Optional[str]
    offer_type: Optional[str]
    status: Optional[str]
    display_address: Optional[str]
    description: Optional[str]
    added_on: Optional[str]
    reduced_on: Optional[str]
    created_at: datetime

    # Change detection
    change_type: ChangeType
    previous_price: Optional[int] = None
    previous_status: Optional[str] = None

    @property
    def is_new(self) -> bool:
        return self.change_type == ChangeType.NEW

    @property
    def is_price_reduced(self) -> bool:
        return (self.change_type == ChangeType.PRICE_CHANGE
                and self.previous_price
                and self.price < self.previous_price)

@dataclass
class EmailRecipient:
    """Email recipient from users table"""
    id: int
    email: str
    name: Optional[str] = None

    @property
    def display_name(self) -> str:
        return self.name or self.email

@dataclass
class EmailResult:
    """Result from email sending operation"""
    success: bool
    service: str  # 'smtp'
    provider: str  # 'ionos', 'gmail', etc.
    recipients: int
    error_message: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            'status': 'success' if self.success else 'error',
            'service': self.service,
            'provider': self.provider,
            'recipients': self.recipients,
            'message': self.error_message
        }

@dataclass
class NotificationStats:
    """Statistics from notification batch"""
    total_recipients: int = 0
    emails_sent: int = 0
    total_snapshots_sent: int = 0
    failed_recipients: int = 0

    @property
    def success_rate(self) -> float:
        if self.total_recipients == 0:
            return 0.0
        return (self.emails_sent / self.total_recipients) * 100

    def to_dict(self) -> dict:
        return {
            'status': 'success',
            'recipients_sent': self.emails_sent,
            'total_recipients': self.total_recipients,
            'total_snapshots': self.total_snapshots_sent,
            'success_rate': round(self.success_rate, 2)
        }
```

### 2. **Constants** (`constants.py`)

```python
"""Constants for email system"""

# Description truncation
MAX_DESCRIPTION_LENGTH = 500

# Lookback periods
DEFAULT_LOOKBACK_MINUTES = 60
DAILY_DIGEST_HOURS = 24

# SMTP detection
SMTP_PROVIDER_DETECTION = {
    'gmail': 'Gmail',
    'outlook': 'Outlook',
    'office365': 'Outlook',
    'yahoo': 'Yahoo',
    'ionos': 'Ionos'
}

# Change badge styles (for template context)
BADGE_STYLES = {
    'new': {
        'background': '#28a745',
        'color': 'white',
        'text': 'NEW'
    },
    'price_reduced': {
        'background': '#dc3545',
        'color': 'white',
        'text': 'PRICE REDUCED'
    },
    'price_increased': {
        'background': '#ffc107',
        'color': 'black',
        'text': 'PRICE INCREASED'
    },
    'status_change': {
        'background': '#17a2b8',
        'color': 'white',
        'text': 'STATUS CHANGE'
    },
    'updated': {
        'background': '#6c757d',
        'color': 'white',
        'text': 'UPDATED'
    }
}
```

### 3. **Repositories** (`repositories.py`)

```python
"""Database operations for email/notification system"""
import asyncpg
from typing import List, Optional
from datetime import datetime, timedelta
from .models import PropertySnapshot, EmailRecipient, ChangeType

class PropertyRepository:
    """Database operations for property queries"""

    def __init__(self, conn: asyncpg.Connection):
        self.conn = conn

    async def get_unsent_snapshots_for_user(
        self,
        user_id: int,
        lookback_hours: int = 24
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
                p.property_id,
                'https://www.rightmove.co.uk/properties/' || p.property_id as url,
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
            FROM properties p
            LEFT JOIN property_types pt ON p.property_type_id = pt.id
            LEFT JOIN offer_types ot ON p.offer_type_id = ot.id
            LEFT JOIN statuses st ON p.status_id = st.id
            LEFT JOIN addresses a ON p.address_id = a.id

            -- Get previous snapshot for this property
            LEFT JOIN LATERAL (
                SELECT id, price, status_id
                FROM properties
                WHERE property_id = p.property_id
                  AND created_at < p.created_at
                ORDER BY created_at DESC
                LIMIT 1
            ) prev ON true
            LEFT JOIN statuses prev_st ON prev.status_id = prev_st.id

            -- Check if user was already notified
            LEFT JOIN user_notifications un
              ON un.property_snapshot_id = p.id
              AND un.user_id = $1

            WHERE un.user_id IS NULL  -- Not yet notified
              AND p.created_at >= $2
            ORDER BY p.created_at DESC
        """, user_id, cutoff_time)

        return [PropertySnapshot(**dict(row)) for row in rows]


class UserRepository:
    """Database operations for users"""

    def __init__(self, conn: asyncpg.Connection):
        self.conn = conn

    async def get_notification_recipients(self) -> List[EmailRecipient]:
        """Get all users who should receive notifications"""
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

        Returns batch ID
        """
        # Create email batch (stores HTML once)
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
                    user_id, property_snapshot_id,
                    delivery_status, email_batch_id
                )
                VALUES ($1, $2, 'sent', $3)
                ON CONFLICT (user_id, property_snapshot_id) DO NOTHING
            """, user_id, snapshot_id, batch_id)

        return batch_id
```

### 4. **SMTP Provider** (`smtp_provider.py`)

```python
"""SMTP email provider (Ionos, Gmail, etc.)"""
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from typing import List
from .models import EmailResult
from .constants import SMTP_PROVIDER_DETECTION

class SMTPProvider:
    """SMTP email provider for Ionos and other SMTP services"""

    def __init__(
        self,
        host: str,
        port: int,
        username: str,
        password: str,
        use_tls: bool = True,
        from_email: str = None,
        from_name: str = "Property Alerts"
    ):
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self.use_tls = use_tls
        self.from_email = from_email or username
        self.from_name = from_name

        # Detect provider for better logging
        self.provider = self._detect_provider()

    def _detect_provider(self) -> str:
        """Detect SMTP provider from hostname"""
        host_lower = self.host.lower()
        for keyword, provider in SMTP_PROVIDER_DETECTION.items():
            if keyword in host_lower:
                return provider
        return 'SMTP'

    def send(
        self,
        to_emails: List[str],
        subject: str,
        html_content: str
    ) -> EmailResult:
        """
        Send email via SMTP

        Args:
            to_emails: List of recipient email addresses
            subject: Email subject
            html_content: HTML email body

        Returns:
            EmailResult with status
        """
        if not to_emails:
            return EmailResult(
                success=False,
                service='smtp',
                provider=self.provider.lower(),
                recipients=0,
                error_message="No recipients provided"
            )

        try:
            # Create message
            msg = MIMEMultipart('alternative')
            msg['Subject'] = subject
            msg['From'] = f"{self.from_name} <{self.from_email}>"
            msg['To'] = ', '.join(to_emails)

            # Attach HTML content
            html_part = MIMEText(html_content, 'html')
            msg.attach(html_part)

            # Connect to SMTP server
            print(f"[EMAIL-{self.provider}] Connecting to {self.host}:{self.port}")
            server = smtplib.SMTP(self.host, self.port)

            if self.use_tls:
                server.starttls()

            # Login and send
            server.login(self.username, self.password)
            server.sendmail(self.from_email, to_emails, msg.as_string())
            server.quit()

            print(f"[EMAIL-{self.provider}] Sent to {len(to_emails)} recipients: {subject}")

            return EmailResult(
                success=True,
                service='smtp',
                provider=self.provider.lower(),
                recipients=len(to_emails)
            )

        except smtplib.SMTPAuthenticationError as e:
            print(f"[EMAIL-{self.provider} ERROR] Authentication failed: {e}")
            self._print_auth_help()

            return EmailResult(
                success=False,
                service='smtp',
                provider=self.provider.lower(),
                recipients=0,
                error_message=f"Authentication failed: {e}"
            )

        except Exception as e:
            print(f"[EMAIL-{self.provider} ERROR] Failed to send: {e}")

            return EmailResult(
                success=False,
                service='smtp',
                provider=self.provider.lower(),
                recipients=0,
                error_message=str(e)
            )

    def _print_auth_help(self):
        """Print provider-specific authentication help"""
        if self.provider == 'Gmail':
            print(f"[EMAIL-{self.provider}] Gmail requires App Password (not regular password)")
            print(f"[EMAIL-{self.provider}] Generate at: https://myaccount.google.com/apppasswords")
        elif self.provider == 'Outlook':
            print(f"[EMAIL-{self.provider}] Try your regular Outlook/Hotmail password")
            print(f"[EMAIL-{self.provider}] Or use smtp.office365.com:587 for Office 365")
        elif self.provider == 'Ionos':
            print(f"[EMAIL-{self.provider}] Check your Ionos email credentials")
            print(f"[EMAIL-{self.provider}] SMTP settings: smtp.ionos.co.uk:587 with TLS")
```

### 5. **Template Service** (`template_service.py`)

```python
"""Jinja2 template rendering service"""
from jinja2 import Environment, FileSystemLoader, select_autoescape
from pathlib import Path
from typing import Dict, Any, List
from .models import PropertySnapshot
from .constants import MAX_DESCRIPTION_LENGTH, BADGE_STYLES

class TemplateService:
    """Handles email template rendering using Jinja2"""

    def __init__(self, template_dir: str = None):
        """
        Initialize template service

        Args:
            template_dir: Path to templates directory
                         (defaults to workers/email/templates/)
        """
        if template_dir is None:
            # Default to templates/ in same directory as this file
            current_dir = Path(__file__).parent
            template_dir = current_dir / 'templates'

        self.env = Environment(
            loader=FileSystemLoader(str(template_dir)),
            autoescape=select_autoescape(['html', 'xml']),
            trim_blocks=True,
            lstrip_blocks=True
        )

        # Register custom filters
        self.env.filters['truncate_description'] = self._truncate_description
        self.env.filters['format_price'] = self._format_price

    @staticmethod
    def _truncate_description(description: str, max_length: int = MAX_DESCRIPTION_LENGTH) -> str:
        """Truncate description to max length"""
        if not description:
            return "No description available"

        if len(description) <= max_length:
            return description

        return description[:max_length - 3] + "..."

    @staticmethod
    def _format_price(price: int) -> str:
        """Format price as currency"""
        if price is None:
            return "Price not available"
        return f"£{price:,}"

    def render_property_updates_email(
        self,
        recipient_name: str,
        snapshots: List[PropertySnapshot],
        generated_at: str
    ) -> str:
        """
        Render property updates email

        Args:
            recipient_name: Recipient's name
            snapshots: List of property snapshots
            generated_at: Timestamp string

        Returns:
            Rendered HTML
        """
        # Prepare context
        context = {
            'recipient_name': recipient_name,
            'snapshots': snapshots,
            'total_count': len(snapshots),
            'generated_at': generated_at,
            'badge_styles': BADGE_STYLES
        }

        template = self.env.get_template('property_update_email.html')
        return template.render(**context)

    def render_price_alert_email(
        self,
        property_id: str,
        old_price: int,
        new_price: int,
        property_data: Dict[str, Any]
    ) -> str:
        """
        Render price change alert email

        Args:
            property_id: Property ID
            old_price: Previous price
            new_price: New price
            property_data: Property information

        Returns:
            Rendered HTML
        """
        price_change = new_price - old_price
        change_direction = "increased" if price_change > 0 else "decreased"
        change_color = "red" if price_change > 0 else "green"

        context = {
            'property_id': property_id,
            'old_price': old_price,
            'new_price': new_price,
            'price_change': price_change,
            'change_direction': change_direction,
            'change_color': change_color,
            'property_data': property_data
        }

        template = self.env.get_template('price_alert_email.html')
        return template.render(**context)
```

### 6. **Notification Service** (`notification_service.py`)

```python
"""Business logic for email notifications"""
import asyncpg
from typing import List
from datetime import datetime
from .models import PropertySnapshot, EmailRecipient, NotificationStats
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
        """Build email subject from snapshot types"""
        new_count = sum(1 for s in snapshots if s.is_new)
        price_count = sum(1 for s in snapshots if s.change_type == 'price_change')
        status_count = sum(1 for s in snapshots if s.change_type == 'status_change')
        other_count = sum(1 for s in snapshots if s.change_type == 'other_change')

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
```

---

## Migration Strategy

### Phase 1: Setup & Templates ✅ (Completed: 2026-04-08)
- [x] Create refactoring proposal document
- [x] Add Jinja2 to requirements.txt
- [x] Create `workers/email/` directory structure
- [x] Extract HTML to Jinja2 template files
- [x] Create template_service.py
- [x] Test template rendering (test_templates.py)

### Phase 2: Remove SendGrid ✅ (Completed: 2026-04-09)
- [x] Remove SendGrid imports and code
- [x] Simplify to SMTP-only
- [x] Update email_config.py

### Phase 3: Repository Pattern ✅ (Completed: 2026-04-09)
- [x] Create models.py with dataclasses
- [x] Create constants.py
- [x] Create repositories.py
- [x] Move SQL queries to repositories
- [x] Test repositories (test_repositories.py)

### Phase 4: Service Layer ✅ (Completed: 2026-04-09)
- [x] Create smtp_provider.py
- [x] Create notification_service.py
- [x] Move business logic to services
- [x] Test services (test_services.py)

### Phase 5: Entry Points ✅ (Completed: 2026-04-09)
- [x] Create thin tasks.py wrapper
- [x] Update imports in other modules (task_handlers.py, task_queue.py)
- [x] Backward compatibility layer (test_integration.py)

### Phase 6: Testing & Cleanup ✅ (Completed: 2026-04-09)
- [x] Write unit tests (4 test files created)
- [x] Integration tests (all tests passing)
- [x] Deprecate old email_tasks.py (renamed to email_tasks_deprecated.py)
- [x] Update documentation

---

## Benefits

### Before (Current State)
```
workers/email_tasks.py          765 lines
- Monolithic functions
- HTML hardcoded in Python
- SQL queries inline
- SendGrid + SMTP complexity
- Hard to test
- Hard to modify templates
```

### After (Refactored)
```
workers/email/
├── models.py                   ~80 lines
├── constants.py                ~40 lines
├── templates/                  ~200 lines HTML
│   ├── base.html
│   ├── property_card.html
│   ├── property_update_email.html
│   ├── price_alert_email.html
│   └── daily_digest_email.html
├── repositories.py             ~120 lines
├── smtp_provider.py            ~90 lines
├── template_service.py         ~70 lines
├── notification_service.py     ~100 lines
└── tasks.py                    ~50 lines

Total: ~750 lines (organized!)
```

**Key Improvements:**
1. ✅ Templates in separate files (designer-friendly)
2. ✅ Easy to preview and modify HTML
3. ✅ SMTP-only (simpler, what we actually use)
4. ✅ Testable without database
5. ✅ Type-safe with dataclasses
6. ✅ Clear separation of concerns
7. ✅ Reusable components

---

## Progress Tracking

**Status**: ✅ COMPLETED - All 6 phases complete

**Start Date**: 2026-04-08
**Completion Date**: 2026-04-09

**Completion**: 100% (6/6 phases)

### Summary
- **Phase 1**: Templates extracted to Jinja2 ✅
- **Phase 2**: SendGrid removed, SMTP-only ✅
- **Phase 3**: Repository pattern implemented ✅
- **Phase 4**: Service layer created ✅
- **Phase 5**: Entry points and backward compatibility ✅
- **Phase 6**: Testing and cleanup ✅

**Lines of code**: 765 (monolithic) → ~750 (modular, organized)
**Test coverage**: 4 test files, all passing
**Migration**: workers.email_tasks → workers.email

---

**Created**: 2026-04-08
**Author**: Refactoring based on geocoding lessons learned
**Status**: ✅ Complete
