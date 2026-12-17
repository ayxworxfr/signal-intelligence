"""Outbound Telegram alerts (single plain-text message; never blocks callers)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx

from ..logging import get_logger, sanitize_error


@dataclass
class AlertResult:
    sent: bool
    reason: str | None = None
    http_status: int | None = None
    dry_run: bool = False


def _extract_credentials(settings: Any, token: str | None, chat_id: str | None) -> tuple[str | None, str | None]:
    if settings is not None:
        token = token or getattr(settings, "telegram_bot_token", None)
        chat_id = chat_id or getattr(settings, "telegram_chat_id", None)
    return token, chat_id


def send_telegram_alert(
    text: str | None = None,
    settings: Any = None,
    *,
    token: str | None = None,
    chat_id: str | None = None,
    http_client: httpx.Client | None = None,
    transport: httpx.BaseTransport | None = None,
    dry_run: bool = False,
) -> AlertResult:
    # Accept both (text, settings) and (settings, text) calling styles.
    if text is not None and not isinstance(text, str):
        if isinstance(settings, str):
            text, settings = settings, text
        else:
            settings, text = text, settings
    if text is None:
        text = ""
    token, chat_id = _extract_credentials(settings, token, chat_id)
    if dry_run:
        return AlertResult(sent=False, reason="dry_run", dry_run=True)
    if not token or not chat_id:
        return AlertResult(sent=False, reason="telegram_not_configured")
    owns = http_client is None
    client = http_client or httpx.Client(timeout=10.0, transport=transport)
    try:
        response = client.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": str(chat_id), "text": text[:4096]},
            timeout=10.0,
        )
        if response.status_code >= 400:
            get_logger().warning("telegram_alert_failed", http_status=response.status_code)
            return AlertResult(sent=False, reason=f"http_{response.status_code}", http_status=response.status_code)
        return AlertResult(sent=True, http_status=response.status_code)
    except Exception as exc:
        # Never include the exception text here: httpx errors may embed the Bot API URL
        # which contains the bot token.
        get_logger().warning("telegram_alert_failed", error=type(exc).__name__)
        return AlertResult(sent=False, reason="request_failed")
    finally:
        if owns:
            client.close()


send_alert = send_telegram_alert
alert_telegram = send_telegram_alert
