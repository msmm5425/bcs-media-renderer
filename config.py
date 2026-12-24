"""
Minimal media-renderer configuration helpers (ZERO strategy logic or thresholds).
"""

from __future__ import annotations

import math
import re
from datetime import timedelta, timezone
from typing import Any

KST = timezone(timedelta(hours=9))
FIXED_SL_PCT = 6
LONGTERM_SL_PCT = 15
X_CAPTURE_TELEGRAM_MAX_BYTES = 46 * 1024 * 1024
AUTO_SEND_SIGNAL_MLA_ZIP = False
USE_SIMPLE_TRAILING_100 = True
SHORT_TRAILING_CALLBACK_PCT = 11.5
LONG_TRAILING_CALLBACK_PCT = 12.0


def to_float(val: Any, default: float = 0.0) -> float:
    if val is None or val == "":
        return float(default)
    try:
        f = float(val)
        return f if math.isfinite(f) else float(default)
    except Exception:
        return float(default)


def round_price_sig(price: Any, sig: int = 5) -> float:
    px = to_float(price, 0.0)
    if px <= 0:
        return 0.0
    if px >= 1000:
        return round(px, 2)
    if px >= 100:
        return round(px, 3)
    if px >= 1:
        return round(px, 4)
    exp = math.floor(math.log10(abs(px)))
    digits = max(0, int(sig) - 1 - exp)
    return round(px, min(10, digits))


_SECRET_PATTERNS = (
    re.compile(r"\b\d{8,12}:[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"github_pat_[A-Za-z0-9_]+"),
    re.compile(r"ghp_[A-Za-z0-9]+"),
    re.compile(r"GOCSPX-[A-Za-z0-9_-]+"),
    re.compile(r"1//[A-Za-z0-9_-]{20,}"),
    re.compile(r"ya29\.[A-Za-z0-9._-]+"),
    re.compile(r"Bearer\s+[A-Za-z0-9._-]+", re.I),
)


def sanitize_public_log(text: Any) -> str:
    s = str(text or "")
    for pat in _SECRET_PATTERNS:
        s = pat.sub("***", s)
    return s
