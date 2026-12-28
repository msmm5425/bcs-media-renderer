"""
Pure Weekly Review metric & Non-Advisory caption helpers for bcs-media-renderer.
"""

from __future__ import annotations

import html
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from config import to_float

FORBIDDEN_WEEKLY_PATTERNS = (
    r"\btotal\s+scans?\b",
    r"\bN\s*=",
    r"\bsample(?:s|\s+size)?\b",
    r"\bwin[\s-]*rate\b",
    r"\bguaranteed\b",
)


def compute_signal_peak_pct(sig: Dict[str, Any]) -> float:
    if sig.get("peak_pct_7d") is not None:
        return round(max(0.0, to_float(sig.get("peak_pct_7d"), 0.0)), 2)
    ref_p = max(to_float(sig.get("ref_price"), 0.0), 1e-12)
    direction = str(sig.get("direction") or "LONG").upper().strip()
    if direction == "SHORT":
        low_p = to_float(sig.get("lowest_low_7d", sig.get("peak_price_7d")), ref_p)
        return round(max(0.0, ((ref_p - low_p) / ref_p) * 100.0), 2)
    high_p = to_float(sig.get("highest_high_7d", sig.get("peak_price_7d")), ref_p)
    return round(max(0.0, ((high_p - ref_p) / ref_p) * 100.0), 2)


def compute_signal_sl_pct(sig: Dict[str, Any]) -> float:
    ref_p = max(to_float(sig.get("ref_price"), 0.0), 1e-12)
    sl_p = to_float(sig.get("sl_price"), 0.0)
    if sl_p > 0:
        return round(-abs((sl_p - ref_p) / ref_p * 100.0), 2)
    return round(-abs(to_float(sig.get("sl_pct"), 0.0)), 2)


def assert_no_forbidden_weekly_metrics(text: str) -> str:
    s = str(text or "")
    for pat in FORBIDDEN_WEEKLY_PATTERNS:
        if re.search(pat, s, flags=re.IGNORECASE):
            raise ValueError(f"Forbidden weekly metric/advisory wording detected: {pat}")
    return s


def build_weekly_review_caption(
    metrics: Dict[str, Any],
    top2: List[Dict[str, Any]],
    sl2: List[Dict[str, Any]],
    bot_username: str,
    date_label: str = "",
    *,
    youtube_url: str = "",
    include_cta: bool = True,
) -> Tuple[str, Optional[Dict[str, Any]]]:
    dt_lbl = date_label or datetime.now(tz=timezone.utc).strftime("%Y-%m-%d")
    bot_clean = str(bot_username or "").lstrip("@").strip()
    yt_clean = str(youtube_url or "").strip()

    top_lines = "\n".join(
        f"• ${html.escape(str(s.get('symbol') or '').upper())} — 7D Peak Move: +{compute_signal_peak_pct(s):.1f}%"
        for s in (top2 or [])[:2]
    ) or "• None logged"

    sl_lines = "\n".join(
        f"• ${html.escape(str(s.get('symbol') or '').upper())} — Invalidation Ref: {compute_signal_sl_pct(s):.1f}%"
        for s in (sl2 or [])[:2]
    ) or "• None logged"

    caption = (
        f"<b>📊 Weekly Technical Review — Top 2 &amp; SL 2 ({html.escape(dt_lbl)})</b>\n\n"
        f"<blockquote><b>Top 2 Peak Moves</b>\n{top_lines}</blockquote>\n\n"
        f"<blockquote><b>2 Invalidation Reviews</b>\n{sl_lines}</blockquote>\n\n"
        f"<i>Objective 7-day technical scanner review across Binance &amp; Bybit Exclusive. Not financial advice.</i>"
    )
    assert_no_forbidden_weekly_metrics(caption)

    rows: List[List[Dict[str, Any]]] = []
    if yt_clean.startswith("https://youtu"):
        rows.append([{"text": "▶ Watch Weekly Review on YouTube", "url": yt_clean}])
    if include_cta and bot_clean:
        rows.append(
            [
                {
                    "text": "⚡ Start 24h Free Trial · Real-Time Scanner",
                    "url": f"https://t.me/{bot_clean}?start=weekly",
                }
            ]
        )
    reply_markup = {"inline_keyboard": rows} if rows else None
    return caption, reply_markup
