
"""
Email worker tasks using SendGrid or Gmail SMTP

Supports multiple email services with automatic fallback:
1. SendGrid API (preferred)
2. Gmail SMTP (fallback)
"""
import asyncio
import asyncpg
import smtplib
from datetime import datetime, timedelta
from typing import List, Dict
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart

try:
    from sendgrid import SendGridAPIClient
    from sendgrid.helpers.mail import Mail, Email, To, Content
    SENDGRID_AVAILABLE = True
except ImportError:
    SENDGRID_AVAILABLE = False

from workers.email_config import (
    SENDGRID_API_KEY,
    SMTP_HOST,
    SMTP_PORT,
    SMTP_USERNAME,
    SMTP_PASSWORD,
    SMTP_USE_TLS,
    FROM_EMAIL,
    FROM_NAME,
    NOTIFICATION_EMAILS,
    TEMPLATES,
    EMAIL_SERVICE
)
from db.config import DB_CONFIG


def send_email_via_sendgrid(to_emails: List[str], subject: str, html_content: str) -> dict:
    """
    Send email using SendGrid API

    Args:
        to_emails: List of recipient email addresses
        subject: Email subject
        html_content: HTML email body

    Returns:
        dict with status and message
    """
    if not SENDGRID_AVAILABLE:
        print("[EMAIL ERROR] SendGrid library not installed")
        return {"status": "error", "message": "SendGrid not available"}

    if not SENDGRID_API_KEY:
        print("[EMAIL ERROR] SENDGRID_API_KEY not set")
        return {"status": "error", "message": "SendGrid API key not configured"}

    if not to_emails:
        print("[EMAIL ERROR] No recipient emails provided")
        return {"status": "error", "message": "No recipients"}

    try:
        message = Mail(
            from_email=Email(FROM_EMAIL, FROM_NAME),
            to_emails=[To(email) for email in to_emails],
            subject=subject,
            html_content=Content("text/html", html_content)
        )

        sg = SendGridAPIClient(SENDGRID_API_KEY)
        response = sg.send(message)

        print(f"[EMAIL-SENDGRID] Sent to {len(to_emails)} recipients: {subject}")
        print(f"[EMAIL-SENDGRID] Status code: {response.status_code}")

        return {
            "status": "success",
            "service": "sendgrid",
            "status_code": response.status_code,
            "recipients": len(to_emails)
        }

    except Exception as e:
        print(f"[EMAIL-SENDGRID ERROR] Failed to send email: {e}")
        return {"status": "error", "service": "sendgrid", "message": str(e)}


def send_email_via_smtp(to_emails: List[str], subject: str, html_content: str) -> dict:
    """
    Send email using SMTP (Gmail, Outlook, Yahoo, or any SMTP server)

    Args:
        to_emails: List of recipient email addresses
        subject: Email subject
        html_content: HTML email body

    Returns:
        dict with status and message
    """
    if not SMTP_HOST or not SMTP_USERNAME or not SMTP_PASSWORD:
        print("[EMAIL ERROR] SMTP credentials not configured")
        print("[EMAIL] Required: SMTP_HOST, SMTP_USERNAME, SMTP_PASSWORD")
        return {"status": "error", "message": "SMTP credentials not configured"}

    if not to_emails:
        print("[EMAIL ERROR] No recipient emails provided")
        return {"status": "error", "message": "No recipients"}

    # Detect SMTP provider for better logging
    smtp_provider = "SMTP"
    if "gmail" in SMTP_HOST.lower():
        smtp_provider = "GMAIL"
    elif "outlook" in SMTP_HOST.lower() or "office365" in SMTP_HOST.lower():
        smtp_provider = "OUTLOOK"
    elif "yahoo" in SMTP_HOST.lower():
        smtp_provider = "YAHOO"

    try:
        # Create message
        msg = MIMEMultipart('alternative')
        msg['Subject'] = subject
        msg['From'] = f"{FROM_NAME} <{SMTP_USERNAME}>"
        msg['To'] = ', '.join(to_emails)

        # Attach HTML content
        html_part = MIMEText(html_content, 'html')
        msg.attach(html_part)

        # Connect to SMTP server
        print(f"[EMAIL-{smtp_provider}] Connecting to {SMTP_HOST}:{SMTP_PORT}")
        server = smtplib.SMTP(SMTP_HOST, SMTP_PORT)

        if SMTP_USE_TLS:
            server.starttls()

        # Login and send
        server.login(SMTP_USERNAME, SMTP_PASSWORD)
        server.sendmail(SMTP_USERNAME, to_emails, msg.as_string())
        server.quit()

        print(f"[EMAIL-{smtp_provider}] Sent to {len(to_emails)} recipients: {subject}")

        return {
            "status": "success",
            "service": "smtp",
            "provider": smtp_provider.lower(),
            "recipients": len(to_emails)
        }

    except smtplib.SMTPAuthenticationError as e:
        print(f"[EMAIL-{smtp_provider} ERROR] Authentication failed: {e}")
        if "gmail" in SMTP_HOST.lower():
            print(f"[EMAIL-{smtp_provider}] Gmail requires App Password (not regular password)")
            print(f"[EMAIL-{smtp_provider}] Generate at: https://myaccount.google.com/apppasswords")
        elif "outlook" in SMTP_HOST.lower() or "office365" in SMTP_HOST.lower():
            print(f"[EMAIL-{smtp_provider}] Try your regular Outlook/Hotmail password")
            print(f"[EMAIL-{smtp_provider}] Or use smtp.office365.com:587 if you have Office 365")
        return {"status": "error", "service": "smtp", "message": f"Authentication failed: {e}"}

    except Exception as e:
        print(f"[EMAIL-{smtp_provider} ERROR] Failed to send email: {e}")
        return {"status": "error", "service": "smtp", "message": str(e)}


