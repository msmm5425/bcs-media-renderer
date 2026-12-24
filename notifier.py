"""
Operator Telegram notification client for bcs-media-renderer.
Routes YouTube upload completion / Studio translation links / quota warnings to
OPERATOR_BOT_TOKEN + OPERATOR_CHAT_ID (falls back to TELEGRAM_BOT_TOKEN + ADMIN_TELEGRAM_ID).
"""

from __future__ import annotations

import os
from typing import Any, Optional

import requests

import config as cfg


def _resolve_operator_creds() -> tuple[str, str]:
    tok = (os.getenv("OPERATOR_BOT_TOKEN") or "").strip() or (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    cid = (os.getenv("OPERATOR_CHAT_ID") or "").strip() or (os.getenv("ADMIN_TELEGRAM_ID") or "").strip()
    return tok, cid


def send_telegram_single(
    msg_text: str,
    parse_mode: str = "HTML",
    disable_notification: bool = False,
    reply_markup: Optional[dict[str, Any]] = None,
    **_kwargs: Any,
) -> bool:
    """Send operator report message safely; never raises or leaks secrets."""
    tok, cid = _resolve_operator_creds()
    if not tok or not cid:
        return False
    body: dict[str, Any] = {
        "chat_id": str(cid),
        "text": cfg.sanitize_public_log(str(msg_text or ""))[:4000],
        "disable_web_page_preview": True,
        "disable_notification": bool(disable_notification),
    }
    if parse_mode:
        body["parse_mode"] = parse_mode
    if reply_markup:
        body["reply_markup"] = reply_markup
    try:
        r = requests.post(f"https://api.telegram.org/bot{tok}/sendMessage", json=body, timeout=15)
        return r.status_code == 200
    except Exception as exc:
        print(f"[notifier] non-fatal Telegram error: {cfg.sanitize_public_log(exc)[:160]}")
        return False


def send_telegram_photo_with_caption(*_args: Any, **_kwargs: Any) -> bool:
    return False
