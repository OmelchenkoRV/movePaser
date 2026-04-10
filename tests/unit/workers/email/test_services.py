"""
Test suite for email service layer

Run with pytest:
    pytest tests/workers/email/test_services.py -v
"""
import pytest
import asyncpg
from datetime import datetime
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
from db.config import DB_CONFIG

pytestmark = pytest.mark.unit


def test_smtp_provider_initialization():
    """Test SMTPProvider initialization and configuration"""
    if not SMTP_HOST or not SMTP_USERNAME or not SMTP_PASSWORD:
        pytest.skip("SMTP credentials not configured")

    smtp = SMTPProvider(
        host=SMTP_HOST,
        port=SMTP_PORT,
        username=SMTP_USERNAME,
        password=SMTP_PASSWORD,
        use_tls=SMTP_USE_TLS,
        from_email=FROM_EMAIL,
        from_name=FROM_NAME
    )

    assert smtp.host == SMTP_HOST
    assert smtp.port == SMTP_PORT
    assert smtp.username == SMTP_USERNAME
    assert smtp.from_email == FROM_EMAIL or FROM_EMAIL is None
    assert smtp.provider is not None


def test_template_service_render_property_update():
    """Test TemplateService can render property update email"""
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
        display_address='West Ewell, Epsom, Surrey',
        description='A beautiful 3 bedroom terraced house.',
        added_on='2026-04-01',
        reduced_on=None,
        created_at=datetime.now(),
        change_type=ChangeType.NEW
    )

    html = templates.render_property_updates_email(
        recipient_name='Test User',
        snapshots=[mock_snapshot],
        generated_at='2026-04-09 12:00:00'
    )

    assert html is not None
    assert len(html) > 1000
    assert 'Test User' in html
    assert '123456' in html


def test_template_service_render_price_alert():
    """Test TemplateService can render price alert email"""
    templates = TemplateService()

    html = templates.render_price_alert_email(
        property_id='123456',
        old_price=450000,
        new_price=420000,
        property_data={
            'url': 'https://www.rightmove.co.uk/properties/123456',
            'bedrooms': '3',
            'property_type': 'Terraced house',
            'display_address': 'West Ewell, Epsom, Surrey',
            'status': 'Available'
        },
        generated_at='2026-04-09 12:00:00'
    )

    assert html is not None
    assert len(html) > 1000
    assert '123456' in html
    assert 'decreased' in html


def test_template_filters():
    """Test TemplateService custom filters"""
    templates = TemplateService()

    # Test format_price
    assert templates._format_price(450000) == '+£450,000'
    assert templates._format_price(-30000) == '-£30,000'
    assert templates._format_price(None) == 'Price not available'

    # Test truncate_description
    long_desc = 'A' * 600
    truncated = templates._truncate_description(long_desc)
    assert len(truncated) == 500
    assert truncated.endswith('...')


@pytest.mark.asyncio
async def test_notification_service_initialization():
    """Test NotificationService initialization"""
    if not SMTP_HOST or not SMTP_USERNAME or not SMTP_PASSWORD:
        pytest.skip("SMTP credentials not configured")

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

        assert service.smtp is not None
        assert service.templates is not None
        assert service.prop_repo is not None
        assert service.user_repo is not None
        assert service.notif_repo is not None

    finally:
        await conn.close()


def test_notification_service_subject_builder():
    """Test NotificationService._build_subject_line()"""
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

    subject = NotificationService._build_subject_line(mock_snapshots)

    assert 'Property Updates' in subject
    assert 'new' in subject.lower()
    assert 'price change' in subject.lower()