def send_email_smart(to_emails: List[str], subject: str, html_content: str) -> dict:
    """
    Smart email sender - automatically chooses between SendGrid and SMTP

    Priority:
    1. SendGrid (if API key configured)
    2. SMTP (if credentials configured) - works with Gmail, Outlook, Yahoo, etc.
    3. Error (no service configured)

    Args:
        to_emails: List of recipient email addresses
        subject: Email subject
        html_content: HTML email body

    Returns:
        dict with status and message
    """
    if not to_emails:
        print("[EMAIL ERROR] No recipient emails provided")
        return {"status": "error", "message": "No recipients"}

    print(f"[EMAIL] Using service: {EMAIL_SERVICE}")

    if EMAIL_SERVICE == 'sendgrid':
        return send_email_via_sendgrid(to_emails, subject, html_content)
    elif EMAIL_SERVICE == 'smtp':
        return send_email_via_smtp(to_emails, subject, html_content)
    else:
        print("[EMAIL ERROR] No email service configured")
        print("[EMAIL] Configure either:")
        print("[EMAIL]   - SendGrid: Set SENDGRID_API_KEY")
        print("[EMAIL]   - SMTP: Set SMTP_HOST, SMTP_USERNAME, SMTP_PASSWORD")
        return {
            "status": "error",
            "message": "No email service configured (need SendGrid or SMTP credentials)"
        }


def format_property_html(property_data: dict) -> str:
    """
    Format a single property as HTML with two-column layout

    Args:
        property_data: Property dict from database

    Returns:
        HTML string
    """
    price_str = f"£{property_data['price']:,}" if property_data['price'] else "Price not available"
    bedrooms_str = f"{property_data['bedrooms']} bed" if property_data['bedrooms'] else "Bedrooms N/A"
    property_type = property_data.get('property_type') or 'Unknown type'

    # Use display_address from addresses table
    location = property_data.get('display_address') or 'Location not available'

    # Determine Added on or Reduced on
    date_label = ""
    date_value = ""
    if property_data.get('reduced_on'):
        date_label = "Reduced on:"
        date_value = property_data['reduced_on']
    elif property_data.get('added_on'):
        date_label = "Added on:"
        date_value = property_data['added_on']

    # Get description (truncate if too long for email)
    description = property_data.get('description') or 'No description available'
    if len(description) > 500:
        description = description[:497] + "..."

    return f"""
    <div style="border: 1px solid #ddd; padding: 15px; margin-bottom: 20px; border-radius: 5px;
                display: table; width: 100%; background-color: #fafafa;">
        <div style="display: table-row;">
            <!-- Left column: Property info (35%) -->
            <div style="display: table-cell; width: 35%; vertical-align: top; padding-right: 15px;
                        border-right: 2px solid #e0e0e0;">
                <h3 style="margin-top: 0; font-size: 18px;">
                    <a href="{property_data['url']}" style="color: #0066cc; text-decoration: none;">
                        {price_str} - {bedrooms_str} {property_type}
                    </a>
                </h3>
                <p style="margin: 8px 0; font-size: 13px; line-height: 1.6;">
                    <strong>Property ID:</strong> {property_data['property_id']}<br>
                    <strong>Location:</strong> {location}<br>
                    {f'<strong>{date_label}</strong> {date_value}<br>' if date_label else ''}
                </p>
                <p style="margin: 12px 0 0 0;">
                    <a href="{property_data['url']}"
                       style="background-color: #0066cc; color: white; padding: 8px 16px;
                              text-decoration: none; border-radius: 3px; display: inline-block;
                              font-size: 13px;">
                        View on Rightmove
                    </a>
                </p>
            </div>

            <!-- Right column: Description (65%) -->
            <div style="display: table-cell; width: 65%; vertical-align: top; padding-left: 15px;">
                <h4 style="margin-top: 0; margin-bottom: 8px; color: #555; font-size: 14px;">
                    Property Description
                </h4>
                <p style="margin: 0; font-size: 13px; line-height: 1.7; color: #444; text-align: justify;">
                    {description}
                </p>
            </div>
        </div>
    </div>
    """


