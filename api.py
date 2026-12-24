"""
Minimal offline API helper stub for bcs-media-renderer (ZERO exchange API calls).
All OHLCV candles are supplied exclusively via pre-bundled payloads.
"""

from __future__ import annotations

import re

import pandas as pd

SCHEME = "https://"


def clean_url(raw_url: str) -> str:
    s = str(raw_url or "").strip()
    s = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\2", s)
    s = s.replace("[", "").replace("]", "")
    if s and not s.startswith("http"):
        s = SCHEME + s.lstrip("/")
    return s


def fetch_klines(*_args, **_kwargs) -> pd.DataFrame:
    return pd.DataFrame()


def fetch_binance_klines_direct(*_args, **_kwargs) -> pd.DataFrame:
    return pd.DataFrame()
