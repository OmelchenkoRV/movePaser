"""
Unit tests for workers/email/notification_service.py

All external dependencies (SMTP, DB repositories) are mocked.
"""
import pytest
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch
from workers.email.notification_service import NotificationService
from workers.email.models import (
    PropertySnapshot, ChangeType, EmailRecipient,
    EmailResult, NotificationStats,
)

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _snapshot(snapshot_id=1, change_type=ChangeType.NEW, price=300000,
               previous_price=None, previous_status=None, status="Available"):
    return PropertySnapshot(
        snapshot_id=snapshot_id,
        listing_id=str(snapshot_id),
        url=f"https://rightmove.co.uk/properties/{snapshot_id}",
        price=price,
        bedrooms="3",
        property_type="Terraced house",
        offer_type="For sale",
        status=status,
        display_address="1 Test St, Town",
        description="A great house",
        added_on="2026-01-01",
        reduced_on=None,
        created_at=datetime.now(),
        change_type=change_type,
        previous_price=previous_price,
        previous_status=previous_status,
        previous_offer_type="For sale",
    )


def _recipient(id=1, email="user@example.com", name="Test User"):
    return EmailRecipient(id=id, email=email, name=name)


def _make_service(recipients=None, snapshots=None, send_result=None):
    """Build a NotificationService with all repos mocked."""
    smtp = MagicMock()
    smtp.send = MagicMock(
        return_value=send_result or EmailResult(
            success=True, service="smtp", provider="ionos", recipients=1
        )
    )

    templates = MagicMock()
    templates.render_property_updates_email = MagicMock(return_value="<html>email</html>")

    conn = AsyncMock()
    service = NotificationService(smtp, templates, conn)

    service.user_repo = AsyncMock()
    service.user_repo.get_notification_recipients = AsyncMock(
        return_value=recipients if recipients is not None else []
    )

    service.prop_repo = AsyncMock()
    service.prop_repo.get_unsent_snapshots_for_user = AsyncMock(
        return_value=snapshots if snapshots is not None else []
    )

    service.notif_repo = AsyncMock()
    service.notif_repo.mark_snapshots_as_notified = AsyncMock()

    return service, smtp, templates


# ---------------------------------------------------------------------------
# send_property_updates
# ---------------------------------------------------------------------------

class TestSendPropertyUpdates:
    async def test_no_recipients_returns_zero_stats(self):
        service, _, _ = _make_service(recipients=[])
        stats = await service.send_property_updates()
        assert stats.emails_sent == 0
        assert stats.total_recipients == 0

    async def test_recipient_with_no_snapshots_skipped(self):
        service, smtp, _ = _make_service(
            recipients=[_recipient()], snapshots=[]
        )
        stats = await service.send_property_updates()
        assert stats.emails_sent == 0
        smtp.send.assert_not_called()

    async def test_sends_email_when_snapshots_exist(self):
        snaps = [_snapshot(1)]
        service, smtp, _ = _make_service(
            recipients=[_recipient()], snapshots=snaps
        )
        stats = await service.send_property_updates()
        smtp.send.assert_called_once()
        assert stats.emails_sent == 1

    async def test_marks_snapshots_as_notified_on_success(self):
        snaps = [_snapshot(1), _snapshot(2)]
        service, _, _ = _make_service(
            recipients=[_recipient()], snapshots=snaps
        )
        await service.send_property_updates()
        service.notif_repo.mark_snapshots_as_notified.assert_awaited_once()

    async def test_failed_send_increments_failed_recipients(self):
        snaps = [_snapshot(1)]
        failed_result = EmailResult(
            success=False, service="smtp", provider="ionos",
            recipients=0, error_message="auth error"
        )
        service, _, _ = _make_service(
            recipients=[_recipient()], snapshots=snaps, send_result=failed_result
        )
        stats = await service.send_property_updates()
        assert stats.failed_recipients == 1
        assert stats.emails_sent == 0

    async def test_failed_send_does_not_mark_notified(self):
        snaps = [_snapshot(1)]
        failed_result = EmailResult(
            success=False, service="smtp", provider="ionos",
            recipients=0, error_message="auth error"
        )
        service, _, _ = _make_service(
            recipients=[_recipient()], snapshots=snaps, send_result=failed_result
        )
        await service.send_property_updates()
        service.notif_repo.mark_snapshots_as_notified.assert_not_awaited()

    async def test_stats_total_recipients_set_correctly(self):
        recips = [_recipient(1, "a@test.com"), _recipient(2, "b@test.com")]
        service, _, _ = _make_service(recipients=recips, snapshots=[])
        stats = await service.send_property_updates()
        assert stats.total_recipients == 2

    async def test_total_snapshots_sent_accumulated(self):
        snaps = [_snapshot(1), _snapshot(2), _snapshot(3)]
        service, _, _ = _make_service(
            recipients=[_recipient()], snapshots=snaps
        )
        stats = await service.send_property_updates()
        assert stats.total_snapshots_sent == 3

    async def test_template_rendered_with_recipient_name(self):
        snaps = [_snapshot(1)]
        service, _, templates = _make_service(
            recipients=[_recipient(name="Alice")], snapshots=snaps
        )
        await service.send_property_updates()
        templates.render_property_updates_email.assert_called_once()
        call_kwargs = templates.render_property_updates_email.call_args
        assert call_kwargs.kwargs.get("recipient_name") == "Alice" or \
               (call_kwargs.args and call_kwargs.args[0] == "Alice")

    async def test_multiple_recipients_each_get_email(self):
        recips = [_recipient(1, "a@x.com", "Alice"), _recipient(2, "b@x.com", "Bob")]
        snaps = [_snapshot(1)]
        service, smtp, _ = _make_service(recipients=recips, snapshots=snaps)
        await service.send_property_updates()
        assert smtp.send.call_count == 2


