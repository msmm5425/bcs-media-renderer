"""Shared LightweightCharts local bundle loader, Playwright readiness guard, and OHLCV helpers."""

import os
import sys
import time
import threading
import subprocess
from pathlib import Path
import pandas as pd

from post_templates import SCHEME, clean_url

try:
    import api as api_mod
except Exception:
    api_mod = None

LOCAL_LW_CHARTS_JS = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "assets",
    "lightweight-charts.standalone.production.js",
)
_PLAYWRIGHT_READY = False
_PLAYWRIGHT_LOCK = threading.Lock()
LAST_SIGNAL_VIDEO_ERROR = ""
_SIGNAL_ERR_TLS = threading.local()
_SIGNAL_ERR_LOCK = threading.Lock()


def _set_signal_video_error(msg=""):
    global LAST_SIGNAL_VIDEO_ERROR
    val = str(msg or "")
    _SIGNAL_ERR_TLS.msg = val
    with _SIGNAL_ERR_LOCK:
        LAST_SIGNAL_VIDEO_ERROR = val


def get_signal_video_error():
    if hasattr(_SIGNAL_ERR_TLS, "msg"):
        return str(_SIGNAL_ERR_TLS.msg or "")
    with _SIGNAL_ERR_LOCK:
        return str(LAST_SIGNAL_VIDEO_ERROR or "")


def _get_lw_charts_script_tags():
    """Load local bundled LightweightCharts JS first, with unpkg/jsdelivr CDN fallback."""
    lw_unpkg = clean_url(f"{SCHEME}unpkg.com/lightweight-charts@4.2.0/dist/lightweight-charts.standalone.production.js")
    lw_jsdelivr = clean_url(f"{SCHEME}cdn.jsdelivr.net/npm/lightweight-charts@4.2.0/dist/lightweight-charts.standalone.production.js")
    if os.path.exists(LOCAL_LW_CHARTS_JS):
        local_uri = Path(LOCAL_LW_CHARTS_JS).resolve().as_uri()
        return (
            f'<script src="{local_uri}"></script>\n'
            f'<script>if(typeof LightweightCharts==="undefined"){{document.write(\'<scr\'+\'ipt src="{lw_unpkg}"></scr\'+\'ipt>\');}}</script>'
        )
    return (
        f'<script src="{lw_unpkg}"></script>\n'
        f'<script>if(typeof LightweightCharts==="undefined"){{document.write(\'<scr\'+\'ipt src="{lw_jsdelivr}"></scr\'+\'ipt>\');}}</script>'
    )


def _ensure_playwright():
    """Verify Playwright Chromium runtime availability (thread-safe)."""
    global _PLAYWRIGHT_READY
    with _PLAYWRIGHT_LOCK:
        if _PLAYWRIGHT_READY:
            return True
        try:
            import playwright  # noqa: F401
            _PLAYWRIGHT_READY = True
            return True
        except ImportError:
            try:
                subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "playwright==1.49.1"])
                subprocess.check_call([sys.executable, "-m", "playwright", "install", "--with-deps", "chromium"])
                _PLAYWRIGHT_READY = True
                return True
            except Exception:
                return False


def fetch_exact_bybit_klines(symbol, interval="60", limit=150, min_rows=10):
    if api_mod is not None and hasattr(api_mod, "fetch_klines"):
        for attempt in range(2):
            df = api_mod.fetch_klines(symbol, str(interval), limit=int(limit))
            if isinstance(df, pd.DataFrame) and not df.empty and len(df) >= min_rows:
                df = df.drop_duplicates(subset=["timestamp"], keep="last").sort_values("timestamp", ascending=True).reset_index(drop=True)
                if len(df) >= min_rows:
                    return df
            if attempt == 0:
                time.sleep(0.5)
    return pd.DataFrame()


def _fetch_replay_klines_window(symbol, interval, start_ms, end_ms, max_bars=860):
    if api_mod is not None and hasattr(api_mod, "fetch_klines_window"):
        df = api_mod.fetch_klines_window(symbol, interval=str(interval), start_ms=start_ms, end_ms=end_ms, max_bars=max_bars)
        if isinstance(df, pd.DataFrame) and not df.empty:
            return df
    return fetch_exact_bybit_klines(symbol, interval=str(interval), limit=min(max_bars, 300), min_rows=10)


def _resample_4h_to_12h(df_4h):
    if df_4h is None or df_4h.empty or len(df_4h) < 30:
        return pd.DataFrame()
    try:
        tmp = df_4h.copy()
        bucket_ms = 12 * 3600 * 1000
        tmp["bucket"] = (tmp["timestamp"].astype("int64") // bucket_ms) * bucket_ms
        grouped = tmp.groupby("bucket", as_index=False).agg({
            "open": "first",
            "high": "max",
            "low": "min",
            "close": "last",
            "volume": "sum",
        })
        grouped = grouped.rename(columns={"bucket": "timestamp"})
        return grouped.sort_values("timestamp", ascending=True).reset_index(drop=True)
    except Exception:
        return pd.DataFrame()


def _load_signal_chart_df(symbol, is_long):
    """Shared 120-bar OHLCV + MA5/9/20 chart loader."""
    actual_tf = "720" if is_long else "60"
    df = pd.DataFrame()
    if is_long:
        df = fetch_exact_bybit_klines(symbol, interval="720", limit=155, min_rows=20)
        if df.empty:
            df_4h_raw = fetch_exact_bybit_klines(symbol, interval="240", limit=380, min_rows=30)
            if not df_4h_raw.empty:
                df_resamp = _resample_4h_to_12h(df_4h_raw)
                if not df_resamp.empty and len(df_resamp) >= 20:
                    df = df_resamp
                    actual_tf = "720"
                else:
                    df = df_4h_raw
                    actual_tf = "240"
        if df.empty:
            df = fetch_exact_bybit_klines(symbol, interval="60", limit=155, min_rows=20)
            actual_tf = "60"
    else:
        df = fetch_exact_bybit_klines(symbol, interval="60", limit=155, min_rows=20)
        if df.empty:
            df = fetch_exact_bybit_klines(symbol, interval="15", limit=155, min_rows=20)
            actual_tf = "15"

    if df is None or df.empty or len(df) < 20:
        return pd.DataFrame(), actual_tf

    df = df.copy()
    df["ma5"] = df["close"].rolling(5, min_periods=2).mean()
    df["ma9"] = df["close"].rolling(9, min_periods=3).mean()
    df["ma20"] = df["close"].rolling(20, min_periods=5).mean()
    return df.iloc[-120:].reset_index(drop=True), actual_tf
