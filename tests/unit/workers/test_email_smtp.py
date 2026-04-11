"""
Unit tests for workers/email_smtp.py

All aiosmtplib network calls are patched out.
"""
import pytest
from unittest.mock import AsyncMock, patch, MagicMock
from workers.email_smtp import IONOSEmailSender, send_test_email

pytestmark = pytest.mark.unit


# ---------------------------------------------------------------------------
# IONOSEmailSender.__init__
# ---------------------------------------------------------------------------

class TestIONOSEmailSenderInit:
    def test_default_host_from_env(self, monkeypatch):
        monkeypatch.setenv("SMTP_HOST", "smtp.custom.com")
        sender = IONOSEmailSender()
        assert sender.smtp_host == "smtp.custom.com"

    def test_default_host_fallback(self, monkeypatch):
        monkeypatch.delenv("SMTP_HOST", raising=False)
        sender = IONOSEmailSender()
        assert sender.smtp_host == "smtp.ionos.co.uk"

    def test_default_port_fallback(self, monkeypatch):
        monkeypatch.delenv("SMTP_PORT", raising=False)
        sender = IONOSEmailSender()
        assert sender.smtp_port == 587

    def test_port_from_env(self, monkeypatch):
        monkeypatch.setenv("SMTP_PORT", "465")
        sender = IONOSEmailSender()
        assert sender.smtp_port == 465

    def test_from_email_falls_back_to_smtp_user(self, monkeypatch):
        monkeypatch.setenv("SMTP_USER", "user@example.com")
        monkeypatch.delenv("SMTP_FROM_EMAIL", raising=False)
        sender = IONOSEmailSender()
        assert sender.from_email == "user@example.com"

    def test_from_name_fallback(self, monkeypatch):
        monkeypatch.delenv("SMTP_FROM_NAME", raising=False)
        sender = IONOSEmailSender()
        assert sender.from_name == "Rightmove Property Alerts"

    def test_from_name_from_env(self, monkeypatch):
        monkeypatch.setenv("SMTP_FROM_NAME", "My Alerts")
        sender = IONOSEmailSender()
        assert sender.from_name == "My Alerts"


# ---------------------------------------------------------------------------
# IONOSEmailSender.send_email – success path
# ---------------------------------------------------------------------------

class TestSendEmailSuccess:
    async def test_returns_true_on_success(self, monkeypatch):
        monkeypatch.setenv("SMTP_USER", "u@example.com")
        monkeypatch.setenv("SMTP_PASSWORD", "secret")
        sender = IONOSEmailSender()
        with patch("aiosmtplib.send", new_callable=AsyncMock) as mock_send:
            result = await sender.send_email(
                to_email="recipient@example.com",
                subject="Test Subject",
                html_content="<p>Hello</p>",
            )
        assert result is True
        mock_send.assert_awaited_once()

    async def test_aiosmtplib_called_with_correct_host(self, monkeypatch):
        monkeypatch.setenv("SMTP_HOST", "smtp.ionos.co.uk")
        monkeypatch.setenv("SMTP_USER", "u@example.com")
        monkeypatch.setenv("SMTP_PASSWORD", "pw")
        sender = IONOSEmailSender()
        with patch("aiosmtplib.send", new_callable=AsyncMock) as mock_send:
            await sender.send_email("r@example.com", "sub", "<b>hi</b>")
        call_kwargs = mock_send.call_args.kwargs
        assert call_kwargs["hostname"] == "smtp.ionos.co.uk"

    async def test_aiosmtplib_called_with_correct_port(self, monkeypatch):
        monkeypatch.setenv("SMTP_PORT", "587")
        monkeypatch.setenv("SMTP_USER", "u@example.com")
        monkeypatch.setenv("SMTP_PASSWORD", "pw")
        sender = IONOSEmailSender()
        with patch("aiosmtplib.send", new_callable=AsyncMock) as mock_send:
            await sender.send_email("r@example.com", "sub", "<b>hi</b>")
        assert mock_send.call_args.kwargs["port"] == 587

    async def test_html_part_attached(self, monkeypatch):
        monkeypatch.setenv("SMTP_USER", "u@example.com")
        monkeypatch.setenv("SMTP_PASSWORD", "pw")
        sender = IONOSEmailSender()
        captured = {}

        async def fake_send(message, **kwargs):
            captured["message"] = message

        with patch("aiosmtplib.send", side_effect=fake_send):
            await sender.send_email("r@example.com", "sub", "<p>body</p>")

        msg = captured["message"]
        # MIMEMultipart: walk all parts looking for text/html
        payloads = [p.get_payload() for p in msg.walk() if p.get_content_type() == "text/html"]
        assert any("<p>body</p>" in p for p in payloads)

    async def test_text_part_attached_when_provided(self, monkeypatch):
        monkeypatch.setenv("SMTP_USER", "u@example.com")
        monkeypatch.setenv("SMTP_PASSWORD", "pw")
        sender = IONOSEmailSender()
        captured = {}

        async def fake_send(message, **kwargs):
            captured["message"] = message

        with patch("aiosmtplib.send", side_effect=fake_send):
            await sender.send_email(
                "r@example.com", "sub", "<p>html</p>", text_content="plain text"
            )

        msg = captured["message"]
        payloads = [p.get_payload() for p in msg.walk() if p.get_content_type() == "text/plain"]
        assert any("plain text" in p for p in payloads)

    async def test_no_text_part_when_not_provided(self, monkeypatch):
        monkeypatch.setenv("SMTP_USER", "u@example.com")
        monkeypatch.setenv("SMTP_PASSWORD", "pw")
        sender = IONOSEmailSender()
        captured = {}

        async def fake_send(message, **kwargs):
            captured["message"] = message

        with patch("aiosmtplib.send", side_effect=fake_send):
            await sender.send_email("r@example.com", "sub", "<p>html</p>")

        msg = captured["message"]
        # multipart/alternative itself has content type multipart; plain parts from body only
        plain_parts = [
            p for p in msg.walk()
            if p.get_content_type() == "text/plain"
        ]
        assert len(plain_parts) == 0

    async def test_subject_set_on_message(self, monkeypatch):
        monkeypatch.setenv("SMTP_USER", "u@example.com")
        monkeypatch.setenv("SMTP_PASSWORD", "pw")
        sender = IONOSEmailSender()
        captured = {}

        async def fake_send(message, **kwargs):
            captured["message"] = message

        with patch("aiosmtplib.send", side_effect=fake_send):
            await sender.send_email("r@example.com", "My Subject", "<p>x</p>")

        assert captured["message"]["Subject"] == "My Subject"

    async def test_to_field_set_on_message(self, monkeypatch):
        monkeypatch.setenv("SMTP_USER", "u@example.com")
        monkeypatch.setenv("SMTP_PASSWORD", "pw")
        sender = IONOSEmailSender()
        captured = {}

        async def fake_send(message, **kwargs):
            captured["message"] = message

        with patch("aiosmtplib.send", side_effect=fake_send):
            await sender.send_email("target@example.com", "sub", "<p>x</p>")

        assert captured["message"]["To"] == "target@example.com"


