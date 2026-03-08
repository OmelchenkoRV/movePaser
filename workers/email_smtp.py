"""
SMTP Email sending using IONOS email server
"""
import asyncio
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
import aiosmtplib
import os


class IONOSEmailSender:
    """Send emails via IONOS SMTP server"""

    def __init__(self):
        self.smtp_host = os.getenv('SMTP_HOST', 'smtp.ionos.co.uk')
        self.smtp_port = int(os.getenv('SMTP_PORT', '587'))
        self.smtp_user = os.getenv('SMTP_USER')  # noreply@yourdomain.com
        self.smtp_password = os.getenv('SMTP_PASSWORD')
        self.from_email = os.getenv('SMTP_FROM_EMAIL', self.smtp_user)
        self.from_name = os.getenv('SMTP_FROM_NAME', 'Rightmove Property Alerts')

    async def send_email(
        self,
        to_email: str,
        subject: str,
        html_content: str,
        text_content: str = None
    ) -> bool:
        """
        Send email via IONOS SMTP

        Args:
            to_email: Recipient email address
            subject: Email subject
            html_content: HTML email body
            text_content: Plain text fallback (optional)

        Returns:
            bool: True if sent successfully, False otherwise
        """
        try:
            # Create message
            message = MIMEMultipart('alternative')
            message['Subject'] = subject
            message['From'] = f'{self.from_name} <{self.from_email}>'
            message['To'] = to_email

            # Add plain text part (fallback)
            if text_content:
                part1 = MIMEText(text_content, 'plain')
                message.attach(part1)

            # Add HTML part
            part2 = MIMEText(html_content, 'html')
            message.attach(part2)

            # Send via SMTP
            await aiosmtplib.send(
                message,
                hostname=self.smtp_host,
                port=self.smtp_port,
                username=self.smtp_user,
                password=self.smtp_password,
                use_tls=True,
                start_tls=True
            )

            print(f'[EMAIL] Sent to {to_email}: {subject}')
            return True

        except Exception as e:
            print(f'[EMAIL ERROR] Failed to send to {to_email}: {e}')
            return False


async def send_test_email(to_email: str):
    """Send a test email to verify SMTP configuration"""
    sender = IONOSEmailSender()

    html = """
    <html>
      <body style="font-family: Arial, sans-serif;">
        <h1 style="color: #0066cc;">Test Email from Rightmove Scraper</h1>
        <p>If you're reading this, your IONOS SMTP configuration is working correctly!</p>
        <hr>
        <p style="color: #666; font-size: 12px;">
          Sent from Rightmove Property Scraper<br>
          Powered by IONOS Email
        </p>
      </body>
    </html>
    """

    text = "Test Email from Rightmove Scraper - IONOS SMTP is working!"

    success = await sender.send_email(
        to_email=to_email,
        subject='Test Email - IONOS SMTP',
        html_content=html,
        text_content=text
    )

    return success


if __name__ == '__main__':
    # Test sending
    import sys

    if len(sys.argv) < 2:
        print('Usage: python email_smtp.py your_email@example.com')
        sys.exit(1)

    test_email = sys.argv[1]
    result = asyncio.run(send_test_email(test_email))

    if result:
        print('✓ Test email sent successfully!')
    else:
        print('✗ Failed to send test email')
