#!/usr/bin/env python3
"""
Stage 1 Standalone Module — 9:16 YouTube Shorts Capture Video Renderer (1-Coin, 1.2x EN Voice).

Strictly isolated standalone module (ZERO modifications to legacy 16:9 production pipelines).
Designed for single-coin 12h-delayed capture Shorts (~48-55s, 1080x1920 9:16, 30fps H.264/AAC):
  - Matches v12 X Card visual identity: 10px dark gutter + 12px bold metallic Gold outer ring,
    15m 120 bars -> 4H macro (R4) -> 1D macro (R5) smooth chart switches, slim REF/INV left rail,
    custom colored right-axis pills (zero native grey prices), exact minute-precision golden scan pin,
    vertical emerald-gold rocket arrow with animated flame/sparks unlocking R1..R5 sequentially,
    enlarged Bull Medallion Brand Bar + 4 display-only Context Badges (FLOW/CROWD/RS/TAKER),
    bold English subtitle dock, Free Telegram funnel CTA, and 170px YouTube Shorts bottom safe zone.
  - Voice: Native 1.2x (+20%) clean studio English Edge-TTS optimized for YouTube Auto-Dubbing ASR,
    with gentle BGM (0.09) + crisp SFX cues (lock, tp1/tp2/tp3, whoosh, tick).
  - Copy Option 2-A: Pure structural resistance phrasing (ZERO Fibonacci/HVN, ZERO TP/SL/Take Profit,
    ZERO Track A-H, ZERO AI-bull telemetry line, ZERO raw context decimals).
  - Upload Spacing Guard: Built-in 30-minute minimum upload interval (MIN_SHORTS_UPLOAD_INTERVAL_SEC=1800)
    ready for future production cutover after all 3 stages are approved.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import html
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from config import to_float
from post_templates import fmt_price
from video_assets_3d import probe_audio_duration_sec
from voice_bull_v2 import (
    generate_sfx_pack_v2,
    mix_bed_with_tts_track,
    render_bgm_sfx_bed,
)

# =============================================================================
# 1. Core Constants & Upload Spacing Policy
# =============================================================================
SHORTS_W = 1080
SHORTS_H = 1920
SHORTS_OUT_W = 1440  # True 2K QHD 9:16 -> triggers YouTube VP9/AV1 high-clarity codec!
SHORTS_OUT_H = 2560
SHORTS_SCALE_FACTOR = SHORTS_OUT_W / SHORTS_W  # Exact 4/3 (~1.3333x native HiDPI)
SHORTS_IN_FPS = 10
SHORTS_OUT_FPS = 30
SHORTS_VOICE_RATE = "+24%"  # Crisp ~1.24x broadcast cadence optimized for YouTube Auto-Dubbing ASR
SHORTS_ARROW_DRAW_SEC = 0.62
SHORTS_BGM_VOL = 0.08  # Keep BGM ultra-clean so YouTube Auto-Dubbing ASR stays 100% accurate
SHORTS_MAX_DURATION_SEC = 180.0

# 12h delay + 30-minute minimum upload spacing between consecutive Shorts uploads
SHORTS_CAPTURE_DELAY_SEC = 12 * 3600
MIN_SHORTS_UPLOAD_INTERVAL_SEC = 30 * 60  # 1800 seconds (30 min)

# Broadcast studio English voices (clean adult neural timbre — no chipmunk pitch shift)
SHORTS_EN_VOICES = (
    "en-US-AndrewMultilingualNeural",
    "en-US-BrianMultilingualNeural",
    "en-US-GuyNeural",
    "en-US-AriaNeural",
)
SHORTS_VOICE_EQ = (
    "highpass=f=85,"
    "equalizer=f=2800:t=q:w=1.2:g=1.8,"
    "acompressor=threshold=-16dB:ratio=2.2:attack=8:release=70"
)

CONTEXT_BADGE_ORDER = ("FLOW", "CROWD", "RS", "TAKER")
ALLOWED_CONTEXT_BADGE_VALUES = {
    "FLOW": ("ALIGN", "MIX", "DIV"),
    "CROWD": ("BAL", "TILT", "HOT"),
    "RS": ("LEAD", "FLAT", "LAG"),
    "TAKER": ("BID", "MIX", "ASK"),
}
CTX_TONE_MAP = {
    "ALIGN": "ctx-pos",
    "BAL": "ctx-pos",
    "LEAD": "ctx-pos",
    "BID": "ctx-pos",
    "MIX": "ctx-mid",
    "TILT": "ctx-mid",
    "FLAT": "ctx-mid",
    "DIV": "ctx-warn",
    "HOT": "ctx-warn",
    "LAG": "ctx-warn",
    "ASK": "ctx-warn",
}

FORBIDDEN_SHORTS_PATTERNS = (
    r"\bTP\d?\b",
    r"\bSL\b",
    r"\btake[\s-]*profit\b",
    r"\bwin[\s-]*rate\b",
    r"\btrack\s+[a-h]\b",
    r"\btrack_id\b",
    r"\bfibonacci\b",
    r"\bfib\s*\d",
    r"\bhigh[\s-]*volume\s+node\b",
    r"\bhvn\b",
    r"\bneural\s+telemetry\b",
    r"\b12\s*h\s*delayed\b",
    r"\bguaranteed\b",
)

_TTS_SEM = threading.Semaphore(3)


# =============================================================================
# 2. Upload Spacing & Compliance Helpers
# =============================================================================
def compute_next_allowed_upload_ts(
    last_upload_ts: Optional[int],
    now_ts: int,
    min_interval_sec: int = MIN_SHORTS_UPLOAD_INTERVAL_SEC,
) -> int:
    """Return earliest UTC epoch second when the next Shorts upload is permitted."""
    now_i = max(0, int(now_ts or 0))
    gap = max(0, int(min_interval_sec or 0))
    if not last_upload_ts or int(last_upload_ts) <= 0:
        return now_i
    return max(now_i, int(last_upload_ts) + gap)


def is_upload_spacing_ready(
    last_upload_ts: Optional[int],
    now_ts: int,
    min_interval_sec: int = MIN_SHORTS_UPLOAD_INTERVAL_SEC,
) -> Tuple[bool, int]:
    """Check whether >= min_interval_sec has elapsed since last upload. Returns (ready, wait_sec)."""
    next_ts = compute_next_allowed_upload_ts(last_upload_ts, now_ts, min_interval_sec=min_interval_sec)
    wait_sec = max(0, next_ts - max(0, int(now_ts or 0)))
    return (wait_sec == 0), wait_sec


def is_capture_eligible_for_shorts_upload(
    scan_ts_utc: int,
    now_ts: int,
    last_upload_ts: Optional[int] = None,
    delay_sec: int = SHORTS_CAPTURE_DELAY_SEC,
    min_interval_sec: int = MIN_SHORTS_UPLOAD_INTERVAL_SEC,
) -> Tuple[bool, str, int]:
    """Verify both T0 + 12h delay gate AND 30-minute minimum upload spacing."""
    now_i = max(0, int(now_ts or 0))
    release_ts = max(0, int(scan_ts_utc or 0)) + max(0, int(delay_sec or 0))
    if now_i < release_ts:
        return False, "delay_gate_pending", release_ts - now_i
    spacing_ok, wait_s = is_upload_spacing_ready(last_upload_ts, now_i, min_interval_sec=min_interval_sec)
    if not spacing_ok:
        return False, "upload_spacing_cooldown", wait_s
    return True, "ready", 0


def assert_shorts_copy_compliant(text: str, label: str = "copy") -> str:
    """Enforce zero TP/SL/Track/Fibonacci/HVN/AI-telemetry/delay wording across Shorts copy & UI."""
    s = str(text or "")
    for pat in FORBIDDEN_SHORTS_PATTERNS:
        if re.search(pat, s, flags=re.IGNORECASE):
            raise ValueError(f"Forbidden wording ({pat}) detected in Shorts {label}: {s}")
    return s


def sanitize_context_badges(raw_badges: Any) -> List[Dict[str, str]]:
    """Display-only strict allowlist filter; drops None/unknown/raw numbers."""
    if not isinstance(raw_badges, dict):
        return []
    out: List[Dict[str, str]] = []
    for key in CONTEXT_BADGE_ORDER:
        val = raw_badges.get(key)
        if not isinstance(val, str):
            continue
        vu = val.upper().strip()
        if vu in ALLOWED_CONTEXT_BADGE_VALUES[key]:
            out.append({"k": key, "v": vu, "cls": CTX_TONE_MAP.get(vu, "ctx-mid")})
    return out


# =============================================================================
# 3. Formatting, Assets & Candle Helpers
# =============================================================================
def _normalize_symbol_parts(symbol: str) -> Tuple[str, str]:
    sym = str(symbol or "SOLUSDT").upper().strip()
    base = sym[:-4] if (sym.endswith("USDT") and len(sym) > 4) else sym
    return sym, base or sym


def _normalize_exchange(exchange_raw: str) -> str:
    ex = str(exchange_raw or "BINANCE").upper().strip()
    return "BYBIT" if "BYBIT" in ex else "BINANCE"


def _fmt_scan_utc(ts_sec: int) -> str:
    dt = datetime.fromtimestamp(max(0, int(ts_sec or 0)), tz=timezone.utc)
    return dt.strftime("%b %d %H:%M").upper() + " UTC"


def _fmt_usd_compact(v: Any) -> str:
    val = to_float(v, 0.0)
    if val >= 1e9:
        return f"${val / 1e9:.2f}B"
    if val >= 1e6:
        return f"${val / 1e6:.1f}M"
    if val >= 1e3:
        return f"${val / 1e3:.0f}K"
    return "N/A"


def _fmt_usd_spoken(v: Any) -> str:
    val = to_float(v, 0.0)
    if val >= 1e9:
        return f"{val / 1e9:.1f} billion dollar"
    if val >= 1e6:
        return f"{val / 1e6:.0f} million dollar"
    if val >= 1e3:
        return f"{val / 1e3:.0f} thousand dollar"
    return "active perpetual"


def _fmt_price_spoken(px: float) -> str:
    """Spoken-friendly price formatting (strips trailing zeros so TTS never reads 'point eight zero zero')."""
    v = abs(to_float(px, 0.0))
    if v <= 0:
        return "zero"
    if v >= 1000:
        s = f"{v:.1f}"
    elif v >= 10:
        s = f"{v:.2f}"
    elif v >= 1:
        s = f"{v:.3f}"
    elif v >= 0.01:
        s = f"{v:.4f}"
    else:
        s = f"{v:.6f}"
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s


def _price_decimals(px: float) -> int:
    v = abs(to_float(px, 0.0))
    if v <= 0:
        return 4
    if v >= 1000:
        return 2
    if v >= 10:
        return 3
    if v >= 1:
        return 4
    if v >= 0.01:
        return 5
    if v >= 0.0001:
        return 6
    return min(10, max(6, -int(math.floor(math.log10(v))) + 4))


def _monogram_label(ticker: str) -> str:
    clean = re.sub(r"[^A-Z0-9]", "", str(ticker or "").upper())
    if not clean:
        return "?"
    if clean.isdigit():
        return clean[:4]
    if len(clean) <= 3:
        return clean
    if clean.startswith(("1000000", "10000", "1000")) and len(clean) > 4:
        trimmed = re.sub(r"^(1000000|10000|1000)", "", clean)
        if trimmed:
            return trimmed[:2]
    return clean[:2]


def _load_bull_logo_data_uri() -> str:
    root = Path(__file__).resolve().parent
    png_p = root / "assets" / "bull_logo.png"
    if png_p.exists():
        return "data:image/png;base64," + base64.b64encode(png_p.read_bytes()).decode("ascii")
    svg_p = root / "assets" / "bull_logo.svg"
    if svg_p.exists():
        return "data:image/svg+xml;base64," + base64.b64encode(svg_p.read_bytes()).decode("ascii")
    return ""


def _get_local_fonts_css() -> str:
    fdir = Path(__file__).resolve().parent / "assets" / "fonts"
    specs = (
        ("Plus Jakarta Sans", 600, "plus-jakarta-sans-600.woff2"),
        ("Plus Jakarta Sans", 700, "plus-jakarta-sans-700.woff2"),
        ("Plus Jakarta Sans", 800, "plus-jakarta-sans-800.woff2"),
        ("JetBrains Mono", 500, "jetbrains-mono-500.woff2"),
        ("JetBrains Mono", 700, "jetbrains-mono-700.woff2"),
        ("JetBrains Mono", 800, "jetbrains-mono-800.woff2"),
    )
    rules: List[str] = []
    for fam, wt, fname in specs:
        fp = fdir / fname
        if fp.exists():
            rules.append(
                f"@font-face{{font-family:'{fam}';font-style:normal;font-weight:{wt};"
                f"font-display:block;src:url('{fp.resolve().as_uri()}') format('woff2');}}"
            )
    return "\n  ".join(rules)


def _get_lw_charts_tag() -> str:
    js_path = Path(__file__).resolve().parent / "assets" / "lightweight-charts.standalone.production.js"
    if js_path.exists():
        return f'<script src="{js_path.resolve().as_uri()}"></script>'
    return '<script src="https://unpkg.com/lightweight-charts@4.2.0/dist/lightweight-charts.standalone.production.js"></script>'


def _normalize_candles(raw_rows: Any, max_bars: int = 120) -> List[Dict[str, float]]:
    out: List[Dict[str, float]] = []
    if not isinstance(raw_rows, list):
        return out
    seen = set()
    for row in raw_rows:
        try:
            if isinstance(row, dict):
                t_raw = int(to_float(row.get("time", row.get("timestamp", 0)), 0))
                o = to_float(row.get("open", row.get("o")), 0.0)
                h = to_float(row.get("high", row.get("h")), 0.0)
                lo = to_float(row.get("low", row.get("l")), 0.0)
                c = to_float(row.get("close", row.get("c")), 0.0)
                v = max(0.0, to_float(row.get("volume", row.get("v")), 0.0))
            elif isinstance(row, (list, tuple)) and len(row) >= 5:
                t_raw = int(to_float(row[0], 0))
                o = to_float(row[1], 0.0)
                h = to_float(row[2], 0.0)
                lo = to_float(row[3], 0.0)
                c = to_float(row[4], 0.0)
                v = max(0.0, to_float(row[5], 0.0)) if len(row) >= 6 else 0.0
            else:
                continue
            t_sec = t_raw // 1000 if t_raw > 10_000_000_000 else t_raw
            if t_sec <= 0 or min(o, h, lo, c) <= 0 or t_sec in seen:
                continue
            seen.add(t_sec)
            out.append({
                "time": t_sec,
                "open": o,
                "high": max(h, o, c),
                "low": min(lo, o, c),
                "close": c,
                "volume": v,
            })
        except Exception:
            continue
    out.sort(key=lambda x: x["time"])
    if max_bars > 0 and len(out) > max_bars:
        out = out[-max_bars:]
    return out


def _compute_ema_series(candles: List[Dict[str, float]], period: int) -> List[Dict[str, float]]:
    if not candles:
        return []
    k = 2.0 / (period + 1.0)
    ema = float(candles[0]["close"])
    res: List[Dict[str, float]] = []
    for c in candles:
        ema = float(c["close"]) * k + ema * (1.0 - k)
        res.append({"time": int(c["time"]), "value": round(ema, 8)})
    return res


def _build_wave_candles(
    anchors: List[Tuple[int, float]],
    step_sec: int,
    end_ts: int,
    seed: int = 11,
    decimals: int = 3,
    wobble_scale: float = 1.0,
) -> List[Dict[str, float]]:
    """Generate authentic exchange-style OHLCV candles from piecewise (bar_idx, price) anchors."""
    total = int(anchors[-1][0]) + 1
    prev_c = float(anchors[0][1])
    rows: List[Dict[str, float]] = []
    for i in range(total):
        tgt = float(anchors[-1][1])
        for j in range(len(anchors) - 1):
            i0, p0 = int(anchors[j][0]), float(anchors[j][1])
            i1, p1 = int(anchors[j + 1][0]), float(anchors[j + 1][1])
            if i0 <= i <= i1:
                frac = (i - i0) / float(max(1, i1 - i0))
                tgt = p0 + (p1 - p0) * frac
                break
        wobble = (
            math.sin(i * 1.29 + seed) * 0.0044
            + math.cos(i * 2.43 + seed * 1.7) * 0.0030
        ) * wobble_scale
        c = tgt * (1.0 + wobble) if i < (total - 1) else tgt
        o = prev_c
        body = abs(c - o)
        wu = max(o, c) * (0.0018 + 0.0036 * abs(math.sin(i * 2.9 + seed))) * wobble_scale
        wd = min(o, c) * (0.0016 + 0.0032 * abs(math.cos(i * 2.1 + seed))) * wobble_scale
        h = max(o, c) + wu
        lo = max(1e-9, min(o, c) - wd)
        vm = 1.0 + 2.5 * (body / max(o, 1e-9) * 40.0) + (2.4 if (i % 13) == 7 else 0.0)
        vol = round(16000.0 * vm * (0.65 + 0.55 * abs(math.sin(i * 1.9 + seed))), 1)
        ts = int(end_ts) - (total - 1 - i) * int(step_sec)
        rows.append({
            "time": ts,
            "open": round(o, decimals),
            "high": round(h, decimals),
            "low": round(lo, decimals),
            "close": round(c, decimals),
            "volume": vol,
        })
        prev_c = c
    return rows


def build_sample_sol_payload(scan_ts_utc: int = 1798469100) -> Dict[str, Any]:
    """Build a realistic SOLUSDT Binance Perp sample payload (15m 120 bars + 4H 90 bars + 1D 80 bars)."""
    entry = 142.800
    inv = round(entry * 0.94, 3)  # 134.232 (-6.0%)
    levels = [
        {"tier": 1, "label": "R1", "price": 153.510, "pct": 7.5, "rr": 1.3},
        {"tier": 2, "label": "R2", "price": 164.220, "pct": 15.0, "rr": 2.5},
        {"tier": 3, "label": "R3", "price": 182.784, "pct": 28.0, "rr": 4.7},
        {"tier": 4, "label": "R4", "price": 207.060, "pct": 45.0, "rr": 7.5},
        {"tier": 5, "label": "R5", "price": 234.478, "pct": 64.2, "rr": 10.7},
    ]

    # 15m: 120 bars (30 hours) showing base consolidation -> shakeout -> clean momentum breakout into 142.80
    anchors_15m = [
        (0, 138.9), (18, 137.4), (36, 139.6), (52, 136.2),
        (68, 135.4), (82, 137.8), (94, 140.4), (104, 139.3),
        (112, 141.7), (119, entry),
    ]
    # 4H: 90 bars (15 days) showing prior 4H supply ceiling near 180-198 & base re-accumulation
    anchors_4h = [
        (0, 178.0), (14, 194.5), (28, 172.0), (42, 158.0),
        (56, 146.5), (68, 132.8), (78, 136.5), (89, entry),
    ]
    # 1D: 80 bars (~2.7 months) showing macro cycle swing up near 228-238 & clean base breakout
    anchors_1d = [
        (0, 165.0), (14, 212.0), (26, 232.0), (40, 196.0),
        (54, 162.0), (66, 129.5), (74, 137.0), (79, entry),
    ]

    return {
        "symbol": "SOLUSDT",
        "ticker": "SOL",
        "exchange": "BINANCE",
        "market_type": "PERP",
        "is_long_term": False,
        "scan_ts_utc": scan_ts_utc,
        "entry_price": entry,
        "invalidation_price": inv,
        "risk_pct": 6.0,
        "levels": levels,
        "coin_meta": {
            "sector": "Layer 1",
            "market_cap": 84_200_000_000,
            "volume_24h": 3_180_000_000,
        },
        "context_badges": {
            "FLOW": "ALIGN",
            "CROWD": "BAL",
            "RS": "LEAD",
            "TAKER": "BID",
        },
        "candles_15m": _build_wave_candles(anchors_15m, 900, scan_ts_utc, seed=17, decimals=3, wobble_scale=0.9),
        "candles_4h": _build_wave_candles(anchors_4h, 14400, scan_ts_utc, seed=31, decimals=3, wobble_scale=1.35),
        "candles_1d": _build_wave_candles(anchors_1d, 86400, scan_ts_utc, seed=53, decimals=3, wobble_scale=1.65),
    }


# =============================================================================
# 4. Option 2-A Script & Narration Timeline (1.2x Clean Structural Copy)
# =============================================================================
def _normalize_levels(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    entry = max(1e-9, to_float(payload.get("entry_price") or payload.get("price"), 100.0))
    risk_pct = max(1.0, to_float(payload.get("risk_pct") or payload.get("sl_pct"), 6.0))
    raw_lvs = payload.get("levels") or payload.get("display_tps") or []
    out: List[Dict[str, Any]] = []
    defaults = (7.5, 15.0, 28.0, 45.0, 64.2)
    for idx in range(5):
        tier = idx + 1
        src = raw_lvs[idx] if idx < len(raw_lvs) and isinstance(raw_lvs[idx], dict) else {}
        px = to_float(src.get("price"), 0.0)
        pct = to_float(src.get("pct"), 0.0)
        if px <= 0 and pct > 0:
            px = entry * (1.0 + pct / 100.0)
        elif px <= 0:
            pct = defaults[idx]
            px = entry * (1.0 + pct / 100.0)
        elif pct <= 0:
            pct = ((px - entry) / entry) * 100.0
        rr = to_float(src.get("rr"), pct / risk_pct)
        out.append({
            "tier": tier,
            "label": f"R{tier}",
            "price": float(px),
            "price_str": fmt_price(px),
            "pct": round(float(pct), 1),
            "rr": round(float(rr), 1),
        })
    return out


def build_stage1_copy_segments(payload: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    Build all 11 chronological segments for Option 2-A (1.2x Auto-Dubbing optimized, structural phrasing).
    Returns (segments, normalized_levels).
    """
    symbol, base = _normalize_symbol_parts(payload.get("symbol") or payload.get("ticker") or "SOLUSDT")
    entry_p = max(1e-9, to_float(payload.get("entry_price") or payload.get("price"), 142.8))
    risk_pct = max(1.0, to_float(payload.get("risk_pct") or payload.get("sl_pct"), 6.0))
    inv_p = to_float(payload.get("invalidation_price") or payload.get("stop_price"), entry_p * (1.0 - risk_pct / 100.0))
    is_long = bool(payload.get("is_long_term"))
    hz_en = "Macro Horizon" if is_long else "Swing Horizon"

    meta = payload.get("coin_meta") if isinstance(payload.get("coin_meta"), dict) else {}
    sector = str(meta.get("sector") or "Digital Asset")
    mc_str = _fmt_usd_compact(meta.get("market_cap"))
    vol_str = _fmt_usd_compact(meta.get("volume_24h"))
    mc_spoken = _fmt_usd_spoken(meta.get("market_cap"))
    vol_spoken = _fmt_usd_spoken(meta.get("volume_24h"))

    entry_str = fmt_price(entry_p)
    inv_str = fmt_price(inv_p)
    entry_spoken = _fmt_price_spoken(entry_p)
    inv_spoken = _fmt_price_spoken(inv_p)
    levels = _normalize_levels(payload)
    r1, r2, r3, r4, r5 = levels

    r_copy = [
        (
            f"R1 · +{r1['pct']:.1f}% ({r1['price_str']}) · {r1['rr']:.1f}R Near-Term Swing Ceiling",
            f"Level R1 at plus {r1['pct']:.1f} percent, {_fmt_price_spoken(r1['price'])}. First {r1['rr']:.1f} times risk swing ceiling.",
            f"15M · {r1['rr']:.1f}R Near-Term Swing Ceiling",
        ),
        (
            f"R2 · +{r2['pct']:.1f}% ({r2['price_str']}) · {r2['rr']:.1f}R Mid-Range Supply Pivot",
            f"Level R2 at plus {r2['pct']:.1f} percent, {_fmt_price_spoken(r2['price'])}. Key {r2['rr']:.1f} times risk supply and breakout pivot.",
            f"15M · {r2['rr']:.1f}R Key Supply & Breakout Pivot",
        ),
        (
            f"R3 · +{r3['pct']:.1f}% ({r3['price_str']}) · {r3['rr']:.1f}R 4H Upper Swing Resistance",
            f"Level R3 at plus {r3['pct']:.1f} percent, {_fmt_price_spoken(r3['price'])}. The {r3['rr']:.1f} times risk 4-hour upper swing resistance.",
            f"15M · {r3['rr']:.1f}R 4H Upper Swing Zone",
        ),
        (
            f"4H Macro · R4 +{r4['pct']:.1f}% ({r4['price_str']}) · {r4['rr']:.1f}R Daily Supply Ceiling",
            f"Switching to 4-hour macro. Level R4 at plus {r4['pct']:.1f} percent, {_fmt_price_spoken(r4['price'])}, the {r4['rr']:.1f} times risk daily supply ceiling.",
            f"4H MACRO · {r4['rr']:.1f}R Daily Supply Ceiling",
        ),
        (
            f"1D Macro · R5 +{r5['pct']:.1f}% ({r5['price_str']}) · {r5['rr']:.1f}R Weekly Structural Band",
            f"Expanding to daily macro. Level R5 at plus {r5['pct']:.1f} percent, {_fmt_price_spoken(r5['price'])}, the {r5['rr']:.1f} times risk weekly structural band.",
            f"1D MACRO · {r5['rr']:.1f}R Weekly Structural Band",
        ),
    ]

    segments: List[Dict[str, Any]] = [
        {
            "key": "hook",
            "sub_en": f"BULL SCANNER · ${base} ({hz_en}) · Scanning 15m Chart",
            "tts_en": f"Bullish Coin Scanner active! Scanning {base} live on the 15-minute chart.",
        },
        {
            "key": "profile",
            "sub_en": f"Sector: {sector} · MC: {mc_str} · 24H Vol: {vol_str}",
            "tts_en": f"{base}, {sector} sector, {mc_spoken} market cap and {vol_spoken} daily volume.",
        },
        {
            "key": "zone",
            "sub_en": f"Scan Locked {entry_str} · Invalidation Floor {inv_str} (-{risk_pct:.1f}%)",
            "tts_en": f"Scan locked at {entry_spoken}. Strategy invalidation floor fixed at {inv_spoken}. Mapping resistance levels now.",
        },
    ]

    for idx_t, lv in enumerate(levels, start=1):
        sub_txt, tts_txt, badge_note = r_copy[idx_t - 1]
        lv["note_en"] = badge_note
        segments.append({
            "key": f"tp{idx_t}",
            "tier": idx_t,
            "sub_en": sub_txt,
            "tts_en": tts_txt,
        })

    segments.extend([
        {
            "key": "summary",
            "sub_en": f"R1–R5 Resistance Map · {entry_str} → {r5['price_str']} (+{r5['pct']:.1f}%)",
            "tts_en": f"Complete resistance map from level R1 to level R5 for {base}, reaching plus {r5['pct']:.1f} percent from scan reference.",
        },
        {
            "key": "teaser",
            "sub_en": "Exact scanner criteria drop in our upcoming peak recap! Subscribe & hit the bell!",
            "tts_en": f"Exact scanner criteria for {base} drop in our upcoming peak recap video. Subscribe and hit the bell!",
        },
        {
            "key": "exit",
            "sub_en": "Free Telegram @bcs_scn_247 · Full Delayed Feed & Live Access Guide (Bio Link)",
            "tts_en": "Join our free Telegram via the profile bio link for the full delayed feed and real-time access guide. Bullish Coin Scanner.",
        },
    ])

    for sg in segments:
        assert_shorts_copy_compliant(sg["sub_en"], f"{sg['key']}.sub_en")
        assert_shorts_copy_compliant(sg["tts_en"], f"{sg['key']}.tts_en")

    return segments, levels


