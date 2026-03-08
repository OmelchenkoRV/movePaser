"""
Test IONOS SMTP email sending
Quick verification that your IONOS email is configured correctly
"""
import asyncio
import os
from workers.email_smtp import send_test_email


async def main():
    print('=' * 80)
    print('IONOS EMAIL SMTP TEST')
    print('=' * 80)

    # Check if environment variables are set
    required_vars = ['SMTP_USER', 'SMTP_PASSWORD']
    missing_vars = [var for var in required_vars if not os.getenv(var)]

    if missing_vars:
        print('\n[ERROR] Missing environment variables:')
        for var in missing_vars:
            print(f'  - {var}')
        print('\nPlease set these in your .env file:')
        print('  SMTP_HOST=smtp.ionos.co.uk')
        print('  SMTP_PORT=587')
        print('  SMTP_USER=noreply@yourdomain.com')
        print('  SMTP_PASSWORD=your_password')
        print('  SMTP_FROM_EMAIL=noreply@yourdomain.com')
        print('  SMTP_FROM_NAME=Rightmove Property Alerts')
        return

    # Display configuration
    print('\nConfiguration:')
    print(f'  SMTP Host: {os.getenv("SMTP_HOST", "smtp.ionos.co.uk")}')
    print(f'  SMTP Port: {os.getenv("SMTP_PORT", "587")}')
    print(f'  SMTP User: {os.getenv("SMTP_USER")}')
    print(f'  From Email: {os.getenv("SMTP_FROM_EMAIL", os.getenv("SMTP_USER"))}')
    print(f'  From Name: {os.getenv("SMTP_FROM_NAME", "Rightmove Property Alerts")}')

    # Get recipient email
    print('\n' + '=' * 80)
    test_to = input('Enter recipient email to test (e.g., your_email@gmail.com): ').strip()

    if not test_to or '@' not in test_to:
        print('[ERROR] Invalid email address')
        return

    print(f'\nSending test email to {test_to}...')
    print('This may take a few seconds...\n')

    # Send test email
    success = await send_test_email(test_to)

    print('\n' + '=' * 80)
    if success:
        print('✓ SUCCESS! Test email sent.')
        print(f'\nCheck your inbox at {test_to}')
        print('Subject: "Test Email - IONOS SMTP"')
        print('\nIf you don\'t see it:')
        print('  1. Check your spam/junk folder')
        print('  2. Wait a few minutes (SMTP can be slow)')
        print('  3. Verify the recipient email is correct')
    else:
        print('✗ FAILED to send test email.')
        print('\nTroubleshooting:')
        print('  1. Check your SMTP credentials in .env file')
        print('  2. Verify password is correct in IONOS Control Panel')
        print('  3. Check firewall isn\'t blocking port 587')
        print('  4. Try port 465 instead (set SMTP_PORT=465)')
        print('  5. Review error messages above')

    print('=' * 80)


if __name__ == '__main__':
    asyncio.run(main())
