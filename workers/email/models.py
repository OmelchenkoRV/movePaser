"""
Data models for email/notification system

All models use dataclasses for clean, type-safe data structures.
"""
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Optional


class ChangeType(str, Enum):
    """Types of property changes"""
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
        """Check if this is a new property"""
        return self.change_type == ChangeType.NEW

    @property
    def is_price_reduced(self) -> bool:
        """Check if price was reduced"""
        return (self.change_type == ChangeType.PRICE_CHANGE
                and self.previous_price is not None
                and self.price is not None
                and self.price < self.previous_price)

    @property
    def is_price_increased(self) -> bool:
        """Check if price was increased"""
        return (self.change_type == ChangeType.PRICE_CHANGE
                and self.previous_price is not None
                and self.price is not None
                and self.price > self.previous_price)

    @property
    def is_sold_stc(self) -> bool:
        """Check if property is Sold STC"""
        return self.status is not None and 'SOLD' in self.status.upper()

    @property
    def is_under_offer(self) -> bool:
        """Check if property is Under Offer"""
        return self.status is not None and 'UNDER OFFER' in self.status.upper()

    @property
    def is_back_to_market(self) -> bool:
        """Check if property returned to market from a sold/under-offer state"""
        return (
            self.change_type == ChangeType.STATUS_CHANGE
            and self.previous_status is not None
            and ('SOLD' in self.previous_status.upper()
                 or 'UNDER OFFER' in self.previous_status.upper())
            and not self.is_sold_stc
            and not self.is_under_offer
        )


@dataclass
class EmailRecipient:
    """Email recipient from users table"""
    id: int
    email: str
    name: Optional[str] = None

    @property
    def display_name(self) -> str:
        """Get display name (falls back to email)"""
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
        """Convert to dictionary for JSON serialization"""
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
        """Calculate success rate percentage"""
        if self.total_recipients == 0:
            return 0.0
        return (self.emails_sent / self.total_recipients) * 100

    def to_dict(self) -> dict:
        """Convert to dictionary for JSON serialization"""
        return {
            'status': 'success',
            'recipients_sent': self.emails_sent,
            'total_recipients': self.total_recipients,
            'total_snapshots': self.total_snapshots_sent,
            'success_rate': round(self.success_rate, 2)
        }