def _estimate_tts_sec_1_2x(text: str) -> float:
    words = len(re.findall(r"\S+", str(text or "")))
    return max(2.0, round(words / 3.55 + 0.25, 2))


def plan_stage1_timeline(
    segments: List[Dict[str, Any]],
    measured_durs: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    """
    Build tight, zero-dead-air chronological timeline for 1-coin Capture Shorts (~48-54s).
    Motion sequence:
      hook + profile -> 15m live candle stream (NO lines/spoilers)
      detectAt       -> SCAN REF box + REF/INV lines + 4 Context Badges + lock SFX -> zone voice
      tp1..tp3       -> 15m rocket arrow launch -> arrival unlocks line/pill/chip + SFX + voice
      tp4            -> 4H MACRO switch (whoosh SFX) + rocket arrow -> R4 unlock + SFX + voice
      tp5            -> 1D MACRO switch (whoosh SFX) + rocket arrow -> R5 unlock + SFX + voice
      summary        -> Full R1-R5 glow hold
      teaser + exit  -> Free Telegram CTA pulse + outro
    """
    durs = measured_durs if isinstance(measured_durs, dict) else {}
    planned_segs: List[Dict[str, Any]] = []
    tp_timings: Dict[int, Dict[str, float]] = {}
    sfx_schedule: List[Dict[str, Any]] = []
    phase_bounds: Dict[str, float] = {"candleStart": 0.0}

    cursor = 0.25
    for seg in segments:
        key = seg["key"]
        dur = max(1.8, to_float(durs.get(key), _estimate_tts_sec_1_2x(seg["tts_en"])))

        if key == "hook":
            t0 = round(cursor, 2)
            t1 = round(t0 + dur, 2)
            phase_bounds["hookEnd"] = t1
            cursor = t1
        elif key == "profile":
            t0 = round(cursor + 0.22, 2)
            t1 = round(t0 + dur, 2)
            phase_bounds["profileStart"] = t0
            phase_bounds["profileEnd"] = t1
            # Brief 0.45s final candle burst directly into detection lock (NO 6s AI bull stall!)
            detect_at = round(t1 + 0.45, 2)
            phase_bounds["detectAt"] = detect_at
            cursor = detect_at
        elif key == "zone":
            t0 = round(phase_bounds["detectAt"] + 0.12, 2)
            t1 = round(t0 + dur, 2)
            sfx_schedule.append({"key": "lock", "at": round(phase_bounds["detectAt"], 2), "vol": 0.44})
            cursor = t1
        elif key.startswith("tp"):
            tier = int(seg["tier"])
            gap = 0.24 if tier in (4, 5) else 0.14
            draw_start = round(cursor + gap, 2)
            arrived_at = round(draw_start + SHORTS_ARROW_DRAW_SEC, 2)
            # Trigger narration right as rocket locks onto level so chime + subtitle + unlock align cleanly
            t0 = round(arrived_at - 0.10, 2)
            t1 = round(max(arrived_at + 0.40, t0 + dur), 2)
            tp_timings[tier] = {
                "drawStart": draw_start,
                "arrivedAt": arrived_at,
                "voiceEnd": t1,
            }
            if tier in (4, 5):
                sfx_schedule.append({"key": "whoosh", "at": round(draw_start - 0.10, 2), "vol": 0.30})
            sfx_key = "tp1" if tier == 1 else ("tp2" if tier in (2, 4) else "tp3")
            sfx_schedule.append({"key": sfx_key, "at": round(arrived_at - 0.04, 2), "vol": 0.42})
            cursor = t1
        elif key == "summary":
            t0 = round(cursor + 0.28, 2)
            t1 = round(t0 + dur, 2)
            phase_bounds["summaryStart"] = t0
            cursor = t1
        elif key == "teaser":
            t0 = round(cursor + 0.24, 2)
            t1 = round(t0 + dur, 2)
            phase_bounds["teaserStart"] = t0
            sfx_schedule.append({"key": "tick", "at": round(t0, 2), "vol": 0.30})
            cursor = t1
        else:  # exit
            t0 = round(cursor + 0.20, 2)
            t1 = round(t0 + dur, 2)
            phase_bounds["exitStart"] = t0
            cursor = t1

        s_out = dict(seg)
        s_out["t0"] = t0
        s_out["t1"] = t1
        planned_segs.append(s_out)

    total_sec = round(min(SHORTS_MAX_DURATION_SEC - 2.0, cursor + 0.90), 2)
    return {
        "segments": planned_segs,
        "tp_timings": tp_timings,
        "phase_bounds": phase_bounds,
        "sfx_schedule": sfx_schedule,
        "total_sec": total_sec,
    }


# =============================================================================
# 5. Native 1.2x Clean Studio English Edge-TTS Synthesizer
# =============================================================================
def _run_edge_tts_once(text: str, voice: str, rate: str, out_path: str) -> Tuple[bool, str]:
    err_box: List[str] = []

    def _worker():
        loop = asyncio.new_event_loop()
        try:
            asyncio.set_event_loop(loop)
            import edge_tts

            async def _go():
                comm = edge_tts.Communicate(text=text, voice=voice, rate=rate, pitch="+0Hz")
                await comm.save(out_path)

            loop.run_until_complete(_go())
        except Exception as exc:
            err_box.append(str(exc))
        finally:
            try:
                loop.close()
            except Exception:
                pass

    with _TTS_SEM:
        th = threading.Thread(target=_worker, daemon=True)
        th.start()
        th.join(timeout=24.0)
    ok = (not th.is_alive()) and os.path.exists(out_path) and os.path.getsize(out_path) > 400
    return ok, ("; ".join(err_box)[:160] if err_box else "")


def synth_shorts_en_segment(text: str, out_mp3: str, rate: str = SHORTS_VOICE_RATE) -> Tuple[bool, float, str]:
    """Synthesize crisp native 1.2x (+20%) English broadcast voiceover + studio EQ."""
    clean = str(text or "").strip()
    if not clean:
        return False, 0.0, "empty"
    os.makedirs(os.path.dirname(os.path.abspath(out_mp3)), exist_ok=True)
    raw_tmp = out_mp3 + ".raw.mp3"
    errs: List[str] = []
    raw_ok = False

    for v_idx, voice in enumerate(SHORTS_EN_VOICES):
        ok, err = _run_edge_tts_once(clean, voice, rate, raw_tmp)
        if not ok and v_idx == 0:
            time.sleep(0.6)
            ok, err = _run_edge_tts_once(clean, voice, rate, raw_tmp)
        if ok:
            raw_ok = True
            break
        if err:
            errs.append(f"{voice}:{err}")

    if not raw_ok:
        try:
            from gtts import gTTS
            gTTS(text=clean, lang="en").save(raw_tmp)
            if os.path.exists(raw_tmp) and os.path.getsize(raw_tmp) > 300:
                raw_ok = True
        except Exception as ge:
            errs.append(f"gTTS:{ge}")

    if not raw_ok:
        return False, _estimate_tts_sec_1_2x(clean), ("; ".join(errs)[:180] or "tts failed")

    if shutil.which("ffmpeg"):
        res = subprocess.run(
            [
                "ffmpeg", "-y", "-loglevel", "error",
                "-i", raw_tmp,
                "-filter:a", SHORTS_VOICE_EQ,
                "-c:a", "libmp3lame", "-b:a", "192k", "-ar", "48000",
                out_mp3,
            ],
            capture_output=True, text=True, timeout=25,
        )
        if res.returncode == 0 and os.path.exists(out_mp3) and os.path.getsize(out_mp3) > 300:
            try:
                os.remove(raw_tmp)
            except OSError:
                pass
        else:
            os.replace(raw_tmp, out_mp3)
    else:
        os.replace(raw_tmp, out_mp3)

    dur = probe_audio_duration_sec(out_mp3, default_sec=_estimate_tts_sec_1_2x(clean))
    return True, round(float(dur), 3), ""


# =============================================================================
# 6. Multi-Timeframe Frame Bundle Builder (15m / 4H / 1D)
# =============================================================================
def _build_tf_bundle(
    candles: List[Dict[str, float]],
    tf_key: str,
    tf_label: str,
    entry_p: float,
    inv_p: float,
    levels: List[Dict[str, Any]],
) -> Dict[str, Any]:
    if not candles or len(candles) < 8:
        raise ValueError(f"Insufficient candles for {tf_key}: {len(candles) if candles else 0}")

    step_s = max(60, int(candles[-1]["time"]) - int(candles[-2]["time"]))
    left_pad = max(6, int(round(len(candles) * 0.095)))
    # Slim golden rocket needs minimal right runway -> wider, bolder candles on mobile!
    right_pad = max(10, int(round(len(candles) * 0.135)))
    ws_head = [{"time": int(candles[0]["time"]) - step_s * i} for i in range(left_pad, 0, -1)]
    ws_tail = [{"time": int(candles[-1]["time"]) + step_s * i} for i in range(1, right_pad + 1)]

    ema9 = _compute_ema_series(candles, 9)
    ema20 = _compute_ema_series(candles, 20)
    vol = [
        {
            "time": int(c["time"]),
            "value": float(c["volume"]),
            "color": "rgba(34,229,155,0.44)" if c["close"] >= c["open"] else "rgba(255,91,105,0.44)",
        }
        for c in candles
    ]

    c_lo = min(float(c["low"]) for c in candles)
    c_hi = max(float(c["high"]) for c in candles)
    c_span = max(c_hi - c_lo, entry_p * 0.04)

    return {
        "key": tf_key,
        "tfLabel": tf_label,
        "candles": candles,
        "vol": vol,
        "ema9": ema9,
        "ema20": ema20,
        "wsHead": ws_head,
        "wsTail": ws_tail,
        "candLow": round(c_lo - c_span * 0.14, 8),
        "candHigh": round(c_hi + c_span * 0.14, 8),
        "invBound": round(min(c_lo, inv_p) - max(c_span * 0.12, (entry_p - inv_p) * 0.45), 8),
        "topPadBase": round(max(c_span * 0.12, entry_p * 0.025), 8),
        "levelPrices": [float(lv["price"]) for lv in levels],
    }


def _ensure_macro_candles(
    payload: Dict[str, Any],
    key: str,
    step_sec: int,
    n_bars: int,
    peak_hint: float,
    scan_ts_utc: int,
    entry_p: float,
    decimals: int,
    seed: int,
) -> List[Dict[str, float]]:
    cands = _normalize_candles(payload.get(key), max_bars=n_bars)
    if len(cands) >= 16:
        return cands
    # Synthesize smooth historical macro structure ending cleanly at entry_p
    p_hi = max(entry_p * 1.12, peak_hint * 0.94)
    p_lo = entry_p * 0.89
    anchors = [
        (0, entry_p * 1.08),
        (int(n_bars * 0.18), p_hi * 0.92),
        (int(n_bars * 0.34), p_hi),
        (int(n_bars * 0.54), entry_p * 1.10),
        (int(n_bars * 0.74), p_lo),
        (int(n_bars * 0.88), entry_p * 0.96),
        (n_bars - 1, entry_p),
    ]
    return _build_wave_candles(anchors, step_sec, scan_ts_utc, seed=seed, decimals=decimals, wobble_scale=1.35)


# =============================================================================
# 7. 9:16 Vertical Shorts HTML/JS Renderer (Playwright Deterministic Frame Engine)
# =============================================================================
def build_stage1_shorts_html(
    payload: Dict[str, Any],
    levels: List[Dict[str, Any]],
    timeline: Dict[str, Any],
) -> str:
    symbol, base = _normalize_symbol_parts(payload.get("symbol") or payload.get("ticker") or "SOLUSDT")
    exchange = _normalize_exchange(payload.get("exchange") or "BINANCE")
    market_type = str(payload.get("market_type") or "PERP").upper()
    scan_ts = int(to_float(payload.get("scan_ts_utc"), int(time.time())))
    scan_utc = _fmt_scan_utc(scan_ts)
    entry_p = max(1e-9, to_float(payload.get("entry_price") or payload.get("price"), 142.8))
    risk_pct = max(1.0, to_float(payload.get("risk_pct") or payload.get("sl_pct"), 6.0))
    inv_p = to_float(payload.get("invalidation_price") or payload.get("stop_price"), entry_p * (1.0 - risk_pct / 100.0))
    decimals = _price_decimals(entry_p)

    meta = payload.get("coin_meta") if isinstance(payload.get("coin_meta"), dict) else {}
    sector = str(meta.get("sector") or "Digital Asset")
    mc_str = _fmt_usd_compact(meta.get("market_cap"))
    vol_str = _fmt_usd_compact(meta.get("volume_24h"))

    c_15m = _normalize_candles(payload.get("candles_15m") or payload.get("candles"), max_bars=120)
    if len(c_15m) < 20:
        c_15m = _build_wave_candles(
            [(0, entry_p * 0.96), (40, entry_p * 0.94), (80, entry_p * 0.97), (119, entry_p)],
            900, scan_ts, seed=19, decimals=decimals,
        )
    c_4h = _ensure_macro_candles(payload, "candles_4h", 14400, 90, levels[3]["price"], scan_ts, entry_p, decimals, seed=31)
    c_1d = _ensure_macro_candles(payload, "candles_1d", 86400, 80, levels[4]["price"], scan_ts, entry_p, decimals, seed=53)

    f_15m = _build_tf_bundle(c_15m, "15m", "15M", entry_p, inv_p, levels)
    f_4h = _build_tf_bundle(c_4h, "4h", "4H", entry_p, inv_p, levels)
    f_1d = _build_tf_bundle(c_1d, "1d", "1D", entry_p, inv_p, levels)

    ctx_badges = sanitize_context_badges(payload.get("context_badges"))
    if not ctx_badges:
        ctx_badges = [
            {"k": "FLOW", "v": "MIX", "cls": "ctx-mid"},
            {"k": "CROWD", "v": "BAL", "cls": "ctx-pos"},
            {"k": "RS", "v": "FLAT", "cls": "ctx-mid"},
            {"k": "TAKER", "v": "MIX", "cls": "ctx-mid"},
        ]

    bull_uri = _load_bull_logo_data_uri()
    fonts_css = _get_local_fonts_css()
    lw_tag = _get_lw_charts_tag()
    mono = _monogram_label(base)
    icon_fs = "28px" if len(mono) <= 2 else ("22px" if len(mono) == 3 else "18px")

    r_strip_html = "".join(
        f'<div class="rchip rchip-locked" id="rchip-{lv["tier"]}">'
        f'<div class="rchip-top"><span class="rchip-k">{lv["label"]}</span><span class="rchip-v" id="rchip-v-{lv["tier"]}">🔒</span></div>'
        f'<div class="rchip-p" id="rchip-p-{lv["tier"]}">•••</div>'
        f'</div>'
        for lv in levels
    )

    tg_svg_brand = (
        '<svg class="tg-ico-sm" viewBox="0 0 24 24" aria-hidden="true">'
        '<circle cx="12" cy="12" r="12" fill="#2AABEE"/>'
        '<path fill="#FFFFFF" d="M17.9 6.8L15.6 17.6c-.17.77-.63.96-1.28.6l-3.54-2.61-1.71 1.64c-.19.19-.35.35-.72.35l.25-3.61 6.57-5.94c.29-.25-.06-.4-.44-.15L6.61 13l-3.5-1.09c-.76-.24-.78-.76.16-1.13l13.68-5.27c.63-.23 1.19.15.95 1.29z"/>'
        '</svg>'
    )
    tg_svg_cta = (
        '<svg class="tg-ico-cta" viewBox="0 0 24 24" aria-hidden="true">'
        '<circle cx="12" cy="12" r="12" fill="#0A101E"/>'
        '<path fill="#2AABEE" d="M17.9 6.8L15.6 17.6c-.17.77-.63.96-1.28.6l-3.54-2.61-1.71 1.64c-.19.19-.35.35-.72.35l.25-3.61 6.57-5.94c.29-.25-.06-.4-.44-.15L6.61 13l-3.5-1.09c-.76-.24-.78-.76.16-1.13l13.68-5.27c.63-.23 1.19.15.95 1.29z"/>'
        '</svg>'
    )

    ctx_html = "".join(
        f'<div class="ctx-pill ctx-wait" id="ctx-{i}" data-cls="{b["cls"]}" data-val="{html.escape(b["v"])}">'
        f'<span class="ctx-dot"></span>'
        f'<span class="ctx-k">{html.escape(b["k"])}:</span>'
        f'<span class="ctx-v" id="ctx-v-{i}">SCAN</span>'
        f'</div>'
        for i, b in enumerate(ctx_badges)
    )

    cfg_js = {
        "symbol": symbol,
        "base": base,
        "exchange": exchange,
        "marketType": market_type,
        "scanUtc": scan_utc,
        "decimals": decimals,
        "inFps": SHORTS_IN_FPS,
        "totalSec": timeline["total_sec"],
        "entryPrice": entry_p,
        "entryStr": fmt_price(entry_p),
        "invPrice": inv_p,
        "invStr": fmt_price(inv_p),
        "riskPct": round(risk_pct, 1),
        "levels": levels,
        "tpTimings": {str(k): v for k, v in timeline["tp_timings"].items()},
        "phaseBounds": timeline["phase_bounds"],
        "segs": [{"t0": s["t0"], "t1": s["t1"], "sub": s["sub_en"], "key": s["key"]} for s in timeline["segments"]],
        "frames": {"15m": f_15m, "4h": f_4h, "1d": f_1d},
        "defaultSub": f"BULL SCANNER · ${base} · Scanning 15m Chart",
    }
    cfg_json = json.dumps(cfg_js, ensure_ascii=False, separators=(",", ":"))

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width={SHORTS_W}, height={SHORTS_H}, initial-scale=1.0" />
{lw_tag}
<style>
  {fonts_css}
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  html, body {{
    width: {SHORTS_W}px; height: {SHORTS_H}px; background: #0A101E; color: #FFFFFF;
    font-family: 'Plus Jakarta Sans', 'Segoe UI', sans-serif; overflow: hidden;
    -webkit-font-smoothing: antialiased;
  }}
  .frame-shell {{ width: {SHORTS_W}px; height: {SHORTS_H}px; padding: 3px; background: #0A101E; display: flex; }}
  .frame-ring {{
    width: 100%; height: 100%; padding: 8px; border-radius: 30px; display: flex;
    background: linear-gradient(145deg, #FEF9C3 0%, #FBBF24 22%, #F59E0B 48%, #FEF08A 74%, #D97706 100%);
    box-shadow: 0 0 26px rgba(251,191,36,0.56);
  }}
  .canvas {{
    width: 100%; height: 100%; border-radius: 22px; padding: 20px 8px 164px 8px;
    display: flex; flex-direction: column; gap: 9px; position: relative; overflow: hidden;
    background:
      radial-gradient(ellipse 680px 380px at 80% 4%, rgba(251,191,36,0.24), transparent 72%),
      radial-gradient(ellipse 520px 280px at 14% 8%, rgba(56,189,248,0.12), transparent 72%),
      radial-gradient(ellipse 900px 720px at 50% 46%, rgba(30,45,78,0.58), transparent 78%),
      #0E1526;
    box-shadow: inset 0 1px 0 rgba(255,255,255,0.26);
  }}

  /* Top Stage & Progress Bar */
  .shorts-top {{ display: flex; align-items: center; justify-content: space-between; padding: 0 4px; flex-shrink: 0; }}
  .shorts-tag {{
    font-family: 'JetBrains Mono', monospace; font-size: 17.5px; font-weight: 800; letter-spacing: 0.6px;
    padding: 6px 14px; border-radius: 999px; color: #FEF08A;
    background: rgba(251,191,36,0.18); border: 1.6px solid rgba(251,191,36,0.62);
  }}
  .shorts-tag-macro {{
    color: #FEF9C3; background: rgba(251,191,36,0.28); border-color: #FDE047;
  }}
  .top-right {{ display: flex; align-items: center; gap: 8px; }}
  .tf-pills {{ display: flex; gap: 6px; }}
  .tfp {{
    font-family: 'JetBrains Mono', monospace; font-size: 16.5px; font-weight: 800;
    padding: 5px 12px; border-radius: 999px; color: #94A3B8;
    background: rgba(15,23,42,0.84); border: 1.4px solid rgba(148,163,184,0.34);
  }}
  .tfp-on {{ color: #070A10; background: #FBBF24; border-color: #FEF08A; }}
  .tfp-macro {{ color: #070A10; background: linear-gradient(180deg, #FEF08A 0%, #FBBF24 100%); border-color: #FFFBEB; box-shadow: 0 0 14px rgba(251,191,36,0.55); }}
  .clock-pill {{
    font-family: 'JetBrains Mono', monospace; font-size: 16.5px; font-weight: 800;
    color: #E2E8F0; background: rgba(15,23,42,0.86); border: 1.4px solid rgba(148,163,184,0.36);
    padding: 5px 12px; border-radius: 999px;
  }}

  /* Coin Header */
  .header {{ height: 92px; display: flex; align-items: center; justify-content: space-between; padding: 0 4px; flex-shrink: 0; }}
  .h-left {{ display: flex; align-items: center; gap: 14px; }}
  .coin-icon-wrap {{
    width: 78px; height: 78px; border-radius: 50%; display: flex; align-items: center; justify-content: center;
    font-weight: 800; flex-shrink: 0; border: 2.8px solid #FBBF24; color: #FEF08A; font-size: {icon_fs};
    background: radial-gradient(circle at 32% 24%, #1B3B5F, #0F172A);
    box-shadow: 0 0 0 4px rgba(251,191,36,0.18), 0 8px 20px rgba(0,0,0,0.45);
  }}
  .ticker-main {{ font-size: 64px; font-weight: 800; letter-spacing: -1.4px; line-height: 0.94; color: #FFFFFF; }}
  .ticker-sub {{ font-family: 'JetBrains Mono', monospace; font-size: 21px; font-weight: 700; color: #E2E8F0; margin-top: 4px; }}
  .status-pill {{
    padding: 14px 24px; border-radius: 999px; font-size: 21.5px; font-weight: 800; letter-spacing: 0.6px;
    text-transform: uppercase; white-space: nowrap;
    background: linear-gradient(180deg, #FEF08A 0%, #FBBF24 52%, #E5940A 100%);
    color: #070A10; box-shadow: 0 0 28px rgba(251,191,36,0.52);
  }}
  .status-pill-bright {{
    background: linear-gradient(180deg, #FFFBEB 0%, #FDE047 50%, #F59E0B 100%);
    color: #070A10; box-shadow: 0 0 34px rgba(253,224,71,0.68);
  }}

  /* Tall 9:16 Hero Chart Panel (maximised width & height) */
  .chart-panel {{
    flex: 1; min-height: 860px; background: linear-gradient(180deg, #152138 0%, #131D31 100%);
    border: 1.8px solid rgba(148,163,184,0.34); border-radius: 18px;
    display: flex; flex-direction: column; overflow: hidden; position: relative;
    box-shadow: 0 14px 38px rgba(0,0,0,0.44), inset 0 1px 0 rgba(255,255,255,0.14);
  }}
  .chart-topbar {{
    height: 48px; padding: 6px 12px 0 12px; display: flex; align-items: center; justify-content: space-between;
    font-family: 'JetBrains Mono', monospace; font-size: 16.5px; font-weight: 700; flex-shrink: 0;
  }}
  .tb-left {{ display: flex; align-items: center; gap: 9px; color: #E2E8F0; }}
  .tb-sym {{ color: #FFFFFF; font-weight: 800; font-size: 18px; }}
  .tb-ohlc {{ display: flex; gap: 6px; font-size: 15.5px; color: #CBD5E1; }}
  .ohlc-up {{ color: #4DF5B5; font-weight: 800; }}
  .ohlc-dn {{ color: #FF8590; font-weight: 800; }}
  .tb-ema {{ display: inline-flex; align-items: center; gap: 4px; color: #F1F5F9; font-size: 15.5px; font-weight: 800; }}
  .tb-ema9-dash {{ display: inline-block; width: 11px; height: 3px; background: #38BDF8; border-radius: 1.5px; }}
  .tb-ema20-dash {{ display: inline-block; width: 12px; height: 3px; background: #FBBF24; border-radius: 1.5px; }}
  .tb-scan {{
    color: #FEF08A; background: rgba(251,191,36,0.20); border: 1.5px solid rgba(251,191,36,0.62);
    padding: 4px 11px; border-radius: 8px; font-size: 15.5px; font-weight: 800; white-space: nowrap;
  }}
  #chart-stage {{ flex: 1; width: 100%; position: relative; overflow: hidden; }}
  #chart-el {{ width: 100%; height: 100%; position: relative; }}
  #callout-layer {{ position: absolute; inset: 0; pointer-events: none; z-index: 20; overflow: hidden; }}
  #rocket-svg {{ position: absolute; inset: 0; width: 100%; height: 100%; pointer-events: none; z-index: 24; overflow: visible; }}

  .chart-status-pill {{
    position: absolute; left: 12px; top: 10px; z-index: 28; height: 40px; padding: 0 16px; border-radius: 999px;
    display: inline-flex; align-items: center; gap: 9px; font-size: 19px; font-weight: 800; letter-spacing: 0.5px;
    background: rgba(14,22,38,0.92); border: 1.8px solid rgba(251,191,36,0.78); color: #FEF08A;
  }}
  .csp-dot {{ width: 10px; height: 10px; border-radius: 50%; background: #FBBF24; box-shadow: 0 0 12px rgba(251,191,36,0.95); }}
  .csp-macro {{ background: rgba(34,25,10,0.94); border-color: #FDE047; color: #FFFBEB; }}
  .csp-macro .csp-dot {{ background: #FEF08A; box-shadow: 0 0 14px rgba(253,224,71,0.98); }}

  /* Profile Spec Overlay Card (visible cleanly during profile segment only) */
  .profile-toast {{
    position: absolute; left: 14px; top: 60px; z-index: 27;
    display: flex; gap: 8px; opacity: 0; pointer-events: none;
  }}
  .pt-chip {{
    font-family: 'JetBrains Mono', monospace; font-size: 17px; font-weight: 800;
    padding: 7px 13px; border-radius: 10px; color: #F8FAFC;
    background: rgba(11,18,34,0.94); border: 1.6px solid rgba(56,189,248,0.60);
  }}
  .pt-chip b {{ color: #7DD3FC; margin-right: 5px; }}

  /* Left Rail & Right Axis Custom Overlays (XL Mobile Legibility) */
  .left-rail-mask {{ position: absolute; left: 0; top: 0; bottom: 31px; background: linear-gradient(90deg, #131D31 0%, #131D31 86%, rgba(19,29,49,0) 100%); z-index: 12; }}
  .vol-divider {{ position: absolute; height: 1px; background: linear-gradient(90deg, rgba(148,163,184,0.10), rgba(148,163,184,0.24) 50%, rgba(148,163,184,0.10)); z-index: 14; }}
  .vol-tag {{ position: absolute; font-family: 'JetBrains Mono', monospace; font-size: 15.5px; font-weight: 800; color: #CBD5E1; z-index: 18; }}
  .left-lvl {{ position: absolute; left: 4px; transform: translateY(-50%); text-align: right; z-index: 18; line-height: 1.00; }}
  .left-lvl-title {{ font-size: 23px; font-weight: 800; white-space: nowrap; }}
  .left-lvl-pct {{ font-family: 'JetBrains Mono', monospace; font-size: 18px; font-weight: 800; margin-top: 2px; }}
  .ll-gold .left-lvl-title {{ color: #FDE047; }} .ll-gold .left-lvl-pct {{ color: #FCD34D; }}
  .ll-gold-bright .left-lvl-title {{ color: #FFFBEB; }} .ll-gold-bright .left-lvl-pct {{ color: #FEF08A; }}
  .ll-white .left-lvl-title {{ color: #FFFFFF; }}
  .ll-red .left-lvl-title {{ color: #FF8590; }} .ll-red .left-lvl-pct {{ color: #FF8590; }}

  .rp-pill {{
    position: absolute; transform: translateY(-50%); height: 40px; border-radius: 9px;
    display: flex; align-items: center; justify-content: center;
    font-family: 'JetBrains Mono', monospace; font-weight: 800; z-index: 25; white-space: nowrap;
  }}
  .rp-gold {{ background: linear-gradient(180deg, #FEF08A 0%, #FBBF24 100%); color: #070A10; box-shadow: 0 3px 14px rgba(251,191,36,0.48); }}
  .rp-gold-bright {{ background: linear-gradient(180deg, #FFFBEB 0%, #FDE047 52%, #F59E0B 100%); color: #070A10; box-shadow: 0 3px 18px rgba(253,224,71,0.58); }}
  .rp-gold-soft {{ background: rgba(251,191,36,0.28); border: 1.6px solid rgba(251,191,36,0.85); color: #FEF08A; }}
  .rp-white {{ background: linear-gradient(180deg, #FFFFFF 0%, #E2E8F0 100%); color: #070A10; }}
  .rp-red {{ background: linear-gradient(180deg, #FF6B78 0%, #EF4444 100%); color: #FFFFFF; }}

  .scan-ref-box {{
    position: absolute; background: linear-gradient(180deg, rgba(251,191,36,0.22) 0%, rgba(251,191,36,0.08) 100%);
    border: 2px solid rgba(251,191,36,0.92); border-radius: 8px; z-index: 15;
    box-shadow: 0 0 22px rgba(251,191,36,0.28);
  }}
  .scan-ref-box-lbl {{
    position: absolute; left: 50%; top: -30px; transform: translateX(-50%);
    font-size: 18px; font-weight: 800; color: #FEF08A; white-space: nowrap;
  }}
  .scan-time-tick {{ position: absolute; bottom: 29px; width: 2px; height: 7px; background: #FBBF24; transform: translateX(-50%); z-index: 28; }}
  .scan-time-pill {{
    position: absolute; bottom: 2px; transform: translateX(-50%); height: 28px; padding: 0 14px; border-radius: 7px;
    background: rgba(251,191,36,0.24); border: 1.5px solid rgba(251,191,36,0.78); color: #FEF08A;
    font-family: 'JetBrains Mono', monospace; font-size: 17px; font-weight: 800;
    display: flex; align-items: center; white-space: nowrap; z-index: 28;
  }}
  .rocket-callout {{
    position: absolute; z-index: 27; border-radius: 11px; padding: 7px 14px;
    font-family: 'JetBrains Mono', monospace; font-size: 21px; font-weight: 800; white-space: nowrap;
    background: rgba(36,27,11,0.96); border: 2px solid #FBBF24; color: #FEF08A;
    box-shadow: 0 6px 24px rgba(251,191,36,0.52); transform: translateY(-50%);
  }}
  .rocket-callout-bright {{
    background: linear-gradient(180deg, rgba(52,38,14,0.97) 0%, rgba(28,20,8,0.98) 100%);
    border-color: #FEF08A; color: #FFFBEB; box-shadow: 0 6px 28px rgba(253,224,71,0.62);
  }}

  /* Slimmer, Higher-Contrast R1-R5 5-Tier Strip (~64px tall, XL readable numbers!) */
  .r-strip {{ display: grid; grid-template-columns: repeat(5, 1fr); gap: 6px; flex-shrink: 0; }}
  .rchip {{
    border-radius: 11px; padding: 6px 4px; text-align: center;
    font-family: 'JetBrains Mono', monospace;
  }}
  .rchip-top {{ display: flex; align-items: baseline; justify-content: center; gap: 5px; line-height: 1.1; }}
  .rchip-locked {{
    background: rgba(15,23,42,0.84); border: 1.5px solid rgba(148,163,184,0.28);
  }}
  .rchip-locked .rchip-k {{ font-size: 17px; font-weight: 800; color: #94A3B8; }}
  .rchip-locked .rchip-v {{ font-size: 17px; font-weight: 800; color: #64748B; }}
  .rchip-locked .rchip-p {{ font-size: 14.5px; font-weight: 700; color: #475569; margin-top: 3px; }}

  .rchip-open {{
    background: linear-gradient(180deg, #1B2844 0%, #141F35 100%);
    border: 1.7px solid rgba(251,191,36,0.62);
  }}
  .rchip-open .rchip-k {{ font-size: 16.5px; font-weight: 800; color: #E2E8F0; }}
  .rchip-open .rchip-v {{ font-size: 21.5px; font-weight: 800; color: #FEF08A; }}
  .rchip-open .rchip-p {{ font-size: 16px; font-weight: 700; color: #E2E8F0; margin-top: 2px; }}

  .rchip-active {{
    background: linear-gradient(180deg, rgba(251,191,36,0.36) 0%, #1F2B46 100%);
    border: 2.2px solid #FBBF24; box-shadow: 0 0 22px rgba(251,191,36,0.44);
  }}
  .rchip-active .rchip-k {{ font-size: 16.5px; font-weight: 800; color: #FFFFFF; }}
  .rchip-active .rchip-v {{ font-size: 22.5px; font-weight: 800; color: #FFFBEB; }}
  .rchip-active .rchip-p {{ font-size: 16.5px; font-weight: 800; color: #FFFFFF; margin-top: 2px; }}

  /* Enlarged Brand Bar + Telegram Logo & Handle Right of BULL SCANNER + 4 Context Badges */
  .brand-bar {{
    height: 112px; background: linear-gradient(180deg, #1B2945 0%, #131D31 100%);
    border: 1.8px solid rgba(251,191,36,0.54); border-radius: 15px; padding: 0 12px;
    display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-shrink: 0;
  }}
  .brand-left {{ display: flex; align-items: center; gap: 12px; min-width: 0; }}
  .bull-logo {{ width: 82px; height: 82px; border-radius: 50%; object-fit: cover; flex-shrink: 0; filter: drop-shadow(0 0 16px rgba(251,191,36,0.54)); }}
  .brand-info {{ display: flex; flex-direction: column; justify-content: center; gap: 6px; }}
  .brand-title-row {{ display: flex; align-items: center; gap: 10px; flex-wrap: nowrap; }}
  .brand-name {{
    font-size: 28px; font-weight: 800; letter-spacing: -0.3px; white-space: nowrap;
    background: linear-gradient(180deg, #FEF08A 0%, #FBBF24 100%);
    -webkit-background-clip: text; -webkit-text-fill-color: transparent; line-height: 1.05;
  }}
  .tg-handle-pill {{
    display: inline-flex; align-items: center; gap: 7px; padding: 5px 11px 5px 7px; border-radius: 999px;
    background: rgba(42,171,238,0.18); border: 1.6px solid rgba(56,189,248,0.68);
    font-family: 'JetBrains Mono', monospace; font-size: 18.5px; font-weight: 800; color: #E0F2FE; white-space: nowrap;
  }}
  .tg-ico-sm {{ width: 22px; height: 22px; flex-shrink: 0; display: block; }}
  .brand-handle {{ font-family: 'JetBrains Mono', monospace; font-size: 19px; font-weight: 700; color: #E2E8F0; line-height: 1.05; }}

  .ctx-grid {{ display: grid; grid-template-columns: repeat(2, minmax(180px, auto)); gap: 7px 7px; flex-shrink: 0; }}
  .ctx-pill {{
    height: 41px; padding: 0 11px; border-radius: 10px; background: rgba(11,18,34,0.94);
    border: 1.6px solid rgba(148,163,184,0.42); display: inline-flex; align-items: center; gap: 6px;
    font-family: 'JetBrains Mono', monospace; font-size: 19px; font-weight: 800; white-space: nowrap;
  }}
  .ctx-dot {{ width: 9px; height: 9px; border-radius: 50%; flex-shrink: 0; background: #64748B; }}
  .ctx-k {{ color: #CBD5E1; }}
  .ctx-wait .ctx-v {{ color: #94A3B8; }}
  .ctx-pos {{ border-color: rgba(77,245,181,0.58); }} .ctx-pos .ctx-dot {{ background: #22E59B; }} .ctx-pos .ctx-v {{ color: #4DF5B5; }}
  .ctx-mid {{ border-color: rgba(251,191,36,0.58); }} .ctx-mid .ctx-dot {{ background: #FBBF24; }} .ctx-mid .ctx-v {{ color: #FDE047; }}
  .ctx-warn {{ border-color: rgba(255,133,144,0.60); }} .ctx-warn .ctx-dot {{ background: #FF5B69; }} .ctx-warn .ctx-v {{ color: #FF8590; }}

  /* Bold Mobile-First Subtitle Dock + Official Telegram CTA (Above 164px YouTube Safe Zone) */
  .sub-box {{
    min-height: 98px; display: flex; align-items: center; justify-content: center;
    background: rgba(8,14,26,0.96); border: 2px solid rgba(251,191,36,0.78); border-radius: 15px;
    padding: 12px 14px; text-align: center; font-size: 28.5px; font-weight: 800; line-height: 1.24; color: #FFFFFF;
    box-shadow: 0 10px 28px rgba(0,0,0,0.48); flex-shrink: 0;
  }}
  .cta-bar {{
    border-radius: 14px; padding: 13px 16px; display: flex; align-items: center; justify-content: center; gap: 11px;
    font-size: 25.5px; font-weight: 800;
    background: linear-gradient(180deg, #FEF08A 0%, #FBBF24 52%, #E5940A 100%);
    color: #070A10; box-shadow: 0 6px 26px rgba(251,191,36,0.48); flex-shrink: 0;
  }}
  .tg-ico-cta {{ width: 30px; height: 30px; flex-shrink: 0; display: block; }}
  .cta-pulse {{
    background: linear-gradient(180deg, #FFFBEB 0%, #FDE047 48%, #F59E0B 100%);
    box-shadow: 0 0 42px rgba(253,224,71,0.92), 0 0 0 3.5px rgba(254,249,195,0.92);
  }}
  .nfa-footer {{
    position: absolute; left: 16px; right: 16px; bottom: 24px;
    text-align: center; font-size: 16.5px; font-weight: 700; color: rgba(148,163,184,0.82);
    letter-spacing: 0.2px;
  }}
  .prog-track {{
    position: absolute; left: 16px; right: 16px; top: 7px; height: 4px; border-radius: 999px;
    background: rgba(148,163,184,0.22); overflow: hidden;
  }}
  .prog-fill {{
    height: 100%; width: 0%; border-radius: 999px;
    background: linear-gradient(90deg, #F59E0B, #FEF08A);
  }}
</style>
</head>
<body>
<div class="frame-shell">
<div class="frame-ring">
<div class="canvas">
  <div class="prog-track"><div class="prog-fill" id="prog-fill"></div></div>

  <div class="shorts-top">
    <div class="shorts-tag" id="shorts-tag">LIVE SCANNER REPLAY</div>
    <div class="top-right">
      <div class="tf-pills">
        <span class="tfp tfp-on" id="tfp-15m">15M</span>
        <span class="tfp" id="tfp-4h">4H</span>
        <span class="tfp" id="tfp-1d">1D</span>
      </div>
      <div class="clock-pill" id="clock-lbl">00:00 / 00:50</div>
    </div>
  </div>

  <div class="header">
    <div class="h-left">
      <div class="coin-icon-wrap">{html.escape(mono)}</div>
      <div>
        <div class="ticker-main">${html.escape(base)}</div>
        <div class="ticker-sub" id="ticker-sub">{html.escape(symbol)} · {html.escape(exchange)} {html.escape(market_type)} · 15M</div>
      </div>
    </div>
    <div class="status-pill" id="status-pill">SCANNING 15M</div>
  </div>

  <div class="chart-panel">
    <div class="chart-topbar">
      <div class="tb-left">
        <span class="tb-sym" id="tb-sym">{html.escape(symbol)} · 15M</span>
        <span class="tb-ohlc">
          <span>O:<b id="oh-o">-</b></span>
          <span>H:<b id="oh-h">-</b></span>
          <span>L:<b id="oh-l">-</b></span>
          <span>C:<b id="oh-c">-</b></span>
        </span>
        <span class="tb-ema"><i class="tb-ema9-dash"></i>9</span>
        <span class="tb-ema"><i class="tb-ema20-dash"></i>20</span>
      </div>
      <div class="tb-scan" id="tb-scan">LIVE FEED · UTC</div>
    </div>
    <div id="chart-stage">
      <div id="chart-el"></div>
      <div id="callout-layer"></div>
      <svg id="rocket-svg" viewBox="0 0 1000 860" preserveAspectRatio="none">
        <defs>
          <linearGradient id="v-shaft-grad" x1="0" y1="1" x2="0" y2="0">
            <stop offset="0%" stop-color="#B45309" stop-opacity="0.96"/>
            <stop offset="38%" stop-color="#F59E0B" stop-opacity="1"/>
            <stop offset="78%" stop-color="#FBBF24" stop-opacity="1"/>
            <stop offset="100%" stop-color="#FEF9C3" stop-opacity="1"/>
          </linearGradient>
          <linearGradient id="v-head-l" x1="0" y1="0" x2="1" y2="1">
            <stop offset="0%" stop-color="#FFFBEB"/>
            <stop offset="52%" stop-color="#FDE047"/>
            <stop offset="100%" stop-color="#D97706"/>
          </linearGradient>
          <linearGradient id="v-head-r" x1="1" y1="0" x2="0" y2="1">
            <stop offset="0%" stop-color="#FEF08A"/>
            <stop offset="52%" stop-color="#D97706"/>
            <stop offset="100%" stop-color="#78350F"/>
          </linearGradient>
          <linearGradient id="flame-outer-g" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stop-color="#FF6B00" stop-opacity="0.96"/>
            <stop offset="50%" stop-color="#FF3D00" stop-opacity="0.78"/>
            <stop offset="100%" stop-color="#DC2626" stop-opacity="0"/>
          </linearGradient>
          <linearGradient id="flame-mid-g" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stop-color="#FDE047" stop-opacity="1"/>
            <stop offset="55%" stop-color="#FB923C" stop-opacity="0.92"/>
            <stop offset="100%" stop-color="#EA580C" stop-opacity="0"/>
          </linearGradient>
          <linearGradient id="flame-core-g" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stop-color="#FFFFFF" stop-opacity="1"/>
            <stop offset="65%" stop-color="#FEF08A" stop-opacity="0.92"/>
            <stop offset="100%" stop-color="#FACC15" stop-opacity="0"/>
          </linearGradient>
          <filter id="gold-bloom" x="-80%" y="-20%" width="260%" height="140%">
            <feGaussianBlur stdDeviation="4.0" result="blur"/>
            <feMerge><feMergeNode in="blur"/><feMergeNode in="SourceGraphic"/></feMerge>
          </filter>
          <filter id="flame-bloom" x="-120%" y="-30%" width="340%" height="220%">
            <feGaussianBlur stdDeviation="3.6" result="fblur"/>
            <feMerge><feMergeNode in="fblur"/><feMergeNode in="SourceGraphic"/></feMerge>
          </filter>
        </defs>
        <g id="rocket-links"></g>
        <g id="rocket-grp" opacity="0">
          <g id="rocket-flame" opacity="0" filter="url(#flame-bloom)">
            <path id="flame-outer" fill="url(#flame-outer-g)"/>
            <path id="flame-mid" fill="url(#flame-mid-g)"/>
            <path id="flame-core" fill="url(#flame-core-g)"/>
            <g id="flame-sparks"></g>
          </g>
          <line id="v-shaft-aura" stroke="rgba(251,191,36,0.28)" stroke-width="17" stroke-linecap="round"/>
          <rect id="v-shaft-body" rx="4" fill="url(#v-shaft-grad)" stroke="#FEF08A" stroke-width="1.2" filter="url(#gold-bloom)"/>
          <rect id="v-shaft-core" rx="1.2" fill="rgba(255,251,235,0.88)"/>
          <path id="v-nozzle-wings" fill="#451A03" stroke="#FBBF24" stroke-width="1.4" stroke-linejoin="round"/>
          <path id="v-nozzle" fill="#78350F" stroke="#FEF08A" stroke-width="1.4" stroke-linejoin="round"/>
          <rect id="v-nozzle-glow" rx="1.2" fill="#FEF08A"/>
          <g id="v-milestones"></g>
          <ellipse id="v-tip-halo" fill="none" stroke="#FFFBEB" stroke-width="2.2" opacity="0"/>
          <polygon id="v-head-left" fill="url(#v-head-l)"/>
          <polygon id="v-head-right" fill="url(#v-head-r)"/>
          <polyline id="v-head-rim" fill="none" stroke="#FFFBEB" stroke-width="1.8" stroke-linejoin="round"/>
        </g>
      </svg>
      <div class="chart-status-pill" id="chart-status-pill"><span class="csp-dot"></span><span id="csp-txt">15M LIVE CANDLE SCAN</span></div>
      <div class="profile-toast" id="profile-toast">
        <div class="pt-chip"><b>SECTOR</b>{html.escape(sector)}</div>
        <div class="pt-chip"><b>MC</b>{html.escape(mc_str)}</div>
        <div class="pt-chip"><b>24H VOL</b>{html.escape(vol_str)}</div>
      </div>
    </div>
  </div>

  <div class="r-strip">{r_strip_html}</div>

  <div class="brand-bar">
    <div class="brand-left">
      <img src="{bull_uri}" class="bull-logo" alt="BULL" />
      <div class="brand-info">
        <div class="brand-title-row">
          <span class="brand-name">BULL SCANNER</span>
          <span class="tg-handle-pill">{tg_svg_brand}@bcs_scn_247</span>
        </div>
        <div class="brand-handle">@bcs_scn · OFFICIAL</div>
      </div>
    </div>
    <div class="ctx-grid">{ctx_html}</div>
  </div>

  <div class="sub-box" id="sub-box">{html.escape(cfg_js["defaultSub"])}</div>
  <div class="cta-bar" id="cta-bar">{tg_svg_cta}<span>Free Telegram @bcs_scn_247 · Tap Profile Bio Link</span></div>
  <div class="nfa-footer">Scanner data output simulation only · Not financial advice (NFA)</div>
</div>
</div>
</div>

<script>
const C = {cfg_json};
function fmtP(p) {{
  const v = Number(p);
  if (!isFinite(v)) return '-';
  return v >= 1000
    ? v.toLocaleString('en-US', {{ minimumFractionDigits: C.decimals, maximumFractionDigits: C.decimals }})
    : v.toFixed(C.decimals);
}}
function fmtClock(sec) {{
  const s = Math.max(0, Math.floor(sec));
  return String(Math.floor(s / 60)).padStart(2, '0') + ':' + String(s % 60).padStart(2, '0');
}}

const chartEl = document.getElementById('chart-el');
const layer = document.getElementById('callout-layer');
const rocketSvg = document.getElementById('rocket-svg');
const W = chartEl.clientWidth || 1004;
const H = chartEl.clientHeight || 860;
rocketSvg.setAttribute('viewBox', '0 0 ' + W + ' ' + H);

const minMove = Number((1 / Math.pow(10, C.decimals)).toFixed(C.decimals));
const pf = {{ type: 'custom', minMove: minMove, formatter: fmtP }};

const chart = LightweightCharts.createChart(chartEl, {{
  width: W, height: H,
  layout: {{ background: {{ color: '#131D31' }}, textColor: 'rgba(0,0,0,0)', fontFamily: "'JetBrains Mono', monospace", fontSize: 16, attributionLogo: false }},
  grid: {{ vertLines: {{ color: 'rgba(148,163,184,0.10)' }}, horzLines: {{ color: 'rgba(148,163,184,0.10)' }} }},
  rightPriceScale: {{ borderColor: 'rgba(148,163,184,0.26)', borderVisible: true, autoScale: true, entireTextOnly: true, ticksVisible: false, minimumWidth: 154, scaleMargins: {{ top: 0.095, bottom: 0.175 }} }},
  timeScale: {{ borderColor: 'rgba(148,163,184,0.26)', borderVisible: true, ticksVisible: false, timeVisible: true, secondsVisible: false, rightOffset: 1, barSpacing: 6.2, minBarSpacing: 2 }},
  crosshair: {{ mode: 0 }},
  localization: {{ locale: 'en-US', priceFormatter: fmtP }},
  handleScroll: false, handleScale: false,
}});

const boundS = chart.addLineSeries({{ color: 'rgba(0,0,0,0)', lineWidth: 1, priceLineVisible: false, lastValueVisible: false, priceFormat: pf }});
const vS = chart.addHistogramSeries({{ priceFormat: {{ type: 'volume' }}, priceScaleId: 'vol', lastValueVisible: false, priceLineVisible: false }});
chart.priceScale('vol').applyOptions({{ scaleMargins: {{ top: 0.86, bottom: 0.01 }}, borderVisible: false }});
const cS = chart.addCandlestickSeries({{
  upColor: '#22E59B', downColor: '#FF5B69', borderUpColor: '#5AF7BC', borderDownColor: '#FF8590',
  wickUpColor: '#5AF7BC', wickDownColor: '#FF8590', priceFormat: pf, lastValueVisible: false, priceLineVisible: false,
}});
const e20S = chart.addLineSeries({{ color: 'rgba(251,191,36,0.96)', lineWidth: 2.3, priceLineVisible: false, lastValueVisible: false, priceFormat: pf }});
const e9S = chart.addLineSeries({{ color: 'rgba(56,189,248,0.92)', lineWidth: 1.5, priceLineVisible: false, lastValueVisible: false, priceFormat: pf }});

let activeKey = '';
let F = C.frames['15m'];
let lastBarKey = '';
let lastBoundKey = '';
const priceLines = {{}};

function syncPriceLine(key, show, opts) {{
  if (show && !priceLines[key]) {{
    priceLines[key] = cS.createPriceLine(opts);
  }} else if (!show && priceLines[key]) {{
    cS.removePriceLine(priceLines[key]);
    delete priceLines[key];
  }}
}}

function clearAllPriceLines() {{
  Object.keys(priceLines).forEach(k => {{
    try {{ cS.removePriceLine(priceLines[k]); }} catch(e) {{}}
    delete priceLines[k];
  }});
}}

function switchTimeframeIfNeeded(targetKey) {{
  if (targetKey === activeKey) return false;
  activeKey = targetKey;
  F = C.frames[targetKey] || C.frames['15m'];
  clearAllPriceLines();
  lastBarKey = '';
  lastBoundKey = '';
  if (targetKey !== '15m') {{
    cS.setData(F.wsHead.concat(F.candles, F.wsTail));
    vS.setData(F.vol);
    e9S.setData(F.ema9);
    e20S.setData(F.ema20);
    lastBarKey = targetKey + '|' + F.candles.length;
  }}
  const tfLbl = F.tfLabel || '15M';
  document.getElementById('ticker-sub').textContent = C.symbol + ' · ' + C.exchange + ' ' + C.marketType + ' · ' + tfLbl;
  document.getElementById('tb-sym').textContent = C.symbol + ' · ' + tfLbl;
  document.getElementById('tfp-15m').className = 'tfp' + (targetKey === '15m' ? ' tfp-on' : '');
  document.getElementById('tfp-4h').className = 'tfp' + (targetKey === '4h' ? ' tfp-macro' : '');
  document.getElementById('tfp-1d').className = 'tfp' + (targetKey === '1d' ? ' tfp-macro' : '');
  return true;
}}

function targetYRange(isDetected, drawMax, t) {{
  let lo = F.candLow;
  let hi = F.candHigh;
  if (isDetected) lo = Math.min(lo, F.invBound);
  if (drawMax >= 1) {{
    const topTarget = F.levelPrices[drawMax - 1];
    const prevTop = (drawMax === 1) ? F.candHigh : Math.max(F.candHigh, F.levelPrices[drawMax - 2]);
    const tm = C.tpTimings[String(drawMax)];
    let frac = 1.0;
    if (tm && t < tm.arrivedAt) {{
      const raw = Math.max(0, Math.min(1, (t - tm.drawStart) / Math.max(0.25, tm.arrivedAt - tm.drawStart)));
      frac = 1 - Math.pow(1 - raw, 3);
    }}
    const curTop = prevTop + (topTarget - prevTop) * frac;
    const pad = Math.max(F.topPadBase, (curTop - lo) * 0.11);
    hi = Math.max(hi, curTop + pad);
  }}
  return [lo, hi];
}}

function updateRocketVisual(t, isDetected, drawMax, arrMax, railRight, plotRight, lastCandleX) {{
  const grp = document.getElementById('rocket-grp');
  const linksG = document.getElementById('rocket-links');
  const msG = document.getElementById('v-milestones');
  const flameG = document.getElementById('rocket-flame');
  const sparksG = document.getElementById('flame-sparks');
  const tm1 = C.tpTimings['1'];
  if (!isDetected || !tm1 || t < tm1.drawStart) {{
    grp.setAttribute('opacity', '0');
    flameG.setAttribute('opacity', '0');
    linksG.innerHTML = '';
    msG.innerHTML = '';
    return null;
  }}

  const volLineY = Math.round(H * 0.825);
  const y0Raw = cS.priceToCoordinate(C.entryPrice);
  const yBase = Math.max(120, Math.min(volLineY - 26, (y0Raw !== null && isFinite(y0Raw)) ? y0Raw : (H * 0.68)));
  // Slim metallic gold rocket sits snugly next to the last candle for maximum candle width
  const xAxis = Math.min(plotRight - 26, Math.max(lastCandleX + 34, plotRight - 54));

  const ytArr = [];
  for (let k = 1; k <= 5; k++) {{
    const yRaw = cS.priceToCoordinate(F.levelPrices[k - 1]);
    const prevLim = (k === 1) ? (yBase - 16) : (ytArr[k - 2] - 14);
    let yv = (yRaw !== null && isFinite(yRaw)) ? yRaw : (yBase - k * 90);
    yv = Math.max(54, Math.min(prevLim, yv));
    ytArr.push(yv);
  }}

  let yTip = yBase;
  let isExtending = false;
  let segProg = 0.0;
  let activeTier = arrMax;
  for (let k = 1; k <= 5; k++) {{
    const tm = C.tpTimings[String(k)];
    if (!tm) continue;
    const yStart = (k === 1) ? yBase : ytArr[k - 2];
    const yEnd = ytArr[k - 1];
    if (t >= tm.arrivedAt) {{
      yTip = yEnd;
      activeTier = k;
    }} else if (t >= tm.drawStart) {{
      const dur = Math.max(0.25, tm.arrivedAt - tm.drawStart);
      const raw = Math.max(0, Math.min(1, (t - tm.drawStart) / dur));
      const ease = raw < 0.5 ? 4 * raw * raw * raw : 1 - Math.pow(-2 * raw + 2, 3) / 2;
      yTip = yStart + (yEnd - yStart) * ease;
      isExtending = true;
      segProg = raw;
      activeTier = k;
      break;
    }} else {{
      break;
    }}
  }}

  grp.setAttribute('opacity', '1');
  const totalLen = Math.max(14, yBase - yTip);
  const headH = Math.min(27, Math.max(16, totalLen * 0.58));
  const headW = Math.min(14, Math.max(9, totalLen * 0.34));
  const notchY = yTip + headH * 0.72;
  const shaftTop = Math.min(yBase - 2, notchY + 2);
  const shaftBot = Math.max(shaftTop, yBase - 4);
  const shaftW = 8;

  const auraEl = document.getElementById('v-shaft-aura');
  auraEl.setAttribute('x1', xAxis.toFixed(1)); auraEl.setAttribute('x2', xAxis.toFixed(1));
  auraEl.setAttribute('y1', shaftBot.toFixed(1)); auraEl.setAttribute('y2', (yTip + 6).toFixed(1));

  const bodyEl = document.getElementById('v-shaft-body');
  bodyEl.setAttribute('x', (xAxis - shaftW * 0.5).toFixed(1));
  bodyEl.setAttribute('y', shaftTop.toFixed(1));
  bodyEl.setAttribute('width', shaftW.toFixed(1));
  bodyEl.setAttribute('height', Math.max(2, shaftBot - shaftTop).toFixed(1));

  const coreEl = document.getElementById('v-shaft-core');
  coreEl.setAttribute('x', (xAxis - 1.2).toFixed(1));
  coreEl.setAttribute('y', (shaftTop + 2).toFixed(1));
  coreEl.setAttribute('width', '2.4');
  coreEl.setAttribute('height', Math.max(1, shaftBot - shaftTop - 2).toFixed(1));

  const wingsD = 'M '+(xAxis-5.5)+' '+(yBase-10)+' L '+(xAxis-12.5)+' '+(yBase+2)+' L '+(xAxis-5.5)+' '+(yBase+2)+' Z '
               + 'M '+(xAxis+5.5)+' '+(yBase-10)+' L '+(xAxis+12.5)+' '+(yBase+2)+' L '+(xAxis+5.5)+' '+(yBase+2)+' Z';
  document.getElementById('v-nozzle-wings').setAttribute('d', wingsD);
  const nozD = 'M '+(xAxis-5.5)+' '+(yBase-8)+' L '+(xAxis+5.5)+' '+(yBase-8)+' L '+(xAxis+8.5)+' '+(yBase+3)+' L '+(xAxis-8.5)+' '+(yBase+3)+' Z';
  document.getElementById('v-nozzle').setAttribute('d', nozD);
  const nozGlow = document.getElementById('v-nozzle-glow');
  nozGlow.setAttribute('x', (xAxis - 6.5).toFixed(1));
  nozGlow.setAttribute('y', (yBase + 1).toFixed(1));
  nozGlow.setAttribute('width', '13');
  nozGlow.setAttribute('height', '2.6');
  nozGlow.setAttribute('fill', isExtending ? '#FFFBEB' : '#FBBF24');

  document.getElementById('v-head-left').setAttribute('points',
    xAxis.toFixed(1)+','+yTip.toFixed(1)+' '+(xAxis-headW).toFixed(1)+','+(yTip+headH).toFixed(1)+' '+xAxis.toFixed(1)+','+notchY.toFixed(1));
  document.getElementById('v-head-right').setAttribute('points',
    xAxis.toFixed(1)+','+yTip.toFixed(1)+' '+xAxis.toFixed(1)+','+notchY.toFixed(1)+' '+(xAxis+headW).toFixed(1)+','+(yTip+headH).toFixed(1));
  document.getElementById('v-head-rim').setAttribute('points',
    (xAxis-headW).toFixed(1)+','+(yTip+headH).toFixed(1)+' '+xAxis.toFixed(1)+','+yTip.toFixed(1)+' '+(xAxis+headW).toFixed(1)+','+(yTip+headH).toFixed(1));

  const haloEl = document.getElementById('v-tip-halo');
  if (isExtending) {{
    const pulse = 0.5 + 0.5 * Math.sin(t * 24.0);
    haloEl.setAttribute('cx', xAxis.toFixed(1));
    haloEl.setAttribute('cy', (yTip + 5).toFixed(1));
    haloEl.setAttribute('rx', (headW * (0.85 + 0.28 * pulse)).toFixed(1));
    haloEl.setAttribute('ry', (4.5 + 2.5 * pulse).toFixed(1));
    haloEl.setAttribute('opacity', (0.42 + 0.44 * pulse).toFixed(2));
  }} else {{
    haloEl.setAttribute('opacity', '0');
  }}

  if (isExtending) {{
    const throttle = (segProg < 0.14) ? (segProg / 0.14) : ((segProg > 0.86) ? Math.max(0.0, (1.0 - segProg) / 0.14) : 1.0);
    const ny = yBase + 3.0;
    const maxRoom = Math.max(22, (volLineY - 8) - ny);
    const fLen = Math.min(maxRoom, (38 + 14 * Math.sin(t * 29.0) + 7 * Math.cos(t * 47.0)) * (0.48 + 0.52 * throttle));
    const fW = (8.5 + 2.2 * Math.sin(t * 37.0)) * (0.68 + 0.32 * throttle);
    const sw = 2.8 * Math.sin(t * 23.0);
    document.getElementById('flame-outer').setAttribute('d',
      'M '+(xAxis-fW).toFixed(1)+' '+ny.toFixed(1)
      +' C '+(xAxis-fW*1.12).toFixed(1)+' '+(ny+fLen*0.34).toFixed(1)+', '+(xAxis-fW*0.38+sw).toFixed(1)+' '+(ny+fLen*0.76).toFixed(1)+', '+(xAxis+sw).toFixed(1)+' '+(ny+fLen).toFixed(1)
      +' C '+(xAxis+fW*0.38+sw).toFixed(1)+' '+(ny+fLen*0.76).toFixed(1)+', '+(xAxis+fW*1.12).toFixed(1)+' '+(ny+fLen*0.34).toFixed(1)+', '+(xAxis+fW).toFixed(1)+' '+ny.toFixed(1)+' Z');
    const mLen = fLen * 0.72, mW = fW * 0.66, swM = 2.0 * Math.cos(t * 34.0);
    document.getElementById('flame-mid').setAttribute('d',
      'M '+(xAxis-mW).toFixed(1)+' '+ny.toFixed(1)
      +' C '+(xAxis-mW*1.05).toFixed(1)+' '+(ny+mLen*0.35).toFixed(1)+', '+(xAxis-mW*0.34+swM).toFixed(1)+' '+(ny+mLen*0.78).toFixed(1)+', '+(xAxis+swM).toFixed(1)+' '+(ny+mLen).toFixed(1)
      +' C '+(xAxis+mW*0.34+swM).toFixed(1)+' '+(ny+mLen*0.78).toFixed(1)+', '+(xAxis+mW*1.05).toFixed(1)+' '+(ny+mLen*0.35).toFixed(1)+', '+(xAxis+mW).toFixed(1)+' '+ny.toFixed(1)+' Z');
    const cLen = fLen * 0.42, cW = fW * 0.36;
    document.getElementById('flame-core').setAttribute('d',
      'M '+(xAxis-cW).toFixed(1)+' '+ny.toFixed(1)
      +' Q '+(xAxis-cW*0.5).toFixed(1)+' '+(ny+cLen*0.65).toFixed(1)+' '+xAxis.toFixed(1)+' '+(ny+cLen).toFixed(1)
      +' Q '+(xAxis+cW*0.5).toFixed(1)+' '+(ny+cLen*0.65).toFixed(1)+' '+(xAxis+cW).toFixed(1)+' '+ny.toFixed(1)+' Z');
    let spHtml = '';
    for (let s = 0; s < 5; s++) {{
      const ph = ((t * 2.8 + s * 0.19) % 1.0);
      const sx = xAxis + Math.sin(s * 2.1 + t * 9.0) * (4 + ph * 8);
      const sy = ny + 7 + ph * (fLen + 12);
      const sr = Math.max(1.1, (1 - ph) * 2.5);
      spHtml += '<circle cx="'+sx.toFixed(1)+'" cy="'+sy.toFixed(1)+'" r="'+sr.toFixed(1)+'" fill="#FEF08A" opacity="'+(0.95*(1-ph)).toFixed(2)+'"/>';
    }}
    sparksG.innerHTML = spHtml;
    flameG.setAttribute('opacity', '1');
  }} else {{
    flameG.setAttribute('opacity', '0');
    sparksG.innerHTML = '';
  }}

  // Unified Metallic Gold milestone rings & bridge links to right axis pills
  let msHtml = '';
  let lkHtml = '';
  for (let k = 1; k <= arrMax; k++) {{
    const yk = ytArr[k - 1];
    const col = (k >= 4) ? '#FEF08A' : '#FBBF24';
    lkHtml += '<line x1="'+xAxis.toFixed(1)+'" y1="'+yk.toFixed(1)+'" x2="'+plotRight.toFixed(1)+'" y2="'+yk.toFixed(1)+'" stroke="'+col+'" stroke-width="2.0" stroke-dasharray="5,4" opacity="0.94"/>';
    msHtml += '<circle cx="'+xAxis.toFixed(1)+'" cy="'+yk.toFixed(1)+'" r="5.5" fill="#0E1526" stroke="'+col+'" stroke-width="2.5"/>';
    msHtml += '<circle cx="'+xAxis.toFixed(1)+'" cy="'+yk.toFixed(1)+'" r="2.2" fill="#FFFBEB"/>';
  }}
  linksG.innerHTML = lkHtml;
  msG.innerHTML = msHtml;

  return {{ xAxis: xAxis, yTip: yTip, activeTier: activeTier, arrMax: arrMax, ytArr: ytArr }};
}}

function renderOverlays(t, isDetected, drawMax, arrMax, showBars) {{
  layer.innerHTML = '';
  const ts = chart.timeScale();
  const firstX = ts.timeToCoordinate(F.candles[0].time) || 96;
  const railRight = Math.max(88, Math.min(104, firstX - 6));
  const psW = (chart.priceScale('right').width && chart.priceScale('right').width()) || 154;
  const plotRight = W - psW;
  const volLineY = Math.round(H * 0.825);

  const m1 = document.createElement('div');
  m1.className = 'left-rail-mask';
  m1.style.width = (railRight + 8) + 'px';
  layer.appendChild(m1);

  const vd = document.createElement('div');
  vd.className = 'vol-divider';
  vd.style.left = (railRight + 6) + 'px';
  vd.style.width = Math.max(80, plotRight - railRight - 8) + 'px';
  vd.style.top = volLineY + 'px';
  layer.appendChild(vd);

  const vt = document.createElement('div');
  vt.className = 'vol-tag';
  vt.textContent = 'VOL';
  vt.style.left = (railRight + 10) + 'px';
  vt.style.top = (volLineY + 5) + 'px';
  layer.appendChild(vt);

  const lastIdx = Math.max(0, Math.min(F.candles.length - 1, showBars - 1));
  const lastCandleX = ts.timeToCoordinate(F.candles[lastIdx].time) || (plotRight * 0.78);

  if (isDetected) {{
    // Compact golden SCAN REF box tightly anchored around detection price (never swallows R1/R2)
    const b1 = F.candles.length - 1;
    const b0 = Math.max(0, b1 - (activeKey === '15m' ? 7 : 4));
    let bx2 = Math.min(plotRight - 14, (ts.timeToCoordinate(F.candles[b1].time) || lastCandleX) + 10);
    let bx1 = (ts.timeToCoordinate(F.candles[b0].time) || (lastCandleX - 80)) - 8;
    const maxBoxW = activeKey === '15m' ? 136 : 112;
    if (bx2 - bx1 > maxBoxW) bx1 = bx2 - maxBoxW;
    if (bx2 - bx1 < 68) bx1 = bx2 - 68;
    bx1 = Math.max(railRight + 6, bx1);

    let cHi = -Infinity, cLo = Infinity;
    for (let j = b0; j <= b1; j++) {{
      if (F.candles[j].high > cHi) cHi = F.candles[j].high;
      if (F.candles[j].low < cLo) cLo = F.candles[j].low;
    }}
    const r1Ceil = F.levelPrices[0] > C.entryPrice
      ? (C.entryPrice + (F.levelPrices[0] - C.entryPrice) * 0.42)
      : (C.entryPrice * 1.03);
    const invFloor = C.invPrice < C.entryPrice
      ? (C.invPrice + (C.entryPrice - C.invPrice) * 0.25)
      : (C.entryPrice * 0.96);
    const topP = Math.min(Math.max(cHi, C.entryPrice), r1Ceil);
    const botP = Math.max(Math.min(cLo, C.entryPrice), invFloor);
    const yRefPx = cS.priceToCoordinate(C.entryPrice);
    let by1 = Math.max(54, (cS.priceToCoordinate(topP) || 500) - 8);
    let by2 = Math.min(volLineY - 12, (cS.priceToCoordinate(botP) || 560) + 8);
    if (by2 - by1 > 82) {{
      const ay = (yRefPx !== null && isFinite(yRefPx)) ? yRefPx : ((by1 + by2) / 2);
      by1 = Math.max(54, ay - 41);
      by2 = Math.min(volLineY - 12, by1 + 82);
    }} else if (by2 - by1 < 42) {{
      const mid = (by1 + by2) / 2;
      by1 = Math.max(54, mid - 21);
      by2 = Math.min(volLineY - 12, mid + 21);
    }}
    const sb = document.createElement('div');
    sb.className = 'scan-ref-box';
    sb.style.left = bx1.toFixed(1) + 'px';
    sb.style.width = Math.max(66, bx2 - bx1).toFixed(1) + 'px';
    sb.style.top = by1.toFixed(1) + 'px';
    sb.style.height = Math.max(42, by2 - by1).toFixed(1) + 'px';
    sb.innerHTML = '<div class="scan-ref-box-lbl">SCAN REF</div>';
    layer.appendChild(sb);

    // Golden minute-precision bottom scan pin
    const tickX = Math.max(railRight + 16, Math.min(plotRight - 16, lastCandleX));
    const pillX = Math.max(railRight + 128, Math.min(plotRight - 128, tickX));
    const tt = document.createElement('div');
    tt.className = 'scan-time-tick';
    tt.style.left = Math.round(tickX) + 'px';
    layer.appendChild(tt);
    const tp = document.createElement('div');
    tp.className = 'scan-time-pill';
    tp.style.left = Math.round(pillX) + 'px';
    tp.textContent = '▲ ' + C.scanUtc;
    layer.appendChild(tp);

    // Collect unlocked price levels (unified Gold R1-R5 ladder!)
    const items = [
      {{ p: C.entryPrice, title: 'REF', pct: '', lCls: 'll-white', rCls: 'rp-white' }},
      {{ p: C.invPrice, title: 'INV', pct: '-' + C.riskPct.toFixed(1) + '%', lCls: 'll-red', rCls: 'rp-red' }},
    ];
    for (let k = 1; k <= arrMax; k++) {{
      const lv = C.levels[k - 1];
      const isFocus = (k === arrMax);
      const isMacro = (k >= 4);
      items.push({{
        p: lv.price,
        title: lv.label,
        pct: '+' + lv.pct.toFixed(1) + '%',
        lCls: isMacro ? 'll-gold-bright' : 'll-gold',
        rCls: isFocus ? (isMacro ? 'rp-gold-bright' : 'rp-gold') : (isMacro ? 'rp-gold' : 'rp-gold-soft'),
      }});
    }}

    const placed = items.map(it => {{
      const ry = cS.priceToCoordinate(it.p);
      return {{ ...it, y: (ry === null || !isFinite(ry)) ? -999 : ry }};
    }}).filter(it => it.y > 46 && it.y < (volLineY - 4)).sort((a, b) => a.y - b.y);

    // Relax vertical overlap so XL pills & left rail labels stay 100% crisp
    for (let pass = 0; pass < 4; pass++) {{
      for (let i = 1; i < placed.length; i++) {{
        if (placed[i].y - placed[i - 1].y < 44) {{
          const mid = (placed[i].y + placed[i - 1].y) / 2;
          placed[i - 1].y = Math.max(52, mid - 22);
          placed[i].y = Math.min(volLineY - 12, mid + 22);
        }}
      }}
    }}

    const pillW = Math.max(134, psW - 12);
    const pillLeft = plotRight + 6;
    placed.forEach(it => {{
      const ll = document.createElement('div');
      ll.className = 'left-lvl ' + it.lCls;
      ll.style.width = (railRight - 6) + 'px';
      ll.style.top = it.y.toFixed(1) + 'px';
      ll.innerHTML = '<div class="left-lvl-title">' + it.title + '</div>' + (it.pct ? '<div class="left-lvl-pct">' + it.pct + '</div>' : '');
      layer.appendChild(ll);

      const rp = document.createElement('div');
      rp.className = 'rp-pill ' + it.rCls;
      rp.style.left = pillLeft + 'px';
      rp.style.width = pillW + 'px';
      rp.style.top = it.y.toFixed(1) + 'px';
      const txt = fmtP(it.p);
      rp.style.fontSize = txt.length >= 9 ? '18px' : '21.5px';
      rp.textContent = txt;
      layer.appendChild(rp);
    }});
  }}

  const rk = updateRocketVisual(t, isDetected, drawMax, arrMax, railRight, plotRight, lastCandleX);
  if (rk && rk.arrMax >= 1) {{
    const lv = C.levels[rk.arrMax - 1];
    const call = document.createElement('div');
    call.className = 'rocket-callout' + (rk.arrMax >= 4 ? ' rocket-callout-bright' : '');
    const cRight = Math.max(psW + 18, W - rk.xAxis + 22);
    const cTop = Math.max(66, Math.min(volLineY - 36, rk.ytArr[rk.arrMax - 1]));
    call.style.right = cRight.toFixed(1) + 'px';
    call.style.top = cTop.toFixed(1) + 'px';
    call.textContent = lv.label + ' +' + lv.pct.toFixed(1) + '% · ' + lv.rr.toFixed(1) + 'R';
    layer.appendChild(call);
  }}
}}

window.__renderFrame = function(fi) {{
  return new Promise(resolve => {{
    const t = fi / C.inFps;
    const pb = C.phaseBounds;
    const detectAt = pb.detectAt || 9.0;
    const summaryStart = pb.summaryStart || (C.totalSec - 10.0);
    const teaserStart = pb.teaserStart || (C.totalSec - 6.0);

    document.getElementById('clock-lbl').textContent = fmtClock(t) + ' / ' + fmtClock(C.totalSec);
    document.getElementById('prog-fill').style.width = Math.min(100, Math.max(0, (t / Math.max(1, C.totalSec)) * 100)).toFixed(2) + '%';

    let drawMax = 0, arrMax = 0;
    for (let k = 1; k <= 5; k++) {{
      const tm = C.tpTimings[String(k)];
      if (tm && t >= tm.drawStart) drawMax = k;
      if (tm && t >= tm.arrivedAt) arrMax = k;
    }}

    const targetKey = (drawMax >= 5) ? '1d' : (drawMax >= 4 ? '4h' : '15m');
    const switched = switchTimeframeIfNeeded(targetKey);
    const isDetected = (t >= detectAt);

    // Live 15m candle reveal leading smoothly into detectAt (zero spoilers)
    const nCand = F.candles.length;
    let showBars = nCand;
    if (activeKey === '15m') {{
      if (!isDetected) {{
        const u = Math.max(0, Math.min(1, t / Math.max(1.0, detectAt)));
        const startBars = Math.max(36, Math.floor(nCand * 0.54));
        showBars = Math.min(nCand - 1, Math.floor(startBars + (nCand - 1 - startBars) * u));
      }} else {{
        showBars = nCand;
      }}
      const bKey = '15m|' + showBars;
      if (switched || bKey !== lastBarKey) {{
        lastBarKey = bKey;
        const disp = F.wsHead.slice();
        for (let i = 0; i < showBars; i++) disp.push(F.candles[i]);
        for (let i = showBars; i < nCand; i++) disp.push({{ time: F.candles[i].time }});
        for (let i = 0; i < F.wsTail.length; i++) disp.push(F.wsTail[i]);
        cS.setData(disp);
        vS.setData(F.vol.slice(0, showBars));
        e9S.setData(F.ema9.slice(0, showBars));
        e20S.setData(F.ema20.slice(0, showBars));
      }}
    }}

    // Smooth Y-axis bounds (glides upward as rocket climbs through R1..R5)
    const [yLo, yHi] = targetYRange(isDetected, drawMax, t);
    const yKey = activeKey + '|' + yLo.toFixed(5) + '|' + yHi.toFixed(5);
    if (switched || yKey !== lastBoundKey) {{
      lastBoundKey = yKey;
      boundS.setData([
        {{ time: F.wsHead[0].time, value: yLo }},
        {{ time: F.wsTail[F.wsTail.length - 1].time, value: yHi }},
      ]);
      chart.timeScale().fitContent();
    }}

    // Live OHLC bar update
    const lastB = F.candles[Math.max(0, showBars - 1)];
    const cls = lastB.close >= lastB.open ? 'ohlc-up' : 'ohlc-dn';
    ['o', 'h', 'l', 'c'].forEach((k, idx) => {{
      const el = document.getElementById('oh-' + k);
      const val = [lastB.open, lastB.high, lastB.low, lastB.close][idx];
      el.textContent = fmtP(val);
      el.className = cls;
    }});

    // Price lines (strictly zero spoilers! Unified Gold resistance ladder)
    syncPriceLine('ref', isDetected, {{ price: C.entryPrice, color: 'rgba(226,232,240,0.84)', lineWidth: 2, lineStyle: 1, axisLabelVisible: false, title: '' }});
    syncPriceLine('inv', isDetected, {{ price: C.invPrice, color: 'rgba(239,68,68,0.90)', lineWidth: 2, lineStyle: 2, axisLabelVisible: false, title: '' }});
    for (let k = 1; k <= 5; k++) {{
      const col = (k >= 4) ? '#FEF08A' : (k <= 2 ? '#F5A623' : '#FBBF24');
      syncPriceLine('r' + k, k <= arrMax, {{ price: F.levelPrices[k - 1], color: col, lineWidth: (k <= 2 || k >= 4) ? 2 : 1.7, lineStyle: 2, axisLabelVisible: false, title: '' }});
    }}

    // Dynamic Header, Status Badges, Profile Toast & Context Badges
    const tbScan = document.getElementById('tb-scan');
    tbScan.textContent = isDetected ? ('SCAN: ' + C.scanUtc) : 'LIVE FEED · UTC';

    const ptEl = document.getElementById('profile-toast');
    const inProfile = (t >= (pb.profileStart || 3.5) && t <= (pb.profileEnd || 8.0));
    ptEl.style.opacity = inProfile ? '1' : '0';

    const stPill = document.getElementById('status-pill');
    const topTag = document.getElementById('shorts-tag');
    const cspEl = document.getElementById('chart-status-pill');
    const cspTxt = document.getElementById('csp-txt');

    if (!isDetected) {{
      stPill.className = 'status-pill';
      stPill.textContent = 'SCANNING 15M';
      topTag.className = 'shorts-tag';
      topTag.textContent = 'LIVE 15M CHART SCAN';
      cspEl.className = 'chart-status-pill';
      cspTxt.textContent = '15M LIVE CANDLE SCAN';
    }} else if (drawMax <= 3) {{
      stPill.className = 'status-pill';
      stPill.textContent = 'RESISTANCE MAP';
      topTag.className = 'shorts-tag';
      topTag.textContent = arrMax > 0 ? ('15M · R1–R' + arrMax + ' MAPPED') : 'SCAN LOCKED';
      cspEl.className = 'chart-status-pill';
      cspTxt.textContent = arrMax > 0 ? ('LIVE RESISTANCE LOG · R' + arrMax) : 'SCAN LOCKED · INVALIDATION SET';
    }} else if (drawMax === 4) {{
      stPill.className = 'status-pill status-pill-bright';
      stPill.textContent = '4H MACRO · R4';
      topTag.className = 'shorts-tag shorts-tag-macro';
      topTag.textContent = '4H MACRO TIMEFRAME SWITCH';
      cspEl.className = 'chart-status-pill csp-macro';
      cspTxt.textContent = '4H MACRO VIEW · R4 SUPPLY ZONE';
    }} else if (t < summaryStart) {{
      stPill.className = 'status-pill status-pill-bright';
      stPill.textContent = '1D MACRO · R5';
      topTag.className = 'shorts-tag shorts-tag-macro';
      topTag.textContent = '1D MACRO TIMEFRAME SWITCH';
      cspEl.className = 'chart-status-pill csp-macro';
      cspTxt.textContent = '1D MACRO VIEW · R5 FULL MAP';
    }} else {{
      stPill.className = 'status-pill';
      stPill.textContent = 'R1–R5 COMPLETE';
      topTag.className = 'shorts-tag';
      topTag.textContent = 'FULL RESISTANCE LADDER';
      cspEl.className = 'chart-status-pill';
      cspTxt.textContent = 'FULL R1–R5 RESISTANCE MAP';
    }}

    // Unlock 4 Context Badges at detectAt
    for (let i = 0; i < 4; i++) {{
      const box = document.getElementById('ctx-' + i);
      const valEl = document.getElementById('ctx-v-' + i);
      if (!box || !valEl) continue;
      if (isDetected) {{
        box.className = 'ctx-pill ' + box.dataset.cls;
        valEl.textContent = box.dataset.val;
      }} else {{
        box.className = 'ctx-pill ctx-wait';
        valEl.textContent = 'SCAN';
      }}
    }}

    // Unlock R1..R5 bottom chips sequentially on rocket arrival
    for (let k = 1; k <= 5; k++) {{
      const chip = document.getElementById('rchip-' + k);
      const vEl = document.getElementById('rchip-v-' + k);
      const pEl = document.getElementById('rchip-p-' + k);
      const lv = C.levels[k - 1];
      if (k <= arrMax) {{
        const isHighlight = (k === arrMax) || (t >= summaryStart);
        chip.className = 'rchip ' + (isHighlight ? 'rchip-active' : 'rchip-open');
        vEl.textContent = '+' + lv.pct.toFixed(1) + '%';
        pEl.textContent = fmtP(lv.price);
      }} else {{
        chip.className = 'rchip rchip-locked';
        vEl.textContent = '🔒';
        pEl.textContent = '•••';
      }}
    }}

    // Subtitle sync: hold most recent segment cleanly across brief 0.4s climb gaps (zero flicker!)
    let subTxt = C.defaultSub;
    for (const sg of C.segs) {{
      if (t >= sg.t0) {{
        subTxt = sg.sub;
      }}
    }}
    document.getElementById('sub-box').textContent = subTxt;

    // CTA spotlight pulse specifically during dedicated Telegram exit segment
    const exitStart = pb.exitStart || teaserStart;
    const ctaEl = document.getElementById('cta-bar');
    ctaEl.className = 'cta-bar' + (t >= exitStart ? ' cta-pulse' : '');

    // Wait 1 rAF so LightweightCharts commits exact priceScale/timeScale coordinates before drawing overlays
    requestAnimationFrame(() => {{
      renderOverlays(t, isDetected, drawMax, arrMax, showBars);
      resolve(true);
    }});
  }});
}};

window.addEventListener('load', () => {{
  requestAnimationFrame(() => requestAnimationFrame(() => {{
    window.__renderFrame(0).then(() => {{
      window.__SHORTS_READY = true;
    }});
  }}));
}});
</script>
</body>
</html>
"""


# =============================================================================
# 8. FFmpeg 9:16 Vertical MP4 Encoder + Full Render Orchestrator
# =============================================================================
def encode_vertical_shorts_mp4(
    img_pattern: str,
    out_mp4: str,
    total_sec: float,
    audio_path: Optional[str] = None,
    in_fps: int = SHORTS_IN_FPS,
    out_fps: int = SHORTS_OUT_FPS,
) -> Tuple[bool, str]:
    if not shutil.which("ffmpeg"):
        return False, "ffmpeg not installed"
    safe_sec = max(1.0, float(to_float(total_sec, 48.0)))
    os.makedirs(os.path.dirname(os.path.abspath(out_mp4)), exist_ok=True)
    gop = int(out_fps) * 2
    v_flags = [
        "-c:v", "libx264", "-profile:v", "high", "-level:v", "5.0",
        "-pix_fmt", "yuv420p", "-preset", "veryfast", "-tune", "animation",
        "-crf", "18", "-maxrate", "5200k", "-bufsize", "10400k",
        "-r", str(int(out_fps)), "-g", str(gop), "-bf", "2", "-sc_threshold", "0",
        "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
        "-movflags", "+faststart",
    ]
    if audio_path and os.path.exists(audio_path):
        cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            "-framerate", str(int(in_fps)), "-i", img_pattern,
            "-i", audio_path,
            *v_flags,
            "-map", "0:v:0", "-map", "1:a:0",
            "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2",
            "-t", f"{safe_sec:.6f}",
            out_mp4,
        ]
    else:
        cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            "-f", "lavfi", "-i", f"aevalsrc=0:s=48000:c=stereo:d={safe_sec:.6f}",
            "-framerate", str(int(in_fps)), "-i", img_pattern,
            *v_flags,
            "-map", "1:v:0", "-map", "0:a:0",
            "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2",
            "-t", f"{safe_sec:.6f}",
            out_mp4,
        ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=360)
    if res.returncode != 0 or not os.path.exists(out_mp4) or os.path.getsize(out_mp4) < 10_000:
        return False, (res.stderr or "ffmpeg encode failed")[:260]
    return True, ""


def render_stage1_capture_shorts(
    payload: Dict[str, Any],
    out_dir: str,
    save_keyframes: bool = True,
) -> Dict[str, Any]:
    """
    End-to-end Stage 1 9:16 Capture Shorts renderer (1 coin -> playable MP4 + optional 6 keyframes).
    ZERO YouTube API calls, ZERO Telegram sends, ZERO exchange API calls.
    """
    os.makedirs(out_dir, exist_ok=True)
    symbol, base = _normalize_symbol_parts(payload.get("symbol") or payload.get("ticker") or "SOLUSDT")
    segments, levels = build_stage1_copy_segments(payload)

    with tempfile.TemporaryDirectory(prefix="bcs_shorts_s1_") as tmpdir:
        # 1. Synthesize all 11 English TTS clips at native 1.2x (+20%) & measure exact durations
        seg_mp3s: Dict[str, str] = {}
        measured_durs: Dict[str, float] = {}
        tts_errors: List[str] = []
        for sg in segments:
            mp3_p = os.path.join(tmpdir, f"tts_{sg['key']}.mp3")
            ok_t, dur_t, err_t = synth_shorts_en_segment(sg["tts_en"], mp3_p, rate=SHORTS_VOICE_RATE)
            measured_durs[sg["key"]] = dur_t
            if ok_t and os.path.exists(mp3_p):
                seg_mp3s[sg["key"]] = mp3_p
            elif err_t:
                tts_errors.append(f"{sg['key']}:{err_t}")

        # 2. Plan exact tight timeline from measured TTS durations
        timeline = plan_stage1_timeline(segments, measured_durs=measured_durs)
        total_sec = float(timeline["total_sec"])

        # 3. Mix gentle BGM (0.09) + SFX bed + 1.2x voice track
        sfx = generate_sfx_pack_v2(tmpdir, total_sec=total_sec)
        sfx_tracks = [
            (sfx[item["key"]], to_float(item["at"], 0.0), to_float(item.get("vol"), 0.4))
            for item in timeline["sfx_schedule"]
            if item.get("key") in sfx
        ]
        tts_tracks = [
            (seg_mp3s[sg["key"]], sg["t0"], 1.0)
            for sg in timeline["segments"]
            if sg["key"] in seg_mp3s
        ]
        bed_wav = os.path.join(tmpdir, "bed.wav")
        render_bgm_sfx_bed(bed_wav, total_sec, sfx_tracks, bgm_wav=sfx.get("bgm"), bgm_vol=SHORTS_BGM_VOL)
        master_audio = os.path.join(tmpdir, "master_en.mp3")
        mix_bed_with_tts_track(bed_wav, tts_tracks, total_sec, master_audio, codec="mp3", bitrate="160k")

        # 4. Write HTML & capture deterministic frames at 10fps via Playwright Chromium
        html_doc = build_stage1_shorts_html(payload, levels, timeline)
        html_path = os.path.join(tmpdir, "shorts_stage1.html")
        with open(html_path, "w", encoding="utf-8") as hf:
            hf.write(html_doc)

        total_frames = max(10, int(round(total_sec * SHORTS_IN_FPS)))
        pb = timeline["phase_bounds"]
        tp_t = timeline["tp_timings"]

        keyframe_targets: Dict[int, str] = {}
        if save_keyframes:
            kf_specs = [
                ("kf_01_live_scan.png", max(0.5, float(pb.get("profileStart", 4.0)) + 0.8)),
                ("kf_02_lock_on.png", float(pb.get("detectAt", 9.0)) + 0.6),
                ("kf_03_r3_arrow_15m.png", float(tp_t[3]["drawStart"]) + SHORTS_ARROW_DRAW_SEC * 0.65),
                ("kf_04_4h_macro_r4.png", float(tp_t[4]["arrivedAt"]) + 0.45),
                ("kf_05_1d_macro_r5.png", float(tp_t[5]["arrivedAt"]) + 0.45),
                ("kf_06_outro_cta.png", float(pb.get("exitStart", total_sec - 4.0)) + 0.8),
            ]
            for fname, t_sec in kf_specs:
                fi_k = max(0, min(total_frames - 1, int(round(t_sec * SHORTS_IN_FPS))))
                keyframe_targets[fi_k] = os.path.join(out_dir, fname)

        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(
                headless=True,
                args=["--no-sandbox", "--disable-setuid-sandbox", "--disable-dev-shm-usage", "--force-color-profile=srgb"],
            )
            try:
                page = browser.new_page(
                    viewport={"width": SHORTS_W, "height": SHORTS_H},
                    device_scale_factor=SHORTS_SCALE_FACTOR,
                )
                page.goto(Path(html_path).resolve().as_uri(), wait_until="load", timeout=30000)
                page.wait_for_function("window.__SHORTS_READY === true", timeout=15000)
                page.wait_for_timeout(120)
                for fi in range(total_frames):
                    page.evaluate(f"window.__renderFrame({fi})")
                    frame_p = os.path.join(tmpdir, f"f_{fi:04d}.jpg")
                    page.screenshot(path=frame_p, type="jpeg", quality=91)
                    if fi in keyframe_targets:
                        page.screenshot(path=keyframe_targets[fi], type="png")
            finally:
                browser.close()

        # 5. Encode final 1080x1920 30fps H.264/AAC MP4
        out_mp4 = os.path.join(out_dir, f"shorts_stage1_{symbol.lower()}_preview.mp4")
        ok_enc, enc_err = encode_vertical_shorts_mp4(
            os.path.join(tmpdir, "f_%04d.jpg"),
            out_mp4,
            total_sec=total_sec,
            audio_path=master_audio if os.path.exists(master_audio) else None,
            in_fps=SHORTS_IN_FPS,
            out_fps=SHORTS_OUT_FPS,
        )
        if not ok_enc:
            raise RuntimeError(f"Stage 1 Shorts MP4 encode failed: {enc_err}")

        actual_dur = probe_audio_duration_sec(out_mp4, default_sec=total_sec)
        meta_out = {
            "stage": 1,
            "symbol": symbol,
            "base": base,
            "width": SHORTS_OUT_W,
            "height": SHORTS_OUT_H,
            "scale_factor": round(SHORTS_SCALE_FACTOR, 4),
            "in_fps": SHORTS_IN_FPS,
            "out_fps": SHORTS_OUT_FPS,
            "voice_rate": SHORTS_VOICE_RATE,
            "planned_sec": total_sec,
            "actual_mp4_sec": round(float(actual_dur), 2),
            "mp4_bytes": os.path.getsize(out_mp4),
            "mp4_path": out_mp4,
            "keyframes": sorted(os.path.basename(v) for v in keyframe_targets.values() if os.path.exists(v)),
            "min_upload_interval_sec": MIN_SHORTS_UPLOAD_INTERVAL_SEC,
            "capture_delay_sec": SHORTS_CAPTURE_DELAY_SEC,
            "measured_durs": measured_durs,
            "phase_bounds": pb,
            "tp_timings": tp_t,
            "tts_errors": tts_errors,
        }
        meta_path = os.path.join(out_dir, "preview_meta.json")
        with open(meta_path, "w", encoding="utf-8") as mf:
            json.dump(meta_out, mf, ensure_ascii=False, indent=2)
        return meta_out


def main() -> int:
    parser = argparse.ArgumentParser(description="Stage 1 Standalone 9:16 Capture Shorts Renderer")
    parser.add_argument("--sample", action="store_true", help="Render built-in SOLUSDT Binance Perp preview MP4")
    parser.add_argument("--payload", default="", help="Optional JSON payload file path")
    parser.add_argument("--out-dir", default="tmp_shorts_stage1", help="Output directory for MP4 + keyframes")
    args = parser.parse_args()

    if args.payload and os.path.exists(args.payload):
        with open(args.payload, "r", encoding="utf-8") as pf:
            payload = json.load(pf)
    else:
        payload = build_sample_sol_payload()

    res = render_stage1_capture_shorts(payload, out_dir=args.out_dir, save_keyframes=True)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
