"""
Email configuration for SMTP services

Supports SMTP email providers: Gmail, Outlook, Yahoo, Ionos, or any SMTP server
"""
import os

# ===== SMTP Configuration (Gmail, Outlook, Yahoo, Ionos, etc.) =====

SMTP_HOST = os.getenv('SMTP_HOST', '')  # e.g., smtp.gmail.com or smtp-mail.outlook.com
SMTP_PORT = int(os.getenv('SMTP_PORT', '587'))
SMTP_USERNAME = os.getenv('SMTP_USERNAME', '')  # Your email address
SMTP_PASSWORD = os.getenv('SMTP_PASSWORD', '')  # Password or App Password
SMTP_USE_TLS = os.getenv('SMTP_USE_TLS', 'true').lower() == 'true'

# Legacy Gmail-specific settings (for backward compatibility)
GMAIL_ADDRESS = os.getenv('GMAIL_ADDRESS', '')
GMAIL_APP_PASSWORD = os.getenv('GMAIL_APP_PASSWORD', '')

# Auto-migrate Gmail settings to generic SMTP if set
if GMAIL_ADDRESS and GMAIL_APP_PASSWORD and not SMTP_HOST:
    SMTP_HOST = 'smtp.gmail.com'
    SMTP_USERNAME = GMAIL_ADDRESS
    SMTP_PASSWORD = GMAIL_APP_PASSWORD

# ===== Common Email Settings =====
FROM_EMAIL = os.getenv('FROM_EMAIL', SMTP_USERNAME or 'noreply@example.com')
FROM_NAME = os.getenv('FROM_NAME', 'Rightmove Property Scraper')

# Notification recipients (comma-separated)
NOTIFICATION_EMAILS = os.getenv('NOTIFICATION_EMAILS', '').split(',') if os.getenv('NOTIFICATION_EMAILS') else []

# Email templates
TEMPLATES = {
    'new_snapshots': {
        'subject': 'New Property Snapshots - {count} properties added',
    },
    'price_alert': {
        'subject': 'Price Change Alert - Property {property_id}',
    },
    'daily_digest': {
        'subject': 'Daily Property Digest - {date}',
    }
}


# ===== Email Service Detection =====
def get_email_service():
    """
    Check if SMTP credentials are configured

    Returns:
        str: 'smtp' or 'none'
    """
    if SMTP_HOST and SMTP_USERNAME and SMTP_PASSWORD:
        return 'smtp'
    else:
        return 'none'


EMAIL_SERVICE = get_email_service()