# ---------------------------------------------------------------------------
# _build_subject_line
# ---------------------------------------------------------------------------

class TestBuildSubjectLine:
    def test_single_new(self):
        snaps = [_snapshot(change_type=ChangeType.NEW)]
        subject = NotificationService._build_subject_line(snaps)
        assert "1 new" in subject

    def test_plural_new(self):
        snaps = [_snapshot(1, ChangeType.NEW), _snapshot(2, ChangeType.NEW)]
        subject = NotificationService._build_subject_line(snaps)
        assert "2 new" in subject

    def test_price_reduced(self):
        snaps = [_snapshot(change_type=ChangeType.PRICE_CHANGE,
                           price=300000, previous_price=350000)]
        subject = NotificationService._build_subject_line(snaps)
        assert "1 price reduced" in subject

    def test_price_increased(self):
        snaps = [_snapshot(change_type=ChangeType.PRICE_CHANGE,
                           price=400000, previous_price=350000)]
        subject = NotificationService._build_subject_line(snaps)
        assert "1 price increased" in subject

    def test_status_change(self):
        snaps = [_snapshot(change_type=ChangeType.STATUS_CHANGE)]
        subject = NotificationService._build_subject_line(snaps)
        assert "1 status change" in subject

    def test_other_change(self):
        snaps = [_snapshot(change_type=ChangeType.OTHER_CHANGE)]
        subject = NotificationService._build_subject_line(snaps)
        assert "1 other" in subject

    def test_new_but_already_sold_counts_as_sold_stc(self):
        # Regression: a brand-new listing that is already Sold STC must be
        # counted as "Sold STC" (matching the card badge), not "new".
        snaps = [
            _snapshot(1, ChangeType.NEW),
            _snapshot(2, ChangeType.NEW, status="Sold STC"),
        ]
        subject = NotificationService._build_subject_line(snaps)
        assert "1 new" in subject
        assert "1 Sold STC" in subject

    def test_status_change_to_sold_counts_as_sold_stc(self):
        snaps = [_snapshot(change_type=ChangeType.STATUS_CHANGE, status="Sold STC")]
        subject = NotificationService._build_subject_line(snaps)
        assert "1 Sold STC" in subject

    def test_price_change_on_sold_property_counts_as_sold_stc(self):
        # A sold property's price move is informational only - Sold STC must
        # outrank the price badge so the property is counted once, as sold.
        snaps = [_snapshot(change_type=ChangeType.PRICE_CHANGE, status="Sold STC",
                           price=340000, previous_price=375000)]
        subject = NotificationService._build_subject_line(snaps)
        assert "1 Sold STC" in subject
        assert "price reduced" not in subject.lower()

    def test_mixed_types(self):
        snaps = [
            _snapshot(1, ChangeType.NEW),
            _snapshot(2, ChangeType.PRICE_CHANGE, price=300000, previous_price=350000),
            _snapshot(3, ChangeType.STATUS_CHANGE),
        ]
        subject = NotificationService._build_subject_line(snaps)
        assert "Property Updates" in subject
        assert "1 new" in subject
        assert "1 price reduced" in subject
        assert "1 status change" in subject

    def test_subject_prefix(self):
        snaps = [_snapshot()]
        subject = NotificationService._build_subject_line(snaps)
        assert subject.startswith("Property Updates")
