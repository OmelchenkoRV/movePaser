"""
Manual SMTP smoke test (IONOS or any SMTP server)

Quick verification that the production email path is configured
correctly. Uses the same SMTPProvider + workers.email_config that
workers/email/tasks.py uses, so a pass here means the real
notification path can send.

Usage:
    python test_ionos_email.py [recipient@example.com]
"""
import sys

from workers.email_config import (
    SMTP_HOST,
    SMTP_PORT,
    SMTP_USERNAME,
    SMTP_PASSWORD,
    SMTP_USE_TLS,
    FROM_EMAIL,
    FROM_NAME,
    EMAIL_SERVICE,
)
from workers.email import SMTPProvider


TEST_HTML = """
<html>
  <body style="font-family: Arial, sans-serif;">
    <h1 style="color: #0066cc;">Test Email from Rightmove Scraper</h1>
    <p>If you're reading this, your SMTP configuration is working correctly!</p>
    <hr>
    <p style="color: #666; font-size: 12px;">
      Sent from Rightmove Property Scraper<br>
      via workers.email.SMTPProvider
    </p>
  </body>
</html>
"""


def main():
    print('=' * 80)
    print('SMTP EMAIL TEST (production path: workers.email.SMTPProvider)')
    print('=' * 80)

    if EMAIL_SERVICE != 'smtp':
        print('\n[ERROR] SMTP is not configured. Set these in your .env file:')
        print('  SMTP_HOST=smtp.ionos.co.uk')
        print('  SMTP_PORT=587')
        print('  SMTP_USERNAME=noreply@yourdomain.com')
        print('  SMTP_PASSWORD=your_password')
        print('  FROM_EMAIL=noreply@yourdomain.com')
        print('  FROM_NAME=Rightmove Property Alerts')
        return 1

    print('\nConfiguration:')
    print(f'  SMTP Host: {SMTP_HOST}')
    print(f'  SMTP Port: {SMTP_PORT}')
    print(f'  SMTP User: {SMTP_USERNAME}')
    print(f'  Use TLS:   {SMTP_USE_TLS}')
    print(f'  From:      {FROM_NAME} <{FROM_EMAIL}>')

    if len(sys.argv) > 1:
        test_to = sys.argv[1].strip()
    else:
        print('\n' + '=' * 80)
        test_to = input(
            'Enter recipient email to test (e.g., your_email@gmail.com): '
        ).strip()

    if not test_to or '@' not in test_to:
        print('[ERROR] Invalid email address')
        return 1

    print(f'\nSending test email to {test_to}...')
    print('This may take a few seconds...\n')

    provider = SMTPProvider(
        host=SMTP_HOST,
        port=SMTP_PORT,
        username=SMTP_USERNAME,
        password=SMTP_PASSWORD,
        use_tls=SMTP_USE_TLS,
        from_email=FROM_EMAIL,
        from_name=FROM_NAME,
    )
    result = provider.send(
        to_emails=[test_to],
        subject='Test Email - SMTP',
        html_content=TEST_HTML,
    )

    print('\n' + '=' * 80)
    if result.success:
        print('SUCCESS! Test email sent.')
        print(f'\nCheck your inbox at {test_to}')
        print('Subject: "Test Email - SMTP"')
        print("\nIf you don't see it:")
        print('  1. Check your spam/junk folder')
        print('  2. Wait a few minutes (SMTP can be slow)')
        print('  3. Verify the recipient email is correct')
    else:
        print('FAILED to send test email.')
        print(f'\nError: {result.error_message}')
        print('\nTroubleshooting:')
        print('  1. Check your SMTP credentials in .env file')
        print('  2. Verify password is correct in IONOS Control Panel')
        print("  3. Check firewall isn't blocking port 587")
        print('  4. Try port 465 instead (set SMTP_PORT=465)')
        print('  5. Review error messages above')

    print('=' * 80)
    return 0 if result.success else 1


if __name__ == '__main__':
    sys.exit(main())