# ---------------------------------------------------------------------------
# IONOSEmailSender.send_email – error paths
# ---------------------------------------------------------------------------

class TestSendEmailErrors:
    async def test_returns_false_on_exception(self, monkeypatch):
        monkeypatch.setenv("SMTP_USER", "u@example.com")
        monkeypatch.setenv("SMTP_PASSWORD", "pw")
        sender = IONOSEmailSender()
        with patch("aiosmtplib.send", side_effect=Exception("connection refused")):
            result = await sender.send_email("r@example.com", "sub", "<p>x</p>")
        assert result is False

    async def test_exception_does_not_propagate(self, monkeypatch):
        monkeypatch.setenv("SMTP_USER", "u@example.com")
        monkeypatch.setenv("SMTP_PASSWORD", "pw")
        sender = IONOSEmailSender()
        with patch("aiosmtplib.send", side_effect=RuntimeError("boom")):
            # Should not raise
            result = await sender.send_email("r@example.com", "sub", "<p>x</p>")
        assert result is False

    async def test_auth_error_returns_false(self, monkeypatch):
        monkeypatch.setenv("SMTP_USER", "u@example.com")
        monkeypatch.setenv("SMTP_PASSWORD", "wrong")
        sender = IONOSEmailSender()
        with patch(
            "aiosmtplib.send",
            side_effect=Exception("SMTPAuthenticationError"),
        ):
            result = await sender.send_email("r@example.com", "sub", "<p>x</p>")
        assert result is False


# ---------------------------------------------------------------------------
# send_test_email
# ---------------------------------------------------------------------------

class TestSendTestEmail:
    async def test_returns_true_on_success(self, monkeypatch):
        monkeypatch.setenv("SMTP_USER", "u@example.com")
        monkeypatch.setenv("SMTP_PASSWORD", "pw")
        with patch("aiosmtplib.send", new_callable=AsyncMock):
            result = await send_test_email("test@example.com")
        assert result is True

    async def test_returns_false_on_failure(self, monkeypatch):
        monkeypatch.setenv("SMTP_USER", "u@example.com")
        monkeypatch.setenv("SMTP_PASSWORD", "pw")
        with patch("aiosmtplib.send", side_effect=Exception("fail")):
            result = await send_test_email("test@example.com")
        assert result is False

    async def test_passes_recipient_address(self, monkeypatch):
        monkeypatch.setenv("SMTP_USER", "u@example.com")
        monkeypatch.setenv("SMTP_PASSWORD", "pw")
        captured = {}

        async def fake_send(message, **kwargs):
            captured["to"] = message["To"]

        with patch("aiosmtplib.send", side_effect=fake_send):
            await send_test_email("recipient@test.com")

        assert captured["to"] == "recipient@test.com"
