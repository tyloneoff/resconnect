from __future__ import annotations

import asyncio
from email.message import EmailMessage
import logging
import smtplib
import ssl
import socket

from aiogram import Bot
from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter
import httpx

from .api_client import RESConnectAPIClient, RESConnectAPIError
from .config import Settings
from .keyboards import notification_menu

logger = logging.getLogger(__name__)


async def run_notification_worker(bot: Bot, api: RESConnectAPIClient, settings: Settings) -> None:
    worker_id = f"bot-{socket.gethostname()}"
    next_sweep = 0.0
    while True:
        try:
            loop_time = asyncio.get_running_loop().time()
            if loop_time >= next_sweep:
                await api.sweep_notifications()
                next_sweep = loop_time + 300
            rows = await api.claim_notifications(worker_id)
            for row in rows:
                await _deliver(row, worker_id, bot, api, settings)
        except RESConnectAPIError:
            logger.warning("Notification API is unavailable; retrying")
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Unexpected notification worker error")
        await asyncio.sleep(max(1.0, settings.notification_poll_seconds))


async def _deliver(row: dict, worker_id: str, bot: Bot, api: RESConnectAPIClient, settings: Settings) -> None:
    notification_id = str(row["id"])
    try:
        if row["channel"] == "TELEGRAM":
            message_kwargs = {
                "chat_id": int(row["recipient"]),
                "text": str(row["body"]),
            }
            reply_markup = notification_menu(
                str(row.get("event_type") or ""),
                settings.mini_app_url,
                settings.admin_contact_url,
            )
            if reply_markup is not None:
                message_kwargs["reply_markup"] = reply_markup
            await bot.send_message(**message_kwargs)
        elif row["channel"] == "EMAIL":
            await asyncio.to_thread(
                _send_email,
                settings,
                str(row["recipient"]),
                str(row["subject"]),
                str(row["body"]),
                notification_id,
            )
        else:
            await api.acknowledge_notification(notification_id, worker_id, "FAILED", error="Unknown notification channel")
            return
        await api.acknowledge_notification(notification_id, worker_id, "SENT")
    except TelegramRetryAfter as error:
        await api.acknowledge_notification(notification_id, worker_id, "RETRY", error=str(error), retry_after_seconds=error.retry_after)
    except TelegramForbiddenError as error:
        await api.acknowledge_notification(notification_id, worker_id, "FAILED", error=str(error))
    except (OSError, smtplib.SMTPException) as error:
        await api.acknowledge_notification(notification_id, worker_id, "RETRY", error=str(error), retry_after_seconds=300)
    except Exception as error:
        await api.acknowledge_notification(notification_id, worker_id, "RETRY", error=str(error))


def _send_email(settings: Settings, recipient: str, subject: str, body: str, idempotency_key: str) -> None:
    if settings.resend_api_key:
        _send_resend_email(settings, recipient, subject, body, idempotency_key)
        return
    _send_smtp_email(settings, recipient, subject, body)


def _send_resend_email(settings: Settings, recipient: str, subject: str, body: str, idempotency_key: str) -> None:
    if not settings.smtp_from_email:
        raise OSError("Email sender is not configured")
    response = httpx.post(
        "https://api.resend.com/emails",
        headers={
            "Authorization": f"Bearer {settings.resend_api_key}",
            "Idempotency-Key": idempotency_key,
        },
        json={
            "from": settings.smtp_from_email,
            "to": [recipient],
            "subject": subject,
            "text": body,
        },
        timeout=20,
    )
    response.raise_for_status()


def _send_smtp_email(settings: Settings, recipient: str, subject: str, body: str) -> None:
    if not settings.smtp_host or not settings.smtp_from_email:
        raise OSError("SMTP is not configured")
    message = EmailMessage()
    message["From"] = settings.smtp_from_email
    message["To"] = recipient
    message["Subject"] = subject
    message.set_content(body)
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=20) as client:
        if settings.smtp_use_tls:
            client.starttls(context=ssl.create_default_context())
        if settings.smtp_username:
            client.login(settings.smtp_username, settings.smtp_password or "")
        client.send_message(message)
