"""
SMTP email provider

Supports Ionos, Gmail, Outlook, Yahoo, and any SMTP server.
"""
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from typing import List
from .models import EmailResult
from .constants import SMTP_PROVIDER_DETECTION


class SMTPProvider:
    """SMTP email provider for Ionos and other SMTP services"""

    def __init__(
        self,
        host: str,
        port: int,
        username: str,
        password: str,
        use_tls: bool = True,
        from_email: str = None,
        from_name: str = "Property Alerts"
    ):
        """
        Initialize SMTP provider

        Args:
            host: SMTP server hostname (e.g., smtp.ionos.co.uk)
            port: SMTP port (usually 587 for TLS)
            username: SMTP username (usually your email)
            password: SMTP password or app password
            use_tls: Enable STARTTLS (default: True)
            from_email: From email address (defaults to username)
            from_name: From display name
        """
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self.use_tls = use_tls
        self.from_email = from_email or username
        self.from_name = from_name

        # Detect provider for better logging
        self.provider = self._detect_provider()

    def _detect_provider(self) -> str:
        """Detect SMTP provider from hostname"""
        host_lower = self.host.lower()
        for keyword, provider in SMTP_PROVIDER_DETECTION.items():
            if keyword in host_lower:
                return provider
        return 'SMTP'

    def send(
        self,
        to_emails: List[str],
        subject: str,
        html_content: str
    ) -> EmailResult:
        """
        Send email via SMTP

        Args:
            to_emails: List of recipient email addresses
            subject: Email subject
            html_content: HTML email body

        Returns:
            EmailResult with status
        """
        if not to_emails:
            return EmailResult(
                success=False,
                service='smtp',
                provider=self.provider.lower(),
                recipients=0,
                error_message="No recipients provided"
            )

        try:
            # Create message
            msg = MIMEMultipart('alternative')
            msg['Subject'] = subject
            msg['From'] = f"{self.from_name} <{self.from_email}>"
            msg['To'] = ', '.join(to_emails)

            # Attach HTML content
            html_part = MIMEText(html_content, 'html')
            msg.attach(html_part)

            # Connect to SMTP server
            print(f"[EMAIL-{self.provider}] Connecting to {self.host}:{self.port}")
            server = smtplib.SMTP(self.host, self.port)

            if self.use_tls:
                server.starttls()

            # Login and send
            server.login(self.username, self.password)
            server.sendmail(self.from_email, to_emails, msg.as_string())
            server.quit()

            print(f"[EMAIL-{self.provider}] Sent to {len(to_emails)} recipients: {subject}")

            return EmailResult(
                success=True,
                service='smtp',
                provider=self.provider.lower(),
                recipients=len(to_emails)
            )

        except smtplib.SMTPAuthenticationError as e:
            print(f"[EMAIL-{self.provider} ERROR] Authentication failed: {e}")
            self._print_auth_help()

            return EmailResult(
                success=False,
                service='smtp',
                provider=self.provider.lower(),
                recipients=0,
                error_message=f"Authentication failed: {e}"
            )

        except Exception as e:
            print(f"[EMAIL-{self.provider} ERROR] Failed to send: {e}")

            return EmailResult(
                success=False,
                service='smtp',
                provider=self.provider.lower(),
                recipients=0,
                error_message=str(e)
            )

    def _print_auth_help(self):
        """Print provider-specific authentication help"""
        if self.provider == 'Gmail':
            print(f"[EMAIL-{self.provider}] Gmail requires App Password (not regular password)")
            print(f"[EMAIL-{self.provider}] Generate at: https://myaccount.google.com/apppasswords")
        elif self.provider == 'Outlook':
            print(f"[EMAIL-{self.provider}] Try your regular Outlook/Hotmail password")
            print(f"[EMAIL-{self.provider}] Or use smtp.office365.com:587 for Office 365")
        elif self.provider == 'Ionos':
            print(f"[EMAIL-{self.provider}] Check your Ionos email credentials")
            print(f"[EMAIL-{self.provider}] SMTP settings: smtp.ionos.co.uk:587 with TLS")
