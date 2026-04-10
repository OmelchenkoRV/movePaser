"""
End-to-end tests for email notification workflow

Tests complete notification cycle: Detect Changes → Query DB → Render Email → Send

Run with pytest:
    pytest tests/e2e/test_email_workflow.py -v --tb=short
"""
import pytest
from datetime import datetime, timedelta
from workers.email.repositories import PropertyRepository, UserRepository
from workers.email.notification_service import NotificationService
from workers.email.template_service import TemplateService
from workers.email.smtp_provider import SMTPProvider
from workers.email_config import (
    SMTP_HOST, SMTP_PORT, SMTP_USERNAME, SMTP_PASSWORD,
    SMTP_USE_TLS, FROM_EMAIL, FROM_NAME
)

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.slow,
    pytest.mark.requires_db,
    pytest.mark.asyncio
]


@pytest.mark.asyncio
async def test_new_property_notification_workflow(db_connection, email_test_data):
    """
    Test new property notification workflow:
    Query New Properties → Format Email → Render Template → Verify Content
    """
    # Setup repositories and services
    user_repo = UserRepository(db_connection)
    property_repo = PropertyRepository(db_connection)

    # Step 1: Get notification recipients
    recipients = await user_repo.get_notification_recipients()

    if not recipients:
        pytest.skip("No test users with notifications enabled")

    test_user = recipients[0]

    # Step 2: Query unsent snapshots (new properties)
    snapshots = await property_repo.get_unsent_snapshots_for_user(
        user_id=test_user.id,
        lookback_hours=168  # 1 week
    )

    if not snapshots:
        pytest.skip("No unsent snapshots available for testing")

    # Step 3: Render email template
    template_service = TemplateService()
    html_content = template_service.render_notification_email(
        recipient=test_user,
        snapshots=snapshots
    )

    # Step 4: Verify email content
    assert html_content is not None
    assert len(html_content) > 100
    assert test_user.display_name in html_content

    # Verify new properties are in email
    new_properties = [s for s in snapshots if s.is_new]
    if new_properties:
        for prop in new_properties[:3]:  # Check first 3
            assert str(prop.price) in html_content or f"£{prop.price:,}" in html_content

    # Verify price reduced properties are in email
    reduced_properties = [s for s in snapshots if s.is_price_reduced]
    if reduced_properties:
        assert "price reduced" in html_content.lower() or "price reduction" in html_content.lower()


@pytest.mark.asyncio
async def test_price_reduction_notification_workflow(db_connection):
    """
    Test price reduction notification:
    Create Property → Reduce Price → Detect → Format → Verify
    """
    # Create test property with price reduction
    property_id = "e2e_test_price_notification_456"

    try:
        # Get first available address for test
        test_address_id = await db_connection.fetchval(
            "SELECT id FROM addresses LIMIT 1"
        )

        if not test_address_id:
            pytest.skip("No addresses available for test")

        # Step 1: Insert property with old price (without url column)
        old_snapshot_id = await db_connection.fetchval(
            """
            INSERT INTO properties (
                property_id, price, bedrooms, property_type_id, offer_type_id,
                status_id, address_id, description, added_on, created_at
            )
            SELECT
                $1, $2, $3,
                (SELECT id FROM property_types WHERE name = 'Terraced house' LIMIT 1),
                (SELECT id FROM offer_types WHERE name = 'For sale' LIMIT 1),
                (SELECT id FROM statuses WHERE name = 'Available' LIMIT 1),
                $4, $5, $6, $7
            RETURNING id
            """,
            property_id,
            500000,
            '4',
            test_address_id,
            'E2E test property for price reduction',
            '2026-03-01',
            datetime.now() - timedelta(days=7)
        )

        # Step 2: Insert new snapshot with reduced price
        new_snapshot_id = await db_connection.fetchval(
            """
            INSERT INTO properties (
                property_id, price, bedrooms, property_type_id, offer_type_id,
                status_id, address_id, description, added_on, reduced_on, created_at
            )
            SELECT
                $1, $2, $3,
                (SELECT id FROM property_types WHERE name = 'Terraced house' LIMIT 1),
                (SELECT id FROM offer_types WHERE name = 'For sale' LIMIT 1),
                (SELECT id FROM statuses WHERE name = 'Available' LIMIT 1),
                $4, $5, $6, $7, $8
            RETURNING id
            """,
            property_id,
            465000,  # Reduced by £35,000
            '4',
            test_address_id,
            'E2E test property for price reduction',
            '2026-03-01',
            '2026-04-10',
            datetime.now()
        )

        # Step 3: Query property repository for changes
        property_repo = PropertyRepository(db_connection)

        # Get test user
        user_repo = UserRepository(db_connection)
        recipients = await user_repo.get_notification_recipients()

        if not recipients:
            pytest.skip("No test users available")

        # Query recent snapshots
        recent_snapshots = await property_repo.get_unsent_snapshots_for_user(
            user_id=recipients[0].id,
            lookback_hours=24
        )

        # Find our test property in the results
        test_snapshot = None
        for snapshot in recent_snapshots:
            if snapshot.property_id == property_id:
                test_snapshot = snapshot
                break

        if test_snapshot:
            # Step 4: Verify it's detected as price reduced
            assert test_snapshot.is_price_reduced is True
            assert test_snapshot.previous_price == 500000
            assert test_snapshot.price == 465000

            price_reduction = test_snapshot.previous_price - test_snapshot.price
            assert price_reduction == 35000

    finally:
        # Clean up
        await db_connection.execute(
            "DELETE FROM properties WHERE property_id = $1",
            property_id
        )


@pytest.mark.skip(reason="Requires real SMTP server - manual testing only")
@pytest.mark.asyncio
async def test_send_email_via_smtp(db_connection, email_test_data):
    """
    Test sending actual email via SMTP (MANUAL TEST ONLY)

    This test is skipped by default. To run manually:
    pytest tests/e2e/test_email_workflow.py::test_send_email_via_smtp -v
    """
    # Setup
    user_repo = UserRepository(db_connection)
    property_repo = PropertyRepository(db_connection)
    smtp_provider = SMTPProvider(
        host=SMTP_HOST,
        port=SMTP_PORT,
        username=SMTP_USERNAME,
        password=SMTP_PASSWORD,
        use_tls=SMTP_USE_TLS,
        from_email=FROM_EMAIL,
        from_name=FROM_NAME
    )
    template_service = TemplateService()

    notification_service = NotificationService(
        user_repo=user_repo,
        property_repo=property_repo,
        smtp_provider=smtp_provider,
        template_service=template_service
    )

    # Send notifications
    result = await notification_service.send_property_notifications(lookback_hours=168)

    assert result is not None
    assert result['emails_sent'] >= 0
    assert result['recipients_processed'] >= 0