def send_email(to: str, subject: str, body: str):
    """
    Send a basic email.

    Args:
        to: Recipient email address (comma-separated for multiple)
        subject: Email subject
        body: Email body (HTML)
    """
    to_emails = [email.strip() for email in to.split(',')]
    return send_email_smart(to_emails, subject, body)


async def get_unsent_snapshots_for_user(user_id: int, hours: int = 24):
    """
    Get property snapshots not yet notified to this specific user
    Includes new properties AND changed properties (price, status, etc.)

    Args:
        user_id: User ID to check notifications for
        hours: Look back N hours for snapshots

    Returns:
        List of snapshot dicts with change_type indicators
    """
    conn = await asyncpg.connect(**DB_CONFIG)

    try:
        cutoff_time = datetime.now() - timedelta(hours=hours)

        snapshots = await conn.fetch("""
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
            -- Get previous snapshot for this property (if exists)
            LEFT JOIN LATERAL (
                SELECT id, price, status_id
                FROM properties
                WHERE property_id = p.property_id
                  AND created_at < p.created_at
                ORDER BY created_at DESC
                LIMIT 1
            ) prev ON true
            LEFT JOIN statuses prev_st ON prev.status_id = prev_st.id
            -- Check if user was already notified about this snapshot
            LEFT JOIN user_notifications un
              ON un.property_snapshot_id = p.id
              AND un.user_id = $1
            WHERE un.user_id IS NULL  -- Not yet notified
              AND p.created_at >= $2
            ORDER BY p.created_at DESC
        """, user_id, cutoff_time)

        return [dict(s) for s in snapshots]

    finally:
        await conn.close()


async def mark_snapshots_as_notified(user_id: int, snapshot_ids: list, email_subject: str = None, email_html: str = None):
    """
    Record that user was notified about these snapshots

    Uses email_batches table to store HTML content once per batch, avoiding duplication.

    Args:
        user_id: User ID
        snapshot_ids: List of property snapshot IDs (properties.id)
        email_subject: Email subject line (optional, for audit)
        email_html: Full HTML email content (optional, for audit)
    """
    conn = await asyncpg.connect(**DB_CONFIG)

    try:
        email_batch_id = None

        # Create email batch if we have email content (stores HTML once)
        if email_subject or email_html:
            email_batch_id = await conn.fetchval("""
                INSERT INTO email_batches (user_id, subject, html_content, snapshot_count, delivery_status)
                VALUES ($1, $2, $3, $4, 'sent')
                RETURNING id
            """, user_id, email_subject, email_html, len(snapshot_ids))

        # Link all snapshots to this batch (no HTML duplication!)
        for snapshot_id in snapshot_ids:
            await conn.execute("""
                INSERT INTO user_notifications (user_id, property_snapshot_id, delivery_status, email_batch_id)
                VALUES ($1, $2, 'sent', $3)
                ON CONFLICT (user_id, property_snapshot_id) DO NOTHING
            """, user_id, snapshot_id, email_batch_id)

    finally:
        await conn.close()


