"""
Unit tests for workers/email/smtp_provider.py

All actual SMTP network calls are patched out.
"""
import logging
import smtplib
import pytest
from unittest.mock import MagicMock, patch
from workers.email.smtp_provider import SMTPProvider
from workers.email.models import EmailResult

pytestmark = pytest.mark.unit


def _provider(**kwargs):
    defaults = dict(
        host="smtp.ionos.co.uk",
        port=587,
        username="user@example.com",
        password="secret",
        use_tls=True,
        from_email="user@example.com",
        from_name="Test Alerts",
    )
    defaults.update(kwargs)
    return SMTPProvider(**defaults)


# ---------------------------------------------------------------------------
# Initialisation
# ---------------------------------------------------------------------------

class TestSMTPProviderInit:
    def test_attributes_stored(self):
        p = _provider()
        assert p.host == "smtp.ionos.co.uk"
        assert p.port == 587
        assert p.username == "user@example.com"
        assert p.from_name == "Test Alerts"

    def test_from_email_defaults_to_username(self):
        p = _provider(from_email=None, username="u@example.com")
        assert p.from_email == "u@example.com"

    def test_provider_detected_ionos(self):
        p = _provider(host="smtp.ionos.co.uk")
        assert p.provider == "Ionos"

    def test_provider_detected_gmail(self):
        p = _provider(host="smtp.gmail.com")
        assert p.provider == "Gmail"

    def test_provider_detected_outlook(self):
        p = _provider(host="smtp.outlook.com")
        assert p.provider == "Outlook"

    def test_provider_detected_office365(self):
        p = _provider(host="smtp.office365.com")
        assert p.provider == "Outlook"

    def test_provider_detected_yahoo(self):
        p = _provider(host="smtp.mail.yahoo.com")
        assert p.provider == "Yahoo"

    def test_unknown_provider_defaults_to_smtp(self):
        p = _provider(host="mail.custom-domain.net")
        assert p.provider == "SMTP"


# ---------------------------------------------------------------------------
# send – success path
# ---------------------------------------------------------------------------

class TestSMTPSend:
    def _mock_server(self):
        server = MagicMock()
        server.starttls = MagicMock()
        server.login = MagicMock()
        server.sendmail = MagicMock()
        server.quit = MagicMock()
        # send() uses the connection as a context manager
        server.__enter__.return_value = server
        server.__exit__.return_value = False
        return server

    def test_returns_success_result(self):
        server = self._mock_server()
        with patch("smtplib.SMTP", return_value=server):
            p = _provider()
            result = p.send(["to@example.com"], "Test Subject", "<p>body</p>")
        assert result.success is True
        assert result.recipients == 1

    def test_uses_tls_when_enabled(self):
        server = self._mock_server()
        with patch("smtplib.SMTP", return_value=server):
            _provider(use_tls=True).send(["a@b.com"], "sub", "html")
        server.starttls.assert_called_once()

    def test_skips_tls_when_disabled(self):
        server = self._mock_server()
        with patch("smtplib.SMTP", return_value=server):
            _provider(use_tls=False).send(["a@b.com"], "sub", "html")
        server.starttls.assert_not_called()

    def test_sendmail_called_with_correct_recipients(self):
        server = self._mock_server()
        with patch("smtplib.SMTP", return_value=server):
            p = _provider()
            p.send(["a@b.com", "c@d.com"], "sub", "html")
        args = server.sendmail.call_args
        assert "a@b.com" in args[0][1]
        assert "c@d.com" in args[0][1]

    def test_no_recipients_returns_failure(self):
        p = _provider()
        result = p.send([], "sub", "html")
        assert result.success is False
        assert result.error_message is not None

    def test_result_service_field_is_smtp(self):
        server = self._mock_server()
        with patch("smtplib.SMTP", return_value=server):
            result = _provider().send(["a@b.com"], "sub", "html")
        assert result.service == "smtp"

    def test_result_provider_field_lowercase(self):
        server = self._mock_server()
        with patch("smtplib.SMTP", return_value=server):
            result = _provider(host="smtp.ionos.co.uk").send(["a@b.com"], "sub", "html")
        assert result.provider == "ionos"


# ---------------------------------------------------------------------------
# send – error paths
# ---------------------------------------------------------------------------

