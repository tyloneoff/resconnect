from unittest.mock import Mock, patch

from fractal_remnawave_bot.config import Settings
from fractal_remnawave_bot.notification_worker import _send_email


def test_resend_api_uses_smtp_password_for_resend_host() -> None:
    settings = Settings.from_env(
        require_bot_token=False,
        env={
            "SMTP_HOST": "smtp.resend.com",
            "SMTP_PASSWORD": "re_test_key",
            "SMTP_FROM_EMAIL": "no-reply@vpn.example.com",
        },
    )
    response = Mock()

    with patch("fractal_remnawave_bot.notification_worker.httpx.post", return_value=response) as post:
        _send_email(settings, "user@example.com", "Subject", "Body", "notification-1")

    post.assert_called_once_with(
        "https://api.resend.com/emails",
        headers={"Authorization": "Bearer re_test_key", "Idempotency-Key": "notification-1"},
        json={
            "from": "no-reply@vpn.example.com",
            "to": ["user@example.com"],
            "subject": "Subject",
            "text": "Body",
        },
        timeout=20,
    )
    response.raise_for_status.assert_called_once_with()


def test_explicit_resend_api_key_takes_precedence() -> None:
    settings = Settings.from_env(
        require_bot_token=False,
        env={
            "SMTP_HOST": "smtp.example.com",
            "SMTP_PASSWORD": "smtp-password",
            "SMTP_FROM_EMAIL": "no-reply@vpn.example.com",
            "RESEND_API_KEY": "re_explicit",
        },
    )

    assert settings.resend_api_key == "re_explicit"