def format_property_with_changes(snapshot: dict) -> str:
    """
    Format property HTML with change indicators (NEW, PRICE REDUCED, etc.)

    Args:
        snapshot: Property snapshot dict with change_type

    Returns:
        HTML string
    """
    change_type = snapshot.get('change_type', 'new')

    # Build change badge
    badge = ""
    if change_type == 'new':
        badge = '<span style="background: #28a745; color: white; padding: 4px 8px; border-radius: 3px; font-size: 12px; font-weight: bold;">NEW</span>'
    elif change_type == 'price_change':
        old_price = snapshot.get('previous_price')
        new_price = snapshot.get('price')
        if old_price and new_price:
            if new_price < old_price:
                badge = f'<span style="background: #dc3545; color: white; padding: 4px 8px; border-radius: 3px; font-size: 12px; font-weight: bold;">PRICE REDUCED (was £{old_price:,})</span>'
            else:
                badge = f'<span style="background: #ffc107; color: black; padding: 4px 8px; border-radius: 3px; font-size: 12px; font-weight: bold;">PRICE INCREASED (was £{old_price:,})</span>'
    elif change_type == 'status_change':
        prev_status = snapshot.get('previous_status', 'Unknown')
        curr_status = snapshot.get('status', 'Unknown')
        badge = f'<span style="background: #17a2b8; color: white; padding: 4px 8px; border-radius: 3px; font-size: 12px; font-weight: bold;">STATUS: {curr_status} (was {prev_status})</span>'
    else:
        badge = '<span style="background: #6c757d; color: white; padding: 4px 8px; border-radius: 3px; font-size: 12px; font-weight: bold;">UPDATED</span>'

    price_str = f"£{snapshot['price']:,}" if snapshot.get('price') else "Price not available"
    bedrooms_str = f"{snapshot['bedrooms']} bed" if snapshot.get('bedrooms') else "Bedrooms N/A"
    property_type = snapshot.get('property_type') or 'Unknown type'
    location = snapshot.get('display_address') or 'Location not available'
    status = snapshot.get('status') or 'Status unknown'

    # Determine date label
    date_label = ""
    date_value = ""
    if snapshot.get('reduced_on'):
        date_label = "Reduced on:"
        date_value = snapshot['reduced_on']
    elif snapshot.get('added_on'):
        date_label = "Added on:"
        date_value = snapshot['added_on']

    description = snapshot.get('description') or 'No description available'
    if len(description) > 500:
        description = description[:497] + "..."

    return f"""
    <div style="border: 1px solid #ddd; padding: 15px; margin-bottom: 20px; border-radius: 5px;
                display: table; width: 100%; background-color: #fafafa;">
        <div style="margin-bottom: 10px;">{badge}</div>
        <div style="display: table-row;">
            <!-- Left column: Property info (35%) -->
            <div style="display: table-cell; width: 35%; vertical-align: top; padding-right: 15px;
                        border-right: 2px solid #e0e0e0;">
                <h3 style="margin-top: 0; font-size: 18px;">
                    <a href="{snapshot['url']}" style="color: #0066cc; text-decoration: none;">
                        {price_str} - {bedrooms_str} {property_type}
                    </a>
                </h3>
                <p style="margin: 8px 0; font-size: 13px; line-height: 1.6;">
                    <strong>Property ID:</strong> {snapshot['property_id']}<br>
                    <strong>Location:</strong> {location}<br>
                    <strong>Status:</strong> {status}<br>
                    {f'<strong>{date_label}</strong> {date_value}<br>' if date_label else ''}
                </p>
                <p style="margin: 12px 0 0 0;">
                    <a href="{snapshot['url']}"
                       style="background-color: #0066cc; color: white; padding: 8px 16px;
                              text-decoration: none; border-radius: 3px; display: inline-block;
                              font-size: 13px;">
                        View on Rightmove
                    </a>
                </p>
            </div>

            <!-- Right column: Description (65%) -->
            <div style="display: table-cell; width: 65%; vertical-align: top; padding-left: 15px;">
                <h4 style="margin-top: 0; margin-bottom: 8px; color: #555; font-size: 14px;">
                    Property Description
                </h4>
                <p style="margin: 0; font-size: 13px; line-height: 1.7; color: #444; text-align: justify;">
                    {description}
                </p>
            </div>
        </div>
    </div>
    """