class TestSMTPSendErrors:
    def _auth_failing_server(self):
        server = MagicMock()
        server.login = MagicMock(
            side_effect=smtplib.SMTPAuthenticationError(535, b"auth failed")
        )
        server.__enter__.return_value = server
        server.__exit__.return_value = False
        return server

    def test_auth_error_returns_failure(self):
        with patch("smtplib.SMTP", return_value=self._auth_failing_server()):
            result = _provider().send(["a@b.com"], "sub", "html")
        assert result.success is False
        assert "Authentication" in result.error_message

    def test_auth_error_is_not_retried(self):
        with patch(
            "smtplib.SMTP", return_value=self._auth_failing_server()
        ) as mock_smtp_cls, patch("workers.email.smtp_provider.time.sleep") as mock_sleep:
            result = _provider().send(["a@b.com"], "sub", "html")
        assert result.success is False
        assert mock_smtp_cls.call_count == 1
        mock_sleep.assert_not_called()

    def test_generic_exception_returns_failure(self):
        with patch("smtplib.SMTP", side_effect=ConnectionRefusedError("refused")), \
                patch("workers.email.smtp_provider.time.sleep"):
            result = _provider().send(["a@b.com"], "sub", "html")
        assert result.success is False
        assert result.error_message is not None

    def test_error_result_has_zero_recipients(self):
        with patch("smtplib.SMTP", side_effect=Exception("boom")):
            result = _provider().send(["a@b.com"], "sub", "html")
        assert result.recipients == 0


# ---------------------------------------------------------------------------
# send – transient-error retry
#
# Ionos sporadically closes the connection before the SMTP greeting
# (SMTPServerDisconnected: "Connection unexpectedly closed"); a fresh
# connection moments later succeeds, so send() retries those.
# ---------------------------------------------------------------------------

class TestSMTPSendRetries:
    def _mock_server(self):
        server = MagicMock()
        server.__enter__.return_value = server
        server.__exit__.return_value = False
        return server

    def test_transient_disconnect_retried_then_succeeds(self):
        server = self._mock_server()
        with patch(
            "smtplib.SMTP",
            side_effect=[
                smtplib.SMTPServerDisconnected("Connection unexpectedly closed"),
                server,
            ],
        ) as mock_smtp_cls, patch("workers.email.smtp_provider.time.sleep") as mock_sleep:
            result = _provider().send(["a@b.com"], "sub", "html")
        assert result.success is True
        assert mock_smtp_cls.call_count == 2
        mock_sleep.assert_called_once()
        server.sendmail.assert_called_once()

    def test_exhausted_retries_return_failure(self):
        with patch(
            "smtplib.SMTP",
            side_effect=smtplib.SMTPServerDisconnected("Connection unexpectedly closed"),
        ) as mock_smtp_cls, patch("workers.email.smtp_provider.time.sleep"):
            result = _provider().send(["a@b.com"], "sub", "html")
        assert result.success is False
        assert "unexpectedly closed" in result.error_message
        assert mock_smtp_cls.call_count == 3

    def test_connection_uses_timeout(self):
        server = self._mock_server()
        with patch("smtplib.SMTP", return_value=server) as mock_smtp_cls:
            _provider().send(["a@b.com"], "sub", "html")
        assert mock_smtp_cls.call_args.kwargs.get("timeout") is not None


# ---------------------------------------------------------------------------
# _log_auth_help – provider-specific remediation text
#
# The method was renamed from _print_auth_help when the SMTP provider
# moved from print() to logger. These tests therefore use caplog
# (not capsys) and look at the structured WARNING records.
# ---------------------------------------------------------------------------

class TestLogAuthHelp:
    def test_gmail_help_emits_warning(self, caplog):
        with caplog.at_level(logging.WARNING, logger="workers.email.smtp_provider"):
            _provider(host="smtp.gmail.com")._log_auth_help()
        assert any("Gmail" in r.message for r in caplog.records), (
            "Gmail-specific guidance must be logged on auth failure"
        )

    def test_outlook_help_emits_warning(self, caplog):
        with caplog.at_level(logging.WARNING, logger="workers.email.smtp_provider"):
            _provider(host="smtp.outlook.com")._log_auth_help()
        assert any("Outlook" in r.message for r in caplog.records)

    def test_ionos_help_emits_warning(self, caplog):
        with caplog.at_level(logging.WARNING, logger="workers.email.smtp_provider"):
            _provider(host="smtp.ionos.co.uk")._log_auth_help()
        assert any("Ionos" in r.message for r in caplog.records)

    def test_unknown_provider_emits_nothing(self, caplog):
        # No generic guidance is useful for an unknown SMTP host, so
        # the method must not emit any log records for those.
        with caplog.at_level(logging.WARNING, logger="workers.email.smtp_provider"):
            _provider(host="mail.custom.net")._log_auth_help()
        assert caplog.records == []
