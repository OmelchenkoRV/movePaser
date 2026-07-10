"""
SMTP email provider

Supports Ionos, Gmail, Outlook, Yahoo, and any SMTP server.
"""
import logging
import smtplib
import time
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from typing import List
from .models import EmailResult
from .constants import SMTP_PROVIDER_DETECTION


logger = logging.getLogger(__name__)


# Ionos occasionally accepts the TCP connection then drops it before the
# 220 greeting ("Connection unexpectedly closed"). A fresh connection
# moments later succeeds, so transient connection-level errors are
# retried with a short backoff. Auth failures and SMTP protocol errors
# (bad recipient, etc.) are NOT in this tuple - retrying those is
# pointless and delays the failure report.
_TRANSIENT_ERRORS = (
    smtplib.SMTPServerDisconnected,
    smtplib.SMTPConnectError,
    ConnectionError,
    TimeoutError,
)
_MAX_ATTEMPTS = 3
_RETRY_BACKOFF_SECONDS = 2
_CONNECT_TIMEOUT_SECONDS = 30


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

            self._deliver(to_emails, msg)

            logger.info(
                "Email sent via SMTP",
                extra={
                    "provider": self.provider,
                    "recipient_count": len(to_emails),
                    "subject": subject,
                },
            )

            return EmailResult(
                success=True,
                service='smtp',
                provider=self.provider.lower(),
                recipients=len(to_emails)
            )

        except smtplib.SMTPAuthenticationError as e:
            # logger.exception captures the traceback from the
            # exception currently being handled. Provider-specific
            # help text follows so operators can self-diagnose the
            # credential issue without spelunking the docs.
            logger.exception(
                "SMTP authentication failed",
                extra={"provider": self.provider, "host": self.host},
            )
            self._log_auth_help()

            return EmailResult(
                success=False,
                service='smtp',
                provider=self.provider.lower(),
                recipients=0,
                error_message=f"Authentication failed: {e}"
            )

        except Exception as e:
            logger.exception(
                "SMTP send failed",
                extra={
                    "provider": self.provider,
                    "host": self.host,
                    "recipient_count": len(to_emails),
                },
            )

            return EmailResult(
                success=False,
                service='smtp',
                provider=self.provider.lower(),
                recipients=0,
                error_message=str(e)
            )

    def _deliver(self, to_emails: List[str], msg) -> None:
        """
        Connect, authenticate and send, retrying transient connection
        failures.

        The context manager closes the connection even when the send
        fails partway (the old explicit quit() leaked the socket on
        error). send() is synchronous by design, so the backoff sleep
        blocks the caller - worst case ~6s across the retries.
        """
        for attempt in range(1, _MAX_ATTEMPTS + 1):
            try:
                logger.info(
                    "Connecting to SMTP server",
                    extra={
                        "provider": self.provider,
                        "host": self.host,
                        "port": self.port,
                        "attempt": attempt,
                    },
                )
                with smtplib.SMTP(
                    self.host, self.port, timeout=_CONNECT_TIMEOUT_SECONDS
                ) as server:
                    if self.use_tls:
                        server.starttls()
                    server.login(self.username, self.password)
                    server.sendmail(self.from_email, to_emails, msg.as_string())
                return
            except _TRANSIENT_ERRORS as e:
                if attempt == _MAX_ATTEMPTS:
                    raise
                logger.warning(
                    "Transient SMTP connection failure; retrying",
                    extra={
                        "provider": self.provider,
                        "host": self.host,
                        "attempt": attempt,
                        "max_attempts": _MAX_ATTEMPTS,
                        "error_message": str(e),
                    },
                )
                time.sleep(_RETRY_BACKOFF_SECONDS * attempt)

    def _log_auth_help(self):
        """Emit provider-specific authentication-failure remediation text.

        Renamed from the old _print_auth_help: it no longer writes to
        stdout, so the name now describes what it does. Unknown
        providers emit nothing — there's no useful generic advice.
        """
        if self.provider == 'Gmail':
            logger.warning(
                "Gmail requires App Password (not regular password). "
                "Generate at: https://myaccount.google.com/apppasswords",
                extra={"provider": self.provider},
            )
        elif self.provider == 'Outlook':
            logger.warning(
                "Try your regular Outlook/Hotmail password, "
                "or use smtp.office365.com:587 for Office 365",
                extra={"provider": self.provider},
            )
        elif self.provider == 'Ionos':
            logger.warning(
                "Check your Ionos email credentials. "
                "SMTP settings: smtp.ionos.co.uk:587 with TLS",
                extra={"provider": self.provider},
            )