def send_new_snapshots_notification(minutes: int = 60):
    """
    Send email notification about new property snapshots to each user
    Uses user_notifications table to track which snapshots each user has seen

    Args:
        minutes: Look for snapshots added in the last N minutes (default: 60)
    """
    async def _get_recipients():
        conn = await asyncpg.connect(**DB_CONFIG)
        try:
            recipients = await conn.fetch("""
                SELECT id, email, name
                FROM users
                WHERE send_notification = true
                  AND is_active = true
                ORDER BY email
            """)
            return [dict(r) for r in recipients]
        finally:
            await conn.close()

    # Get recipients
    try:
        recipients = asyncio.run(_get_recipients())
    except RuntimeError as e:
        if "This event loop is already running" in str(e):
            import nest_asyncio
            nest_asyncio.apply()
            recipients = asyncio.run(_get_recipients())
        else:
            raise

    if not recipients:
        # Fallback to old behavior if no users configured
        print(f"[EMAIL] No users with send_notification=true. Skipping per-user notification tracking.")
        return {"status": "no_recipients", "count": 0}

    hours = minutes / 60
    total_sent = 0
    total_snapshots_sent = 0

    # Send per user
    for user in recipients:
        # Get unsent snapshots for this user
        try:
            unsent = asyncio.run(get_unsent_snapshots_for_user(
                user_id=user['id'],
                hours=hours
            ))
        except RuntimeError as e:
            if "This event loop is already running" in str(e):
                import nest_asyncio
                nest_asyncio.apply()
                unsent = asyncio.run(get_unsent_snapshots_for_user(
                    user_id=user['id'],
                    hours=hours
                ))
            else:
                raise

        if not unsent:
            print(f"[EMAIL] No new snapshots for {user['email']}")
            continue

        # Group by change type for summary
        new_count = len([s for s in unsent if s['change_type'] == 'new'])
        price_change_count = len([s for s in unsent if s['change_type'] == 'price_change'])
        status_change_count = len([s for s in unsent if s['change_type'] == 'status_change'])
        other_count = len([s for s in unsent if s['change_type'] == 'other_change'])

        # Build subject
        subject_parts = []
        if new_count > 0:
            subject_parts.append(f"{new_count} new")
        if price_change_count > 0:
            subject_parts.append(f"{price_change_count} price change{'s' if price_change_count > 1 else ''}")
        if status_change_count > 0:
            subject_parts.append(f"{status_change_count} status update{'s' if status_change_count > 1 else ''}")
        if other_count > 0:
            subject_parts.append(f"{other_count} update{'s' if other_count > 1 else ''}")

        subject = f"Property Updates - {', '.join(subject_parts)}"

        # Build email HTML
        properties_html = "".join([format_property_with_changes(s) for s in unsent])

        html_content = f"""
        <html>
        <head>
            <style>
                body {{ font-family: Arial, sans-serif; line-height: 1.6; color: #333; }}
                .header {{ background-color: #0066cc; color: white; padding: 20px; text-align: center; }}
                .content {{ padding: 20px; }}
                .footer {{ background-color: #f5f5f5; padding: 15px; text-align: center; font-size: 12px; color: #666; }}
            </style>
        </head>
        <body>
            <div class="header">
                <h1>Property Updates</h1>
                <p>{len(unsent)} properties with updates</p>
            </div>
            <div class="content">
                <p>Hello {user.get('name', user['email'])},</p>
                <p>Here are your property updates from Rightmove:</p>
                {properties_html}
            </div>
            <div class="footer">
                <p>This is an automated notification from your Rightmove Property Scraper.</p>
                <p>Generated at {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}</p>
            </div>
        </body>
        </html>
        """

        # Send email to this user
        result = send_email_smart([user['email']], subject, html_content)

        if result['status'] == 'success':
            # Mark snapshots as notified for this user (with email content for audit)
            snapshot_ids = [s['snapshot_id'] for s in unsent]
            try:
                asyncio.run(mark_snapshots_as_notified(
                    user_id=user['id'],
                    snapshot_ids=snapshot_ids,
                    email_subject=subject,
                    email_html=html_content
                ))
            except RuntimeError as e:
                if "This event loop is already running" in str(e):
                    import nest_asyncio
                    nest_asyncio.apply()
                    asyncio.run(mark_snapshots_as_notified(
                        user_id=user['id'],
                        snapshot_ids=snapshot_ids,
                        email_subject=subject,
                        email_html=html_content
                    ))
                else:
                    raise

            total_sent += 1
            total_snapshots_sent += len(unsent)
            print(f"[EMAIL] Sent to {user['email']}: {len(unsent)} snapshots ({new_count} new, {price_change_count} price, {status_change_count} status, {other_count} other)")
        else:
            print(f"[EMAIL] Failed to send to {user['email']}: {result.get('message', 'Unknown error')}")

    return {
        "status": "success",
        "recipients_sent": total_sent,
        "total_recipients": len(recipients),
        "total_snapshots": total_snapshots_sent
    }


