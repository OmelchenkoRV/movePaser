"""
Test script for service layer

Run this to verify services work correctly before full refactoring.

Usage:
    python -m workers.email.test_services
"""
import asyncio
import asyncpg
from datetime import datetime
from pathlib import Path
from db.config import DB_CONFIG
from workers.email_config import (
    SMTP_HOST, SMTP_PORT, SMTP_USERNAME, SMTP_PASSWORD,
    SMTP_USE_TLS, FROM_EMAIL, FROM_NAME
)
from workers.email import (
    SMTPProvider,
    TemplateService,
    NotificationService,
    PropertySnapshot,
    ChangeType
)


def test_smtp_provider():
    """Test SMTPProvider initialization and configuration"""
    print("\n1. Testing SMTPProvider...")

    if not SMTP_HOST or not SMTP_USERNAME or not SMTP_PASSWORD:
        print("   [SKIP] SMTP credentials not configured")
        return True

    smtp = SMTPProvider(
        host=SMTP_HOST,
        port=SMTP_PORT,
        username=SMTP_USERNAME,
        password=SMTP_PASSWORD,
        use_tls=SMTP_USE_TLS,
        from_email=FROM_EMAIL,
        from_name=FROM_NAME
    )

    print(f"   [OK] SMTPProvider initialized")
    print(f"   [OK] Provider: {smtp.provider}")
    print(f"   [OK] Host: {smtp.host}:{smtp.port}")
    print(f"   [OK] From: {smtp.from_name} <{smtp.from_email}>")
    print(f"   [INFO] Not sending test email to avoid spam")

    return True


def test_template_service():
    """Test TemplateService rendering"""
    print("\n2. Testing TemplateService...")

    templates = TemplateService()

    # Create mock snapshot
    mock_snapshot = PropertySnapshot(
        snapshot_id=1,
        property_id='123456',
        url='https://www.rightmove.co.uk/properties/123456',
        price=450000,
        bedrooms='3',
        property_type='Terraced house',
        offer_type='For sale',
        status='Available',
        display_address='West Ewell, Epsom, Surrey, KT19 9DG',
        description='A beautiful 3 bedroom terraced house in the heart of Epsom.',
        added_on='2026-04-01',
        reduced_on=None,
        created_at=datetime.now(),
        change_type=ChangeType.NEW
    )

    # Test property_update_email rendering
    html = templates.render_property_updates_email(
        recipient_name='Test User',
        snapshots=[mock_snapshot],
        generated_at='2026-04-09 12:00:00'
    )

    print(f"   [OK] property_update_email rendered ({len(html)} chars)")

    # Test price_alert_email rendering
    html2 = templates.render_price_alert_email(
        property_id='123456',
        old_price=450000,
        new_price=420000,
        property_data={
            'url': 'https://www.rightmove.co.uk/properties/123456',
            'bedrooms': '3',
            'property_type': 'Terraced house',
            'display_address': 'West Ewell, Epsom, Surrey, KT19 9DG',
            'status': 'Available'
        },
        generated_at='2026-04-09 12:00:00'
    )

    print(f"   [OK] price_alert_email rendered ({len(html2)} chars)")

    # Test custom filters
    assert templates._format_price(450000) == '+£450,000'
    assert templates._format_price(-30000) == '-£30,000'
    assert templates._format_price(None) == 'Price not available'
    print(f"   [OK] format_price filter works correctly")

    long_desc = 'A' * 600
    truncated = templates._truncate_description(long_desc)
    assert len(truncated) == 500
    assert truncated.endswith('...')
    print(f"   [OK] truncate_description filter works correctly")

    return True


async def test_notification_service():
    """Test NotificationService structure"""
    print("\n3. Testing NotificationService...")

    if not SMTP_HOST or not SMTP_USERNAME or not SMTP_PASSWORD:
        print("   [SKIP] SMTP credentials not configured")
        return True

    conn = await asyncpg.connect(**DB_CONFIG)

    try:
        smtp = SMTPProvider(
            host=SMTP_HOST,
            port=SMTP_PORT,
            username=SMTP_USERNAME,
            password=SMTP_PASSWORD,
            use_tls=SMTP_USE_TLS,
            from_email=FROM_EMAIL,
            from_name=FROM_NAME
        )

        templates = TemplateService()

        service = NotificationService(
            smtp_provider=smtp,
            template_service=templates,
            conn=conn
        )

        print(f"   [OK] NotificationService initialized")
        print(f"   [OK] Has SMTP provider: {service.smtp is not None}")
        print(f"   [OK] Has template service: {service.templates is not None}")
        print(f"   [OK] Has property repository: {service.prop_repo is not None}")
        print(f"   [OK] Has user repository: {service.user_repo is not None}")
        print(f"   [OK] Has notification repository: {service.notif_repo is not None}")

        # Test subject line builder
        mock_snapshots = [
            PropertySnapshot(
                snapshot_id=1, property_id='1', url='', price=450000,
                bedrooms='3', property_type='House', offer_type='For sale',
                status='Available', display_address='Test', description='',
                added_on=None, reduced_on=None, created_at=datetime.now(),
                change_type=ChangeType.NEW
            ),
            PropertySnapshot(
                snapshot_id=2, property_id='2', url='', price=420000,
                bedrooms='2', property_type='Flat', offer_type='For sale',
                status='Available', display_address='Test', description='',
                added_on=None, reduced_on=None, created_at=datetime.now(),
                change_type=ChangeType.PRICE_CHANGE, previous_price=450000
            ),
        ]

        subject = service._build_subject_line(mock_snapshots)
        assert 'new' in subject.lower()
        assert 'price change' in subject.lower()
        print(f"   [OK] Subject line builder works: '{subject}'")

        print(f"   [INFO] Not calling send_property_updates() to avoid sending emails")

    finally:
        await conn.close()

    return True


async def test_all_services():
    """Run all service tests"""
    print("Testing email service layer...")
    print("=" * 60)

    try:
        # Test 1: SMTP Provider
        if not test_smtp_provider():
            return False

        # Test 2: Template Service
        if not test_template_service():
            return False

        # Test 3: Notification Service
        if not await test_notification_service():
            return False

        print("\n" + "=" * 60)
        print("[OK] All service tests passed!")
        print("\nService layer is ready for Phase 5 (Entry Points)")

        return True

    except Exception as e:
        print(f"\n[ERROR] Test failed: {e}")
        import traceback
        traceback.print_exc()
        return False


if __name__ == "__main__":
    success = asyncio.run(test_all_services())
    exit(0 if success else 1)