def send_price_alert(property_id: str, old_price: int, new_price: int):
    """
    Send price change alert email.

    Args:
        property_id: ID of the property
        old_price: Previous price
        new_price: New price
    """
    async def _get_data():
        conn = await asyncpg.connect(**DB_CONFIG)
        try:
            prop = await conn.fetchrow("""
                SELECT
                    p.property_id,
                    'https://www.rightmove.co.uk/properties/' || p.property_id as url,
                    p.price,
                    p.bedrooms,
                    pt.name as property_type
                FROM properties p
                LEFT JOIN property_types pt ON p.property_type_id = pt.id
                WHERE p.property_id = $1
                ORDER BY p.created_at DESC
                LIMIT 1
            """, property_id)

            # Get notification recipients from users table
            recipients = await conn.fetch("""
                SELECT email, name
                FROM users
                WHERE send_notification = true
                  AND is_active = true
                ORDER BY email
            """)

            return dict(prop) if prop else None, [dict(r) for r in recipients]
        finally:
            await conn.close()

    try:
        property_data, recipients = asyncio.run(_get_data())
    except RuntimeError as e:
        if "This event loop is already running" in str(e):
            import nest_asyncio
            nest_asyncio.apply()
            property_data, recipients = asyncio.run(_get_data())
        else:
            raise

    if not property_data:
        print(f"[EMAIL] Property {property_id} not found")
        return {"status": "property_not_found"}

    # Use recipients from users table, fallback to NOTIFICATION_EMAILS if no users configured
    recipient_emails = [r['email'] for r in recipients]
    if not recipient_emails:
        # Fallback to hardcoded emails if no users have notifications enabled
        if NOTIFICATION_EMAILS:
            recipient_emails = NOTIFICATION_EMAILS
            print(f"[EMAIL] No users with send_notification=true. Using hardcoded NOTIFICATION_EMAILS")
        else:
            print(f"[EMAIL] No notification recipients configured")
            return {"status": "no_recipients"}
    else:
        print(f"[EMAIL] Sending price alert to {len(recipient_emails)} users from database")

    price_change = new_price - old_price
    change_direction = "increased" if price_change > 0 else "decreased"
    change_color = "red" if price_change > 0 else "green"

    subject = TEMPLATES['price_alert']['subject'].format(property_id=property_id)

    html_content = f"""
    <html>
    <head>
        <style>
            body {{ font-family: Arial, sans-serif; line-height: 1.6; color: #333; }}
            .header {{ background-color: #ff9900; color: white; padding: 20px; text-align: center; }}
            .content {{ padding: 20px; }}
            .price-change {{ font-size: 24px; font-weight: bold; color: {change_color}; }}
        </style>
    </head>
    <body>
        <div class="header">
            <h1>Price Change Alert</h1>
        </div>
        <div class="content">
            <h2>Property {property_id}</h2>
            <p class="price-change">
                Price {change_direction}: £{old_price:,} → £{new_price:,}
                ({price_change:+,})
            </p>
            <p>
                <strong>Location:</strong> {property_data.get('postcode', 'N/A')}, {property_data.get('county', 'N/A')}<br>
                <strong>Type:</strong> {property_data.get('bedrooms', 'N/A')} bed {property_data.get('property_type', 'N/A')}
            </p>
            <p>
                <a href="{property_data['url']}"
                   style="background-color: #0066cc; color: white; padding: 10px 20px;
                          text-decoration: none; border-radius: 3px; display: inline-block;">
                    View Property
                </a>
            </p>
        </div>
    </body>
    </html>
    """

    return send_email_smart(recipient_emails, subject, html_content)


def send_daily_digest():
    """
    Send daily digest of new properties added in the last 24 hours.
    """
    return send_new_snapshots_notification(minutes=24 * 60)
