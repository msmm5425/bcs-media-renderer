#!/usr/bin/env python3
"""
4:5 (1200x1500 PNG) English Premium X Capture Card Renderer & Operator (@an_roro_bot) Dispatcher.

Renders 3 card variants strictly from Lightsail-bundled OHLCV payloads (ZERO exchange API calls):
  - RESISTANCE_MAP : Normal T0+12h capture (15m candles up to T0, SCAN REF, INVALIDATION, R1, R2 only)
  - EARLY_R2       : Already reached R2+ before T0+12h (SCAN REF -> R1 check -> R2 HIT callout)
  - EARLY_PEAK     : Already profit-closed before T0+12h (SCAN REF -> R1/R2 -> PEAK callout; 1H auto-switch)

Hard Compliance Guarantees:
  - Exact 1200x1500 px dark-terminal PNG (#06080D / #0B0F17 / #111622 / #1E2636 / #F5A623 / #10B981 / #EF4444)
  - ZERO "12H DELAYED" or delay wording inside the PNG image (delay disclosure lives in X text only)
  - ZERO "SL" / "TP" / "TP1-TP5" / "Take Profit" / "Win Rate" / "Track" anywhere inside image or X copy
  - Dynamic BINANCE / BYBIT exchange binding (never hardcoded BYBIT)
  - Automatic Black+Gold circular monogram badge fallback when coin icon is unavailable (memecoins / numeric tickers)
  - Telegram sendPhoto 1,000-char safety split guard + x.com/intent/tweet 1,500-byte length guard
"""

from __future__ import annotations

import argparse
import base64
import html
import json
import math
import os
import re
import shutil
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

import coin_meta_fetcher as cmf
from config import to_float
from post_templates import fmt_price

CARD_WIDTH = 1200
CARD_HEIGHT = 1500
CARD_OUTPUT_WIDTH = 3200   # True 4K 4:5 output (<= X Premium 4096px lossless limit -> zero server downscale!)
CARD_OUTPUT_HEIGHT = 4000
CARD_SCALE_FACTOR = CARD_OUTPUT_WIDTH / CARD_WIDTH  # Exact 8/3 (~2.6667x native HiDPI)
TMP_X_CARDS_DIR = "tmp_x_cards"
TELEGRAM_PHOTO_CAPTION_SAFE_MAX = 1000
X_INTENT_URL_MAX_BYTES = 1500

FORBIDDEN_IMAGE_PATTERNS = (
    r"\b12\s*h\s*delayed\b",
    r"\bdelayed\s*release\b",
    r"\bSL\b",
    r"\bTP\d?\b",
    r"\btake\s*profit\b",
    r"\bwin[\s-]*rate\b",
    r"\btrack\s+[a-h]\b",
    r"\bguaranteed\b",
)

FORBIDDEN_POST_PATTERNS = (
    r"\bSL\b",
    r"\bTP\d?\b",
    r"\btake\s*profit\b",
    r"\bwin[\s-]*rate\b",
    r"\btrack\s+[a-h]\b",
    r"\bguaranteed\b",
)

CONTEXT_BADGE_ORDER = ("FLOW", "CROWD", "RS", "TAKER")
ALLOWED_CONTEXT_BADGE_VALUES = {
    "FLOW": ("ALIGN", "MIX", "DIV"),
    "CROWD": ("BAL", "TILT", "HOT"),
    "RS": ("LEAD", "FLAT", "LAG"),
    "TAKER": ("BID", "MIX", "ASK"),
}


def _sanitize_context_badges(raw_badges: Any) -> List[Tuple[str, str]]:
    """Strict display-only allowlist filter: omits None/unknown/raw decimals."""
    if not isinstance(raw_badges, dict):
        return []
    out: List[Tuple[str, str]] = []
    for k in CONTEXT_BADGE_ORDER:
        v = raw_badges.get(k)
        if not isinstance(v, str):
            continue
        vu = v.upper().strip()
        if vu in ALLOWED_CONTEXT_BADGE_VALUES[k]:
            out.append((k, vu))
    return out


def assert_x_card_image_compliant(visible_text: str) -> str:
    txt = str(visible_text or "")
    for pat in FORBIDDEN_IMAGE_PATTERNS:
        if re.search(pat, txt, flags=re.IGNORECASE):
            raise ValueError(f"Forbidden wording detected inside 4:5 card image: {pat}")
    return txt


def assert_x_post_compliant(post_text: str, *, safe_tokens: Optional[Tuple[str, ...]] = None) -> str:
    txt = str(post_text or "")
    scan_txt = txt
    for tok in (safe_tokens or ()):
        t_clean = str(tok or "").strip()
        if t_clean:
            scan_txt = re.sub(rf"\$?{re.escape(t_clean)}\b", "ASSET", scan_txt, flags=re.IGNORECASE)
    for pat in FORBIDDEN_POST_PATTERNS:
        if re.search(pat, scan_txt, flags=re.IGNORECASE):
            raise ValueError(f"Forbidden wording detected inside X post copy: {pat}")
    return txt


def _load_local_asset_text(rel_path: str) -> str:
    root = Path(__file__).resolve().parent
    p = root / rel_path
    if p.exists():
        return p.read_text(encoding="utf-8")
    return ""


def _load_bull_logo_data_uri() -> str:
    root = Path(__file__).resolve().parent
    png_p = root / "assets" / "bull_logo.png"
    if png_p.exists():
        b64 = base64.b64encode(png_p.read_bytes()).decode("ascii")
        return f"data:image/png;base64,{b64}"
    svg_txt = _load_local_asset_text(os.path.join("assets", "bull_logo.svg"))
    if not svg_txt:
        return ""
    b64 = base64.b64encode(svg_txt.encode("utf-8")).decode("ascii")
    return f"data:image/svg+xml;base64,{b64}"


def _get_local_fonts_css() -> str:
    """Emit local @font-face declarations for bundled Plus Jakarta Sans & JetBrains Mono WOFF2."""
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


def _get_lw_charts_inline_tag() -> str:
    js_path = Path(__file__).resolve().parent / "assets" / "lightweight-charts.standalone.production.js"
    if js_path.exists():
        return f'<script src="{js_path.resolve().as_uri()}"></script>'
    return '<script src="https://unpkg.com/lightweight-charts@4.2.0/dist/lightweight-charts.standalone.production.js"></script>'


def _normalize_symbol_parts(symbol: str) -> Tuple[str, str]:
    sym = str(symbol or "ASSETUSDT").upper().strip()
    base = sym[:-4] if (sym.endswith("USDT") and len(sym) > 4) else sym
    return sym, base or sym


def _normalize_exchange_display(exchange_raw: str) -> str:
    ex = str(exchange_raw or "BINANCE").upper().strip()
    if "BYBIT" in ex:
        return "BYBIT"
    return "BINANCE"


def _fmt_scan_utc(ts_sec: int) -> str:
    dt = datetime.fromtimestamp(max(0, int(ts_sec or 0)), tz=timezone.utc)
    return dt.strftime("%b %d %H:%M").upper() + " UTC"


def _fmt_price_adaptive(px: float) -> str:
    v = to_float(px, 0.0)
    if v <= 0:
        return "0.0000"
    return fmt_price(v)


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
            code_tr = trimmed[:2]
            if code_tr in ("SL", "TP") and len(trimmed) >= 3:
                return trimmed[:3]
            return code_tr
    code = clean[:2]
    # 2-2: Avoid 2-letter monogram colliding with forbidden compliance words (SL / TP) on e.g. SLERF/SLOTH/TPRO
    if code in ("SL", "TP") and len(clean) >= 3:
        return clean[:3]
    return code


def _normalize_candles(raw_rows: Any) -> List[Dict[str, float]]:
    out: List[Dict[str, float]] = []
    if not isinstance(raw_rows, list):
        return out
    seen_t = set()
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
            if t_sec <= 0 or min(o, h, lo, c) <= 0:
                continue
            if t_sec in seen_t:
                continue
            seen_t.add(t_sec)
            hi = max(h, o, c)
            low = min(lo, o, c)
            out.append({"time": t_sec, "open": o, "high": hi, "low": low, "close": c, "volume": v})
        except Exception:
            continue
    out.sort(key=lambda x: x["time"])
    return out


def _compute_ema(values: List[float], period: int = 20) -> List[float]:
    if not values:
        return []
    k = 2.0 / (period + 1.0)
    ema = [values[0]]
    for v in values[1:]:
        ema.append(v * k + ema[-1] * (1.0 - k))
    return ema


def _resolve_levels(item: Dict[str, Any]) -> Dict[str, Any]:
    ref_p = max(to_float(item.get("ref_price"), 0.0), 1e-12)
    direction = str(item.get("direction") or "LONG").upper().strip()
    is_short = direction == "SHORT"
    sl_p = to_float(item.get("sl_price"), ref_p * (1.06 if is_short else 0.94))
    sl_pct_signed = round(((sl_p - ref_p) / ref_p) * 100.0, 1)
    risk_pct = max(0.5, abs(sl_pct_signed))

    raw_levels = list(item.get("levels") or [])
    lv_list: List[Dict[str, Any]] = []
    defaults_pct = (8.0, 15.0, 22.0, 30.0, 40.0)
    for idx in range(5):
        if idx < len(raw_levels) and isinstance(raw_levels[idx], dict):
            lv = raw_levels[idx]
            px = to_float(lv.get("price"), 0.0)
            if px <= 0:
                px = ref_p * (1.0 - defaults_pct[idx] / 100.0 if is_short else 1.0 + defaults_pct[idx] / 100.0)
            pct = abs(to_float(lv.get("pct"), ((ref_p - px) / ref_p * 100.0) if is_short else ((px - ref_p) / ref_p * 100.0)))
            lbl = str(lv.get("label") or f"{'S' if is_short else 'R'}{idx + 1}")
        else:
            pct = defaults_pct[idx]
            px = ref_p * (1.0 - pct / 100.0 if is_short else 1.0 + pct / 100.0)
            lbl = f"{'S' if is_short else 'R'}{idx + 1}"
        rr = round(pct / risk_pct, 1)
        lv_list.append({"label": lbl, "price": px, "pct": round(pct, 1), "r_mult": rr})

    return {
        "ref_price": ref_p,
        "sl_price": sl_p,
        "sl_pct_signed": sl_pct_signed,
        "risk_pct": round(risk_pct, 1),
        "levels": lv_list,
        "is_short": is_short,
    }


def normalize_x_card_item(
    raw_item: Dict[str, Any],
    *,
    fetch_icon: bool = True,
    allow_synthetic: Optional[bool] = None,
) -> Dict[str, Any]:
    sym, ticker = _normalize_symbol_parts(str(raw_item.get("symbol") or "BTCUSDT"))
    exch = _normalize_exchange_display(str(raw_item.get("exchange") or "BINANCE"))
    market_type = str(raw_item.get("market_type") or "PERP").upper().strip() or "PERP"
    variant = str(raw_item.get("card_type") or raw_item.get("variant") or "RESISTANCE_MAP").upper().strip()
    if variant not in ("RESISTANCE_MAP", "EARLY_R2", "EARLY_PEAK", "MILESTONE_R2", "MILESTONE_PEAK"):
        variant = "RESISTANCE_MAP"
    visual_variant = (
        "EARLY_R2"
        if variant == "MILESTONE_R2"
        else ("EARLY_PEAK" if variant == "MILESTONE_PEAK" else variant)
    )
    early_trigger = bool(raw_item.get("early_trigger", False))

    det_ts = int(to_float(raw_item.get("detected_at"), int(time.time())))
    closed_ts = int(to_float(raw_item.get("closed_at") or raw_item.get("updated_at"), det_ts + 12 * 3600))
    lv_info = _resolve_levels(raw_item)
    ref_p = lv_info["ref_price"]
    sl_p = lv_info["sl_price"]
    levels = lv_info["levels"]
    r1, r2, r5 = levels[0], levels[1], levels[4]

    candles_15m = _normalize_candles(raw_item.get("candles_15m"))
    candles_1h = _normalize_candles(raw_item.get("candles_1h"))
    candles_4h = _normalize_candles(raw_item.get("candles_4h"))

    # Select timeframe:
    # - RESISTANCE_MAP: strictly <= det_ts + 900 on 15M (2-8: NEVER fall back to post-T0 candles!)
    # - EARLY/MILESTONE (>85h hold span): auto-switch to 4H (100 bars = 16.6d) so T0 & PEAK stay inside chart (2-5)
    # - EARLY_PEAK: 1H when span >= 10h; EARLY_R2: 1H when span >= 18h
    tf_label = "15M"
    chosen = candles_15m
    span_sec = max(0, (closed_ts if visual_variant == "EARLY_PEAK" else int(to_float(raw_item.get("updated_at"), closed_ts))) - det_ts)
    if visual_variant == "RESISTANCE_MAP":
        pre = [c for c in candles_15m if c["time"] <= det_ts + 900]
        chosen = pre[-120:]
    elif visual_variant == "EARLY_PEAK":
        if span_sec > 85 * 3600 and len(candles_4h) >= 12:
            chosen = candles_4h[-100:]
            tf_label = "4H"
        elif len(candles_1h) >= 20 and (span_sec >= 10 * 3600 or len(candles_15m) > 120):
            chosen = candles_1h[-100:]
            tf_label = "1H"
        else:
            chosen = candles_15m[-120:]
            tf_label = "15M"
    else:  # EARLY_R2 / MILESTONE_R2
        if span_sec > 85 * 3600 and len(candles_4h) >= 12:
            chosen = candles_4h[-100:]
            tf_label = "4H"
        elif len(candles_1h) >= 20 and span_sec >= 18 * 3600:
            chosen = candles_1h[-100:]
            tf_label = "1H"
        elif len(candles_15m) >= 20:
            chosen = candles_15m[-120:]
            tf_label = "15M"
        elif candles_1h:
            chosen = candles_1h[-100:]
            tf_label = "1H"
        elif candles_4h:
            chosen = candles_4h[-100:]
            tf_label = "4H"

    # 2-1: Synthetic safety fallback ONLY for offline tests / dry-run; NEVER emit fake candles in live production!
    synth_ok = (
        bool(allow_synthetic)
        if allow_synthetic is not None
        else (str(os.getenv("BCS_OFFLINE_TEST") or "").strip() == "1")
    )
    if len(chosen) < 6:
        if not synth_ok:
            raise ValueError(f"Insufficient real candles ({len(chosen)} < 6) for {sym} ({variant})")
        step = 14400 if tf_label == "4H" else (3600 if tf_label == "1H" else 900)
        start_t = det_ts - 40 * step
        chosen = []
        px = ref_p * 0.96
        for i in range(44):
            t_i = start_t + i * step
            drift = (ref_p - px) * 0.08 if i < 40 else (r2["price"] - px) * 0.25 if visual_variant != "RESISTANCE_MAP" else 0.0
            o_i = px
            c_i = max(ref_p * 0.5, px + drift)
            h_i = max(o_i, c_i) * 1.006
            l_i = min(o_i, c_i) * 0.994
            chosen.append({"time": t_i, "open": o_i, "high": h_i, "low": l_i, "close": c_i, "volume": 1000.0 + i * 35.0})
            px = c_i

    # 2-3 / 2-4: Preserve true observed peak_price_7d & peak_pct_7d (NEVER inflate peak up to R1!)
    peak_px = to_float(raw_item.get("peak_price_7d"), max((c["high"] for c in chosen), default=ref_p))
    if peak_px <= 0:
        peak_px = ref_p
    peak_pct = max(0.0, to_float(raw_item.get("peak_pct_7d"), ((peak_px - ref_p) / ref_p) * 100.0))

    highest_lv = int(max(0, to_float(raw_item.get("highest_level_crossed") or raw_item.get("highest_level_reached"), 0)))
    if highest_lv == 0:
        for i_lv, lv in enumerate(levels, start=1):
            if peak_px >= lv["price"]:
                highest_lv = i_lv
    if visual_variant == "EARLY_R2" and highest_lv < 2:
        highest_lv = 2
    max_r_cleared = f"R{highest_lv} Cleared" if highest_lv > 0 else "Peak Logged"

    range_ratio = round(peak_pct / max(lv_info["risk_pct"], 0.5), 1)
    hold_time = str(raw_item.get("hold_time") or "").strip()
    if not hold_time:
        hold_m = max(1, (closed_ts - det_ts) // 60)
        h_part, m_part = divmod(hold_m, 60)
        hold_time = f"{h_part}h {m_part}m" if h_part > 0 else f"{m_part}m"

    icon_b64 = str(raw_item.get("icon_b64") or "").strip()
    if not icon_b64 and fetch_icon and str(os.getenv("BCS_OFFLINE_TEST") or "").strip() != "1":
        try:
            icon_b64 = cmf.download_coin_icon_b64(str(raw_item.get("icon_url") or ""), base_coin=ticker, timeout_sec=3.0) or ""
        except Exception:
            icon_b64 = ""

    live_px = to_float(raw_item.get("live_price"), 0.0)
    live_pct: Optional[float] = None
    if live_px > 0 and ref_p > 0:
        raw_live_pct = ((ref_p - live_px) / ref_p * 100.0) if lv_info["is_short"] else ((live_px - ref_p) / ref_p * 100.0)
        live_pct = round(raw_live_pct, 1)

    return {
        "signal_id": str(raw_item.get("signal_id") or f"{sym}_{det_ts}"),
        "symbol": sym,
        "ticker": ticker,
        "monogram": _monogram_label(ticker),
        "exchange": exch,
        "market_type": market_type,
        "tf_label": tf_label,
        "variant": variant,
        "visual_variant": visual_variant,
        "early_trigger": early_trigger,
        "detected_at": det_ts,
        "scan_utc": _fmt_scan_utc(det_ts),
        "ref_price": ref_p,
        "sl_price": sl_p,
        "live_price": live_px if live_px > 0 else None,
        "live_pct": live_pct,
        "sl_pct_signed": lv_info["sl_pct_signed"],
        "risk_pct": lv_info["risk_pct"],
        "r1": r1,
        "r2": r2,
        "r5": r5,
        "levels": levels,
        "peak_price": peak_px,
        "peak_pct": round(peak_pct, 1),
        "highest_lv": highest_lv,
        "max_r_cleared": max_r_cleared,
        "range_ratio": range_ratio,
        "hold_time": hold_time,
        "decimals": _price_decimals(ref_p),
        "icon_b64": icon_b64,
        "candles": chosen,
        "r1_already_touched": bool(highest_lv >= 1 and variant == "RESISTANCE_MAP"),
        "context_badges": _sanitize_context_badges(raw_item.get("context_badges")),
        "followup_alert_text": str(raw_item.get("followup_alert_text") or "").strip(),
        "followup_reply_markup": raw_item.get("followup_reply_markup") if isinstance(raw_item.get("followup_reply_markup"), dict) else None,
    }


def _shrink_x_post_to_intent_limit(post: str, ticker: str, symbol: str, ref_s: str, inv_s: str) -> str:
    """Ensure x.com/intent/tweet?text=... encoded URL stays <= X_INTENT_URL_MAX_BYTES."""
    base_prefix = "https://x.com/intent/tweet?text="
    txt = str(post or "").strip()
    if len((base_prefix + urllib.parse.quote(txt, safe="")).encode("utf-8")) <= X_INTENT_URL_MAX_BYTES:
        return txt

    # Progressive safe shrink while preserving YouTube criteria note & NFA
    lines = [ln for ln in txt.splitlines()]
    compact = "\n".join(ln for ln in lines if "Full 12h delayed feed" not in ln and "daily market briefings" not in ln).strip()
    if len((base_prefix + urllib.parse.quote(compact, safe="")).encode("utf-8")) <= X_INTENT_URL_MAX_BYTES:
        return compact

    # Hard compact fallback
    short_fb = (
        f"${ticker} ({symbol}) — Real-Time Scanner Alert · 12h Delayed Release\n"
        f"Ref: {ref_s} | Invalidation: {inv_s}\n"
        "Check our upcoming YouTube peak recap video for exact scanner detection criteria.\n"
        "Guide → @bcs_scn bio. NFA."
    )
    return short_fb


def build_x_card_post_text(item: Dict[str, Any]) -> str:
    """
    Build English X post text (Part 1-3 + 3-A Dashboard alignment + clear 12h delayed phrasing).
    Strictly ZERO SL/TP/Win Rate/Track/unverified indicators.
    """
    ticker = item["ticker"]
    sym = item["symbol"]
    variant = item["variant"]
    ref_s = _fmt_price_adaptive(item["ref_price"])
    inv_s = _fmt_price_adaptive(item["sl_price"])
    sl_signed = item["sl_pct_signed"]
    sl_str = f"{sl_signed:+.1f}%" if sl_signed != 0 else "-6.0%"
    r1, r2, r5 = item["r1"], item["r2"], item["r5"]
    r1_s = _fmt_price_adaptive(r1["price"])
    r2_s = _fmt_price_adaptive(r2["price"])
    peak_s = _fmt_price_adaptive(item["peak_price"])

    highest_lv = int(item.get("highest_lv") or 0)
    peak_pct = float(item.get("peak_pct") or 0.0)
    is_r3_plus_jump = bool(variant in ("MILESTONE_R2", "EARLY_R2") and highest_lv >= 3 and peak_pct > float(r2["pct"]))

    if variant == "MILESTONE_R2":
        if is_r3_plus_jump:
            post = (
                f"${ticker} ({sym}) — R{highest_lv} Resistance Reached (Peak +{peak_pct:.1f}%)\n\n"
                f"Scan Ref: {ref_s} → Cleared R2 ({r2_s}) · Peak +{peak_pct:.1f}% | Invalidation: {inv_s} (Intact)\n\n"
                f"Tracking R3–R5 Extended Map (up to +{r5['pct']:.1f}%) live on Bull Engine Dashboard — real-time access guide in our free Telegram (@bcs_scn bio).\n"
                "Be sure to check our upcoming YouTube peak recap video for the exact scanner detection criteria. NFA."
            )
        else:
            post = (
                f"${ticker} ({sym}) — R2 Resistance Reached (+{r2['pct']:.1f}%)\n\n"
                f"Scan Ref: {ref_s} → R2: {r2_s} | Invalidation: {inv_s} (Intact)\n\n"
                f"Tracking R3–R5 Extended Map (up to +{r5['pct']:.1f}%) live on Bull Engine Dashboard — real-time access guide in our free Telegram (@bcs_scn bio).\n"
                "Be sure to check our upcoming YouTube peak recap video for the exact scanner detection criteria. NFA."
            )
    elif variant == "MILESTONE_PEAK":
        post = (
            f"${ticker} ({sym}) — Strategy Closed · Peak +{item['peak_pct']:.1f}%\n\n"
            f"Scan Ref: {ref_s} → Peak: {peak_s} ({item['max_r_cleared']}) | Hold: {item['hold_time']}\n"
            f"Initial Invalidation: {inv_s} (Logged)\n\n"
            "Be sure to check our upcoming YouTube peak recap video for the exact scanner detection criteria.\n"
            "Full 12h delayed archive & real-time access guide → @bcs_scn bio. NFA."
        )
    elif variant == "EARLY_R2":
        if is_r3_plus_jump:
            hdr = (
                f"${ticker} ({sym}) — Real-Time Scanner Alert · Early R{highest_lv} Breakout\n"
                f"Already cleared R{highest_lv} (Peak +{peak_pct:.1f}%) ahead of our 12h delayed X release.\n\n"
                if item.get("early_trigger")
                else (
                    f"${ticker} ({sym}) — Real-Time Scanner Alert · 12h Delayed Release\n"
                    f"Already cleared R{highest_lv} (Peak +{peak_pct:.1f}%) before our 12h delayed X release.\n\n"
                )
            )
            mid_line = f"Scan Ref: {ref_s} → Cleared R2 ({r2_s}) · Peak +{peak_pct:.1f}% | Invalidation: {inv_s}\n\n"
        else:
            hdr = (
                f"${ticker} ({sym}) — Real-Time Scanner Alert · Early R2 Breakout\n"
                f"Already cleared R2 (+{r2['pct']:.1f}%) ahead of our 12h delayed X release.\n\n"
                if item.get("early_trigger")
                else (
                    f"${ticker} ({sym}) — Real-Time Scanner Alert · 12h Delayed Release\n"
                    f"Already cleared R2 (+{r2['pct']:.1f}%) before our 12h delayed X release.\n\n"
                )
            )
            mid_line = f"Scan Ref: {ref_s} → R2: {r2_s} | Invalidation: {inv_s}\n\n"
        post = (
            hdr
            + mid_line
            + "Missed this move? No worries—full R3–R5 Live Dashboard & real-time access guide are in our free Telegram (@bcs_scn bio).\n"
            "Be sure to check our upcoming YouTube peak recap video for the exact scanner detection criteria. NFA."
        )
    elif variant == "EARLY_PEAK":
        # 2-6: Distinguish <12h immediate Early Peak Close from T0+12h delayed release
        hdr_pk = (
            f"${ticker} ({sym}) — Real-Time Scanner Alert · Early Peak Close\n"
            f"Closed at Peak +{item['peak_pct']:.1f}% ahead of our 12h delayed X release.\n\n"
            if item.get("early_trigger")
            else (
                f"${ticker} ({sym}) — Real-Time Scanner Alert · 12h Delayed Release\n"
                f"Closed at Peak +{item['peak_pct']:.1f}% before our 12h delayed X release.\n\n"
            )
        )
        post = (
            hdr_pk
            + f"Scan Ref: {ref_s} → Peak: {peak_s} ({item['max_r_cleared']}) | Initial Invalidation: {inv_s}\n\n"
            "Missed this move? No worries—full 12h delayed archive & real-time access guide are in our free Telegram (@bcs_scn bio).\n"
            "Be sure to check our upcoming YouTube peak recap video for the exact scanner detection criteria. NFA."
        )
    else:
        post = (
            f"${ticker} ({sym}) — Real-Time Scanner Alert · 12h Delayed Release\n\n"
            f"• Scan Reference: {ref_s} (alerted live 12h earlier)\n"
            f"• Invalidation: {inv_s} ({sl_str})\n\n"
            "[Mapped Resistance Zones]\n"
            f"• R1: {r1_s} (+{r1['pct']:.1f}% · {r1['r_mult']:.1f}R)\n"
            f"• R2: {r2_s} (+{r2['pct']:.1f}% · {r2['r_mult']:.1f}R)\n"
            f"• R3–R5 Extended Map (up to +{r5['pct']:.1f}%): Bull Engine Live Dashboard (real-time access guide in our free Telegram)\n\n"
            "Be sure to check our upcoming YouTube peak recap video for the exact scanner detection criteria.\n"
            "Full 12h delayed feed & daily market briefings → @bcs_scn bio.\n\n"
            "Scanner data output simulation only. Not financial advice (NFA)."
        )

    post = _shrink_x_post_to_intent_limit(post, ticker, sym, ref_s, inv_s)
    return assert_x_post_compliant(post, safe_tokens=(ticker, sym))


def build_x_card_intent_url(post_text: str) -> str:
    encoded = urllib.parse.quote(str(post_text or "").strip(), safe="")
    return f"https://x.com/intent/tweet?text={encoded}"


def build_x_card_html(item: Dict[str, Any]) -> str:
    """
    Build exact 1200x1500 px 4:5 dark-terminal card HTML (LightweightCharts + EMA 20 + Volume + Bento 2x2).
    """
    ticker = item["ticker"]
    sym = item["symbol"]
    exch = item["exchange"]
    mtype = item["market_type"]
    tf = item["tf_label"]
    variant = item.get("visual_variant") or item["variant"]
    scan_utc = item["scan_utc"]
    ref_p = item["ref_price"]
    sl_p = item["sl_price"]
    r1, r2, r5 = item["r1"], item["r2"], item["r5"]
    peak_p = item["peak_price"]
    peak_pct = item["peak_pct"]
    dec = item["decimals"]

    candles_full = item["candles"]
    closes_full = [c["close"] for c in candles_full]
    emas9_full = _compute_ema(closes_full, period=9)
    emas20_full = _compute_ema(closes_full, period=20)
    fonts_css = _get_local_fonts_css()

    # Dynamic ticker size — Feed-First XL bold so it pops without tapping on mobile X feeds
    ticker_len = len(ticker)
    ticker_font_px = 64 if ticker_len <= 7 else (54 if ticker_len <= 10 else 44)

    # Determine key bar index on FULL candle history first, then anchor EARLY_R2 / EARLY_PEAK
    # with ~26 pre-scan bars so SCAN REF frames with rich pre-breakout context on 120/100-bar payloads
    det_ts = item["detected_at"]
    scan_idx_full = 0
    best_dist = 10**18
    for idx_c, c in enumerate(candles_full):
        d = abs(c["time"] - det_ts)
        if d < best_dist:
            best_dist = d
            scan_idx_full = idx_c

    if variant in ("EARLY_R2", "EARLY_PEAK") and scan_idx_full > 28 and (len(candles_full) - scan_idx_full) >= 12:
        slice_start = max(0, scan_idx_full - 26)
        candles = candles_full[slice_start:]
        emas9 = emas9_full[slice_start:]
        emas20 = emas20_full[slice_start:]
        scan_idx = scan_idx_full - slice_start
    else:
        candles = candles_full
        emas9 = emas9_full
        emas20 = emas20_full
        scan_idx = scan_idx_full

    last_bar = candles[-1]
    if variant == "RESISTANCE_MAP":
        scan_idx = len(candles) - 1
    else:
        scan_idx = max(0, min(len(candles) - 2, scan_idx))

    r1_hit_idx = None
    r2_hit_idx = None
    peak_idx = scan_idx
    best_hi = -1.0
    if variant in ("EARLY_R2", "EARLY_PEAK"):
        for idx_c in range(scan_idx, len(candles)):
            hi_c = candles[idx_c]["high"]
            if r1_hit_idx is None and hi_c >= r1["price"]:
                r1_hit_idx = idx_c
            if r2_hit_idx is None and hi_c >= r2["price"]:
                r2_hit_idx = idx_c
            if hi_c >= best_hi:
                best_hi = hi_c
                peak_idx = idx_c
        # 2-9: Only snap R2 beacon to peak_idx if a bar actually reached/approached R2 (never float in mid-air)
        if variant == "EARLY_R2" and r2_hit_idx is None:
            r2_hit_idx = peak_idx if best_hi >= (r2["price"] * 0.99) else None

    x_logo_svg = (
        '<svg class="cta-x-ico" viewBox="0 0 24 24" aria-hidden="true">'
        '<path fill="currentColor" d="M18.244 2.25h3.308l-7.227 8.26 8.502 11.24H16.17l-5.214-6.817L4.99 21.75H1.68l7.73-8.835L1.254 2.25H8.08l4.713 6.231zm-1.161 17.52h1.833L7.084 4.126H5.117z"/>'
        "</svg>"
    )
    x_bio_pill_gold = f'<span class="cta-x-pill cta-x-pill-gold">{x_logo_svg}<span>@bcs_scn BIO</span></span>'
    x_bio_pill_dark = f'<span class="cta-x-pill cta-x-pill-dark">{x_logo_svg}<span>@bcs_scn BIO</span></span>'

    # Status pill, canvas ambient glow, outer A-2 metallic frame, brand strip right metric, pro 2-line bento cards, CTA
    header_handle_html = ""
    highest_lv = int(item.get("highest_lv") or 0)
    is_r3_plus = bool(variant == "EARLY_R2" and highest_lv >= 3 and peak_pct > float(r2["pct"]))
    if variant == "EARLY_R2":
        canvas_glow_cls = "glow-emerald"
        frame_cls = "frame-emerald"
        pill_cls = "pill-emerald"
        # P1 (2-7): When coin jumps directly to R3–R5, showcase actual tier & peak % (while keeping R3–R5 target prices gated!)
        r_badge_lv = highest_lv if is_r3_plus else 2
        r_badge_pct = peak_pct if is_r3_plus else float(r2["pct"])
        pill_txt = f"R{r_badge_lv} RESISTANCE REACHED"
        brand_right_html = (
            f'<div class="br-stack">'
            f'<div class="br-big br-emerald">+{r_badge_pct:.1f}%</div>'
            f'<div class="br-sub">R{r_badge_lv} REACHED</div>'
            f"</div>"
        )
        # (label, value, micro_pill_text, card_extra_cls, accent_cls, val_cls, pill_cls)
        milestone_micro = f"+{peak_pct:.1f}% PEAK" if is_r3_plus else _fmt_price_adaptive(r2["price"])
        bento_cards = [
            ("MILESTONE", f"R{r_badge_lv} Reached", milestone_micro, "", "acc-emerald", "val-emerald", "mp-emerald"),
            ("SCAN REFERENCE", _fmt_price_adaptive(ref_p), "LOCKED UTC", "", "acc-slate", "val-white", "mp-slate"),
            ("INVALIDATION", _fmt_price_adaptive(sl_p), f"-{item['risk_pct']:.1f}% · INTACT", "", "acc-red", "val-red", "mp-red"),
            ("EXTENDED MAP", "R3–R5 Live", f"UP TO +{r5['pct']:.1f}%", "bcard-gold", "acc-gold", "val-gold", "mp-gold"),
        ]
        cta_cls = "cta-outline-gold"
        cta_html = (
            f'<span class="cta-left-grp">'
            f'<span class="cta-chip">R3–R5 +{r5["pct"]:.0f}%</span>'
            f'<span class="cta-arrow">→</span>'
            f'<span class="cta-white-txt">Live Dashboard</span>'
            f"</span>"
            f"{x_bio_pill_gold}"
        )
    elif variant == "EARLY_PEAK":
        canvas_glow_cls = "glow-gold"
        frame_cls = "frame-gold"
        pill_cls = "pill-gold"
        pill_txt = "STRATEGY CLOSED · PEAK"
        brand_right_html = (
            f'<div class="br-stack">'
            f'<div class="br-big br-gold">+{peak_pct:.1f}%</div>'
            f'<div class="br-sub">PEAK MOVE</div>'
            f"</div>"
        )
        bento_cards = [
            ("FINAL STATUS", f"Closed · {item['max_r_cleared']}", item["hold_time"], "", "acc-emerald", "val-emerald", "mp-emerald"),
            ("PEAK MOVE", f"{_fmt_price_adaptive(ref_p)} → {_fmt_price_adaptive(peak_p)}", "", "", "acc-gold", "val-gold", ""),
            ("INVALIDATION", _fmt_price_adaptive(sl_p), f"-{item['risk_pct']:.1f}% · LOGGED", "", "acc-red", "val-red", "mp-red"),
            ("RANGE RATIO", f"{item['range_ratio']:.1f}×", "MOVE / FLOOR", "bcard-gold", "acc-gold", "val-gold", "mp-gold-strong"),
        ]
        cta_cls = "cta-solid-gold"
        cta_html = (
            '<span class="cta-left-grp"><span class="cta-dark-txt">100% Logged · Live Dashboard</span></span>'
            f"{x_bio_pill_dark}"
        )
    else:
        canvas_glow_cls = "glow-gold"
        frame_cls = "frame-gold"
        pill_cls = "pill-gold"
        pill_txt = "RESISTANCE MAP"
        brand_right_html = (
            '<div class="br-live-wrap">'
            '<span class="br-live-dot"></span>'
            '<span class="br-live">LIVE RESISTANCE LOG</span>'
            "</div>"
        )
        bento_cards = [
            ("SCAN REFERENCE", _fmt_price_adaptive(ref_p), "LOCKED UTC", "", "acc-slate", "val-white", "mp-slate"),
            ("INVALIDATION", _fmt_price_adaptive(sl_p), f"-{item['risk_pct']:.1f}% FLOOR", "", "acc-red", "val-red", "mp-red"),
            ("R1 RESISTANCE", _fmt_price_adaptive(r1["price"]), f"+{r1['pct']:.1f}% · {r1['r_mult']:.1f}R", "", "acc-emerald", "val-white", "mp-gold"),
            ("R2 RESISTANCE", _fmt_price_adaptive(r2["price"]), f"+{r2['pct']:.1f}% · {r2['r_mult']:.1f}R", "bcard-gold", "acc-gold", "val-gold", "mp-gold-strong"),
        ]
        cta_cls = "cta-outline-gold"
        cta_html = (
            f'<span class="cta-left-grp">'
            f'<span class="cta-chip">R3–R5 +{r5["pct"]:.0f}%</span>'
            f'<span class="cta-arrow">→</span>'
            f'<span class="cta-white-txt">Live Dashboard</span>'
            f"</span>"
            f"{x_bio_pill_gold}"
        )

    def _bval_size_cls(v_str: str) -> str:
        n_c = len(v_str)
        if n_c >= 16:
            return " bval-sm"
        if n_c >= 10:
            return " bval-md"
        return ""

    bento_html = "".join(
        f'<div class="bcard {acc_cls} {cls_extra}">'
        f'<div class="blbl{" blbl-gold" if cls_extra == "bcard-gold" else ""}">'
        f'<span class="bdot"></span>{html.escape(lbl)}</div>'
        f'<div class="brow">'
        f'<span class="bval {val_cls}{_bval_size_cls(val)}">{html.escape(val)}</span>'
        + (f'<span class="mpill {mp_cls}">{html.escape(mp_txt)}</span>' if mp_txt else "")
        + "</div></div>"
        for lbl, val, mp_txt, cls_extra, acc_cls, val_cls, mp_cls in bento_cards
    )

    if item["icon_b64"]:
        coin_icon_html = (
            f'<div class="coin-icon-wrap">'
            f'<img src="{item["icon_b64"]}" alt="{html.escape(ticker)}" class="coin-icon-img"/>'
            f"</div>"
        )
    else:
        mono = html.escape(item["monogram"])
        mono_sz = "28px" if len(item["monogram"]) <= 2 else ("22px" if len(item["monogram"]) == 3 else "18px")
        coin_icon_html = (
            f'<div class="coin-icon-wrap coin-monogram" data-asset-ident="1" style="font-size:{mono_sz}">{mono}</div>'
        )

    bull_uri = _load_bull_logo_data_uri()
    bull_img_html = (
        f'<img src="{bull_uri}" alt="BULL SCANNER" class="bull-logo"/>'
        if bull_uri
        else '<div class="bull-logo bull-mono">B</div>'
    )

    # Option 2-A: If display-only context_badges are present, lift status ribbon into chart top-left
    # and render the 2x2 FLOW/CROWD/RS/TAKER high-contrast pills on the right of the brand bar!
    ctx_pairs: List[Tuple[str, str]] = list(item.get("context_badges") or [])
    has_ctx_badges = len(ctx_pairs) > 0
    chart_status_html = ""
    if has_ctx_badges:
        if variant == "EARLY_R2":
            r_top_lv = highest_lv if is_r3_plus else 2
            r_top_pct = peak_pct if is_r3_plus else float(r2["pct"])
            chart_status_html = (
                f'<div class="chart-status-pill csp-emerald">'
                f'<span class="csp-dot"></span><span>+{r_top_pct:.1f}% · R{r_top_lv} REACHED</span></div>'
            )
        elif variant == "EARLY_PEAK":
            chart_status_html = (
                f'<div class="chart-status-pill csp-gold">'
                f'<span class="csp-dot"></span><span>+{peak_pct:.1f}% · PEAK MOVE</span></div>'
            )
        else:
            chart_status_html = (
                '<div class="chart-status-pill csp-gold">'
                '<span class="csp-dot"></span><span>LIVE RESISTANCE LOG</span></div>'
            )

        def _ctx_tone(v_str: str) -> str:
            if v_str in ("ALIGN", "BAL", "LEAD", "BID"):
                return "ctx-pos"
            if v_str in ("DIV", "HOT", "ASK"):
                return "ctx-warn"
            return "ctx-mid"

        ctx_items_html = "".join(
            f'<div class="ctx-pill {_ctx_tone(v)}">'
            f'<span class="ctx-dot"></span>'
            f'<span class="ctx-k">{html.escape(k)}:</span>'
            f'<span class="ctx-v">{html.escape(v)}</span>'
            f"</div>"
            for k, v in ctx_pairs
        )
        grid_cls = "ctx-grid ctx-grid-1col" if len(ctx_pairs) == 1 else "ctx-grid"
        brand_right_html = f'<div class="{grid_cls}">{ctx_items_html}</div>'

    # Ultra-slim 8.5% left rail (short REF/INV codes) + compact right padding so 120/100 candles fill wide across chart
    step_sec = (candles[-1]["time"] - candles[-2]["time"]) if len(candles) >= 2 else (14400 if tf == "4H" else (3600 if tf == "1H" else 900))
    step_sec = max(60, int(step_sec))
    left_pad = max(5, int(round(len(candles) * 0.085)))
    right_pad = 6 if variant == "RESISTANCE_MAP" else 4
    ws_head = [{"time": int(candles[0]["time"] - step_sec * i)} for i in range(left_pad, 0, -1)]
    ws_tail = [{"time": int(candles[-1]["time"] + step_sec * i)} for i in range(1, right_pad + 1)]

    # Tight Y-axis bounds (exclude R3-R5 so candles NEVER squash; leave clean headroom for peak/R2 callout)
    lo_bound = min(sl_p, min(c["low"] for c in candles))
    hi_candidates = [r2["price"], max(c["high"] for c in candles)]
    if variant == "EARLY_PEAK":
        hi_candidates.append(peak_p)
    hi_bound = max(hi_candidates)
    span_y = max(hi_bound - lo_bound, ref_p * 0.04, 1e-12)
    y_min = max(1e-12, lo_bound - span_y * 0.06)
    y_max = hi_bound + span_y * 0.13

    # Translucent emerald rally gradient data (from scan_idx onward for EARLY_R2 / EARLY_PEAK)
    rally_area = []
    if variant in ("EARLY_R2", "EARLY_PEAK"):
        rally_area = [{"time": c["time"], "value": c["close"]} for c in candles[scan_idx:]]

    chart_cfg = {
        "variant": variant,
        "tf": tf,
        "decimals": dec,
        "candles": [{"time": c["time"], "open": c["open"], "high": c["high"], "low": c["low"], "close": c["close"]} for c in candles],
        "volume": [
            {
                "time": c["time"],
                "value": c["volume"],
                "color": "rgba(34,229,155,0.42)" if c["close"] >= c["open"] else "rgba(255,91,105,0.42)",
            }
            for c in candles
        ],
        "ema9": [{"time": candles[i]["time"], "value": emas9[i]} for i in range(len(candles))],
        "ema20": [{"time": candles[i]["time"], "value": emas20[i]} for i in range(len(candles))],
        "rallyArea": rally_area,
        "wsHead": ws_head,
        "wsTail": ws_tail,
        "yMin": y_min,
        "yMax": y_max,
        "refPrice": ref_p,
        "invPrice": sl_p,
        "riskPct": item["risk_pct"],
        "r1Price": r1["price"],
        "r2Price": r2["price"],
        "r1Pct": r1["pct"],
        "r2Pct": r2["pct"],
        "peakPrice": peak_p,
        "peakPct": peak_pct,
        "highestLv": item["highest_lv"],
        "scanIdx": scan_idx,
        "scanTime": candles[scan_idx]["time"],
        "scanTimeLabel": scan_utc,
        "hasTopLeftStatus": has_ctx_badges,
        "r1HitTime": candles[r1_hit_idx]["time"] if r1_hit_idx is not None else None,
        "r2HitTime": candles[r2_hit_idx]["time"] if r2_hit_idx is not None else None,
        "peakTime": candles[peak_idx]["time"] if variant == "EARLY_PEAK" else None,
    }
    cfg_json = json.dumps(chart_cfg, separators=(",", ":"))

    html_doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width={CARD_WIDTH}, height={CARD_HEIGHT}, initial-scale=1.0" />
{_get_lw_charts_inline_tag()}
<style>
  {fonts_css}
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  html, body {{
    width: {CARD_WIDTH}px;
    height: {CARD_HEIGHT}px;
    background: #0A101E;
    color: #FFFFFF;
    font-family: 'Plus Jakarta Sans', 'Inter', 'Noto Sans', -apple-system, BlinkMacSystemFont, sans-serif;
    overflow: hidden;
    -webkit-font-smoothing: antialiased;
    text-rendering: geometricPrecision;
  }}
  /* Option 1 Feed-Safe Inward Bold Metallic Outer Frame (10px outer dark gutter + 12px bold rim = 24px at 2x Retina, 100% unclipped on X mobile feed!) */
  .frame-shell {{
    width: {CARD_WIDTH}px;
    height: {CARD_HEIGHT}px;
    padding: 10px;
    background: #0A101E;
    display: flex;
  }}
  .frame-ring {{
    width: 100%;
    height: 100%;
    padding: 12px;
    border-radius: 34px;
    display: flex;
  }}
  .frame-gold {{
    background: linear-gradient(145deg, #FEF9C3 0%, #FBBF24 22%, #F59E0B 48%, #FEF08A 74%, #D97706 100%);
    box-shadow: 0 0 26px rgba(251,191,36,0.58), inset 0 1px 0 rgba(255,255,255,0.65);
  }}
  .frame-emerald {{
    background: linear-gradient(145deg, #D1FAE5 0%, #22E59B 22%, #10B981 48%, #6EE7B7 74%, #059669 100%);
    box-shadow: 0 0 26px rgba(34,229,155,0.60), inset 0 1px 0 rgba(255,255,255,0.65);
  }}
  .canvas {{
    width: 100%;
    height: 100%;
    border-radius: 22px;
    padding: 12px 12px 10px 12px;
    display: flex;
    flex-direction: column;
    gap: 10px;
    position: relative;
    overflow: hidden;
    box-shadow: inset 0 1px 0 rgba(255,255,255,0.28), inset 0 0 18px rgba(251,191,36,0.10);
  }}
  .glow-gold {{
    background:
      radial-gradient(ellipse 720px 380px at 84% 3%, rgba(251,191,36,0.26), transparent 72%),
      radial-gradient(ellipse 520px 280px at 14% 6%, rgba(56,189,248,0.12), transparent 72%),
      radial-gradient(ellipse 960px 580px at 50% 50%, rgba(30,45,78,0.58), transparent 78%),
      #0E1526;
  }}
  .glow-emerald {{
    background:
      radial-gradient(ellipse 740px 400px at 82% 3%, rgba(34,229,155,0.30), transparent 72%),
      radial-gradient(ellipse 520px 280px at 14% 6%, rgba(56,189,248,0.12), transparent 72%),
      radial-gradient(ellipse 960px 580px at 50% 50%, rgba(30,45,78,0.58), transparent 78%),
      #0E1526;
  }}

  /* 1. Top Header (~6.4% = 96px) */
  .header {{
    height: 96px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 0 2px;
    flex-shrink: 0;
  }}
  .h-left {{
    display: flex;
    align-items: center;
    gap: 18px;
    min-width: 0;
  }}
  .h-right {{
    display: flex;
    align-items: center;
    gap: 14px;
    flex-shrink: 0;
  }}
  .header-handle {{
    font-family: 'JetBrains Mono', monospace;
    font-size: 19px;
    font-weight: 700;
    color: #CBD5E1;
    letter-spacing: 0.2px;
  }}
  .coin-icon-wrap {{
    width: 80px;
    height: 80px;
    border-radius: 50%;
    overflow: hidden;
    border: 2.5px solid rgba(255,255,255,0.32);
    background: linear-gradient(145deg, #1E2C4A, #10182B);
    display: flex;
    align-items: center;
    justify-content: center;
    flex-shrink: 0;
    box-shadow: 0 0 0 4px rgba(251,191,36,0.16), 0 8px 22px rgba(0,0,0,0.45);
  }}
  .coin-icon-img {{
    width: 100%;
    height: 100%;
    object-fit: cover;
  }}
  .coin-monogram {{
    border: 2.8px solid #FBBF24;
    font-family: 'Plus Jakarta Sans', sans-serif;
    font-weight: 800;
    color: #FEF08A;
    letter-spacing: 0.4px;
    background: radial-gradient(circle at 32% 24%, #314468, #11192B);
    box-shadow: 0 0 0 4px rgba(251,191,36,0.20), 0 0 24px rgba(251,191,36,0.36);
  }}
  .ticker-block {{
    display: flex;
    flex-direction: column;
    gap: 5px;
  }}
  .ticker-main {{
    font-family: 'Plus Jakarta Sans', sans-serif;
    font-size: {ticker_font_px}px;
    font-weight: 800;
    letter-spacing: -1.2px;
    line-height: 0.98;
    color: #FFFFFF;
    text-shadow: 0 2px 14px rgba(0,0,0,0.35);
  }}
  .ticker-sub {{
    font-family: 'JetBrains Mono', monospace;
    font-size: 20.5px;
    font-weight: 700;
    letter-spacing: 0.55px;
    color: #E2E8F0;
  }}
  .status-pill {{
    padding: 15px 30px;
    border-radius: 999px;
    font-family: 'Plus Jakarta Sans', sans-serif;
    font-size: 21px;
    font-weight: 800;
    letter-spacing: 0.85px;
    text-transform: uppercase;
    white-space: nowrap;
  }}
  .pill-gold {{
    background: linear-gradient(180deg, #FEF08A 0%, #FBBF24 52%, #E5940A 100%);
    color: #070A10;
    box-shadow: 0 0 34px rgba(251,191,36,0.52), 0 6px 18px rgba(0,0,0,0.42), inset 0 1.5px 0 rgba(255,255,255,0.70);
  }}
  .pill-emerald {{
    background: linear-gradient(180deg, #86F8CB 0%, #22E59B 52%, #10B981 100%);
    color: #03140D;
    box-shadow: 0 0 36px rgba(34,229,155,0.55), 0 6px 18px rgba(0,0,0,0.42), inset 0 1.5px 0 rgba(255,255,255,0.68);
  }}

  /* 2. Expanded Luminous High-Contrast Terminal Chart (~52% = 760px+, wider candles via 8.5% left rail) */
  .chart-panel {{
    flex: 1;
    min-height: 720px;
    background: linear-gradient(180deg, #152138 0%, #131D31 100%);
    border: 1.6px solid rgba(148,163,184,0.32);
    border-radius: 20px;
    display: flex;
    flex-direction: column;
    overflow: hidden;
    position: relative;
    box-shadow: 0 16px 42px rgba(0,0,0,0.45), inset 0 1px 0 rgba(255,255,255,0.14);
  }}
  .chart-panel::before {{
    content: '';
    position: absolute;
    top: 0;
    left: 10%;
    right: 10%;
    height: 1.5px;
    background: linear-gradient(90deg, transparent, rgba(255,255,255,0.34), transparent);
    z-index: 30;
    pointer-events: none;
  }}
  .chart-topbar {{
    height: 54px;
    padding: 6px 18px 0 18px;
    background: transparent;
    display: flex;
    align-items: center;
    justify-content: space-between;
    font-family: 'JetBrains Mono', monospace;
    font-variant-numeric: tabular-nums;
    font-size: 17.5px;
    font-weight: 700;
    flex-shrink: 0;
  }}
  .tb-left {{
    display: flex;
    align-items: center;
    gap: 13px;
    color: #E2E8F0;
    white-space: nowrap;
  }}
  .tb-sym {{ color: #FFFFFF; font-weight: 800; letter-spacing: 0.2px; font-size: 18.5px; }}
  .tb-ohlc span {{ color: #94A3B8; margin-right: 3px; font-weight: 700; }}
  .tb-ohlc b {{ color: #FFFFFF; margin-right: 9px; font-weight: 800; }}
  .tb-ema-group {{ display: inline-flex; align-items: center; gap: 11px; }}
  .tb-ema {{ display: inline-flex; align-items: center; gap: 6px; color: #F1F5F9; font-size: 16.5px; font-weight: 800; }}
  .tb-ema9-dash {{ display: inline-block; width: 13px; height: 3px; background: #38BDF8; border-radius: 1.5px; }}
  .tb-ema20-dash {{ display: inline-block; width: 14px; height: 3.5px; background: #FBBF24; border-radius: 1.5px; }}
  .tb-scan {{
    color: #FEF08A;
    background: rgba(251,191,36,0.18);
    border: 1.5px solid rgba(251,191,36,0.58);
    padding: 5px 13px;
    border-radius: 8px;
    font-size: 16.5px;
    font-weight: 800;
    letter-spacing: 0.3px;
    white-space: nowrap;
  }}
  #chart-stage {{
    flex: 1;
    width: 100%;
    position: relative;
    overflow: hidden;
  }}
  #chart-el {{
    width: 100%;
    height: 100%;
    position: relative;
  }}
  #tv-attr-logo, .tv-lightweight-charts a {{
    display: none !important;
    opacity: 0 !important;
  }}
  #callout-layer {{
    position: absolute;
    inset: 0;
    pointer-events: none;
    z-index: 20;
    overflow: hidden;
  }}
  .left-rail-mask {{
    position: absolute;
    left: 0;
    top: 0;
    bottom: 31px;
    background: linear-gradient(90deg, #131D31 0%, #131D31 85%, rgba(19,29,49,0) 100%);
    z-index: 12;
  }}
  .left-time-mask {{
    position: absolute;
    left: 0;
    bottom: 0;
    height: 34px;
    background: linear-gradient(90deg, #131D31 0%, #131D31 86%, rgba(19,29,49,0) 100%);
    z-index: 15;
  }}
  .right-vol-mask {{
    position: absolute;
    bottom: 31px;
    background: linear-gradient(180deg, rgba(19,29,49,0) 0%, #131D31 14%, #131D31 100%);
    z-index: 15;
  }}
  .vol-divider {{
    position: absolute;
    height: 1px;
    background: linear-gradient(90deg, rgba(148,163,184,0.10), rgba(148,163,184,0.24) 50%, rgba(148,163,184,0.10));
    z-index: 14;
  }}
  .zone-glow {{
    position: absolute;
    pointer-events: none;
    z-index: 8;
  }}
  .zg-gold {{
    height: 14px;
    background: linear-gradient(180deg, rgba(251,191,36,0.16) 0%, rgba(251,191,36,0) 100%);
  }}
  .zg-emerald {{
    height: 16px;
    background: linear-gradient(180deg, rgba(34,229,155,0.20) 0%, rgba(34,229,155,0) 100%);
  }}
  .zg-red {{
    height: 18px;
    background: linear-gradient(180deg, rgba(255,91,105,0.18) 0%, rgba(255,91,105,0) 100%);
  }}

  .left-lvl {{
    position: absolute;
    left: 6px;
    transform: translateY(-50%);
    text-align: right;
    z-index: 18;
    line-height: 1.08;
    font-family: 'Plus Jakarta Sans', sans-serif;
  }}
  .left-lvl-title {{
    font-size: 22px;
    font-weight: 800;
    letter-spacing: 0.3px;
    white-space: nowrap;
  }}
  .left-lvl-pct {{
    font-family: 'JetBrains Mono', monospace;
    font-variant-numeric: tabular-nums;
    font-size: 19px;
    font-weight: 800;
    margin-top: 2px;
  }}
  .ll-gold .left-lvl-title {{ color: #FDE047; }}
  .ll-gold .left-lvl-pct {{ color: #FCD34D; }}
  .ll-emerald .left-lvl-title {{ color: #4DF5B5; }}
  .ll-emerald .left-lvl-pct {{ color: #4DF5B5; }}
  .ll-white .left-lvl-title {{ color: #FFFFFF; letter-spacing: 0.45px; }}
  .scan-time-tick {{
    position: absolute;
    bottom: 29px;
    width: 2px;
    height: 7px;
    background: #FBBF24;
    transform: translateX(-50%);
    z-index: 28;
  }}
  .scan-time-pill {{
    position: absolute;
    bottom: 2px;
    transform: translateX(-50%);
    height: 27px;
    padding: 0 13px;
    border-radius: 7px;
    background: rgba(251,191,36,0.20);
    border: 1.4px solid rgba(251,191,36,0.68);
    color: #FEF08A;
    font-family: 'JetBrains Mono', monospace;
    font-variant-numeric: tabular-nums;
    font-size: 16.5px;
    font-weight: 800;
    letter-spacing: 0.35px;
    display: flex;
    align-items: center;
    gap: 6px;
    white-space: nowrap;
    z-index: 28;
    box-shadow: 0 2px 12px rgba(0,0,0,0.45);
  }}
  .ll-red .left-lvl-title {{ color: #FF8590; font-size: 21px; }}
  .ll-red .left-lvl-pct {{ color: #FF8590; }}

  /* Custom Zero-Collision Rounded Right Y-Axis Price Pills + Tight Behind-Pill Shield (never slices adjacent ticks!) */
  .rp-shield {{
    position: absolute;
    transform: translateY(-50%);
    height: 44px;
    background: linear-gradient(180deg, rgba(19,29,49,0) 0%, #131D31 12%, #131D31 88%, rgba(19,29,49,0) 100%);
    z-index: 23;
    pointer-events: none;
  }}
  .rp-pill {{
    position: absolute;
    transform: translateY(-50%);
    height: 38px;
    border-radius: 8px;
    display: flex;
    align-items: center;
    justify-content: center;
    font-family: 'JetBrains Mono', monospace;
    font-variant-numeric: tabular-nums;
    font-weight: 800;
    letter-spacing: -0.3px;
    z-index: 25;
    box-shadow: 0 0 0 4px #131D31, 0 4px 12px rgba(0,0,0,0.45);
    white-space: nowrap;
  }}
  .rp-gold {{
    background: linear-gradient(180deg, #FEF08A 0%, #FBBF24 100%);
    color: #070A10;
    box-shadow: 0 0 0 4px #131D31, 0 0 16px rgba(251,191,36,0.38), inset 0 1px 0 rgba(255,255,255,0.58);
  }}
  .rp-emerald {{
    background: linear-gradient(180deg, #6FF7C5 0%, #22E59B 100%);
    color: #03140D;
    box-shadow: 0 0 0 4px #131D31, 0 0 16px rgba(34,229,155,0.42), inset 0 1px 0 rgba(255,255,255,0.58);
  }}
  .rp-white {{
    background: linear-gradient(180deg, #FFFFFF 0%, #E2E8F0 100%);
    color: #070A10;
    box-shadow: 0 0 0 4px #131D31, 0 4px 12px rgba(0,0,0,0.42);
  }}
  .rp-red {{
    background: linear-gradient(180deg, #FF6B78 0%, #EF4444 100%);
    color: #FFFFFF;
    box-shadow: 0 0 0 4px #131D31, 0 0 14px rgba(239,68,68,0.38), inset 0 1px 0 rgba(255,255,255,0.35);
  }}

  .scan-ref-box {{
    position: absolute;
    background: linear-gradient(180deg, rgba(251, 191, 36, 0.20) 0%, rgba(251, 191, 36, 0.09) 100%);
    border: 1.8px solid rgba(251, 191, 36, 0.90);
    border-radius: 8px;
    z-index: 14;
    box-shadow: 0 0 24px rgba(251,191,36,0.16), inset 0 0 16px rgba(251,191,36,0.12);
  }}
  .scan-ref-box-lbl {{
    position: absolute;
    left: 50%;
    top: -30px;
    transform: translateX(-50%);
    font-family: 'Plus Jakarta Sans', sans-serif;
    font-size: 18.5px;
    font-weight: 800;
    letter-spacing: 0.6px;
    color: #FEF08A;
    white-space: nowrap;
    text-shadow: 0 2px 10px rgba(0,0,0,0.95);
  }}
  .vol-tag {{
    position: absolute;
    font-family: 'JetBrains Mono', monospace;
    font-size: 15.5px;
    font-weight: 800;
    letter-spacing: 1px;
    color: #CBD5E1;
    z-index: 18;
  }}
  .callout-svg {{
    position: absolute;
    inset: 0;
    z-index: 22;
    overflow: visible;
    shape-rendering: geometricPrecision;
  }}
  .callout-card {{
    position: absolute;
    z-index: 26;
    border-radius: 14px;
    padding: 12px 26px;
    text-align: center;
    white-space: nowrap;
    backdrop-filter: blur(8px);
  }}
  .cc-emerald {{
    background: linear-gradient(180deg, rgba(11, 58, 42, 0.96) 0%, rgba(7, 38, 28, 0.98) 100%);
    border: 2.2px solid #4DF5B5;
    box-shadow: 0 8px 30px rgba(34,229,155,0.46), inset 0 1px 0 rgba(134,248,203,0.45);
  }}
  .cc-emerald .cc-main {{
    font-family: 'JetBrains Mono', monospace;
    font-variant-numeric: tabular-nums;
    font-size: 30px;
    font-weight: 800;
    color: #7CFFD0;
    letter-spacing: 0.1px;
  }}
  .cc-gold {{
    background: linear-gradient(180deg, rgba(42, 31, 14, 0.96) 0%, rgba(24, 18, 9, 0.98) 100%);
    border: 2.2px solid #FBBF24;
    box-shadow: 0 8px 32px rgba(251,191,36,0.48), inset 0 1px 0 rgba(254,240,138,0.45);
    padding: 12px 26px;
  }}
  .cc-gold .cc-main {{
    font-family: 'JetBrains Mono', monospace;
    font-variant-numeric: tabular-nums;
    font-size: 30px;
    font-weight: 800;
    color: #FEF08A;
    letter-spacing: 0.1px;
    line-height: 1.12;
  }}
  .cc-gold .cc-sub {{
    font-family: 'JetBrains Mono', monospace;
    font-variant-numeric: tabular-nums;
    font-size: 21px;
    font-weight: 800;
    color: #FFFFFF;
    margin-top: 3px;
  }}

  /* 3. Enlarged Middle Brand Profile Bar (~8.4% = 124px; 90px Bull Medallion + XL 2x2 Context Badges) */
  .brand-bar {{
    height: 124px;
    background: linear-gradient(180deg, #1B2945 0%, #131D31 100%);
    border: 1.8px solid rgba(251,191,36,0.40);
    border-radius: 16px;
    padding: 0 18px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    flex-shrink: 0;
    position: relative;
    overflow: hidden;
    box-shadow: 0 10px 28px rgba(0,0,0,0.38), inset 0 1px 0 rgba(255,255,255,0.16);
  }}
  /* Top-left inside chart status badge (Option 2-A) */
  .chart-status-pill {{
    position: absolute;
    left: 16px;
    top: 10px;
    z-index: 26;
    height: 36px;
    padding: 0 16px;
    border-radius: 999px;
    display: inline-flex;
    align-items: center;
    gap: 9px;
    font-family: 'Plus Jakarta Sans', sans-serif;
    font-size: 17.5px;
    font-weight: 800;
    letter-spacing: 0.75px;
    white-space: nowrap;
    backdrop-filter: blur(8px);
    pointer-events: none;
  }}
  .csp-gold {{
    background: rgba(14, 22, 38, 0.88);
    border: 1.6px solid rgba(251, 191, 36, 0.65);
    color: #FEF08A;
    box-shadow: 0 4px 16px rgba(0, 0, 0, 0.42), 0 0 16px rgba(251, 191, 36, 0.18);
  }}
  .csp-gold .csp-dot {{
    width: 10px;
    height: 10px;
    border-radius: 50%;
    background: #FBBF24;
    box-shadow: 0 0 12px rgba(251, 191, 36, 0.95);
  }}
  .csp-emerald {{
    background: rgba(8, 30, 26, 0.90);
    border: 1.6px solid rgba(77, 245, 181, 0.72);
    color: #7CFFD0;
    box-shadow: 0 4px 16px rgba(0, 0, 0, 0.42), 0 0 18px rgba(34, 229, 155, 0.24);
  }}
  .csp-emerald .csp-dot {{
    width: 10px;
    height: 10px;
    border-radius: 50%;
    background: #22E59B;
    box-shadow: 0 0 12px rgba(34, 229, 155, 0.95);
  }}
  /* 2x2 Enlarged Feed-Visible Context Badges Grid on Brand Bar Right */
  .ctx-grid {{
    display: grid;
    grid-template-columns: repeat(2, minmax(218px, auto));
    gap: 9px 11px;
    align-items: center;
  }}
  .ctx-grid-1col {{
    grid-template-columns: minmax(218px, auto);
  }}
  .ctx-pill {{
    height: 43px;
    padding: 0 15px;
    border-radius: 10px;
    background: rgba(11, 18, 34, 0.92);
    border: 1.8px solid rgba(148, 163, 184, 0.48);
    display: inline-flex;
    align-items: center;
    gap: 8px;
    font-family: 'JetBrains Mono', monospace;
    font-size: 20.5px;
    font-weight: 800;
    letter-spacing: 0.2px;
    white-space: nowrap;
    box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.10);
  }}
  .ctx-dot {{
    width: 9.5px;
    height: 9.5px;
    border-radius: 50%;
    flex-shrink: 0;
  }}
  .ctx-k {{ color: #CBD5E1; }}
  .ctx-pos {{ border-color: rgba(77, 245, 181, 0.50); }}
  .ctx-pos .ctx-dot {{ background: #22E59B; box-shadow: 0 0 9px rgba(34, 229, 155, 0.90); }}
  .ctx-pos .ctx-v {{ color: #4DF5B5; }}
  .ctx-mid {{ border-color: rgba(251, 191, 36, 0.50); }}
  .ctx-mid .ctx-dot {{ background: #FBBF24; box-shadow: 0 0 9px rgba(251, 191, 36, 0.90); }}
  .ctx-mid .ctx-v {{ color: #FDE047; }}
  .ctx-warn {{ border-color: rgba(255, 133, 144, 0.56); }}
  .ctx-warn .ctx-dot {{ background: #FF5B69; box-shadow: 0 0 9px rgba(255, 91, 105, 0.90); }}
  .ctx-warn .ctx-v {{ color: #FF8590; }}
  .brand-bar::before {{
    content: '';
    position: absolute;
    top: 0;
    left: 14%;
    right: 14%;
    height: 1.5px;
    background: linear-gradient(90deg, transparent, rgba(251,191,36,0.48), transparent);
  }}
  .brand-left {{
    display: flex;
    align-items: center;
    gap: 16px;
  }}
  .bull-logo {{
    width: 90px;
    height: 90px;
    border-radius: 50%;
    object-fit: cover;
    flex-shrink: 0;
    filter: drop-shadow(0 0 16px rgba(251,191,36,0.52));
  }}
  .bull-mono {{
    background: #131D31;
    border: 2.5px solid #FBBF24;
    color: #FBBF24;
    font-weight: 800;
    font-size: 34px;
    display: flex;
    align-items: center;
    justify-content: center;
  }}
  .brand-stack {{
    display: flex;
    flex-direction: column;
    gap: 5px;
  }}
  .brand-title-row {{
    display: flex;
    align-items: center;
    gap: 11px;
  }}
  .brand-name {{
    font-family: 'Plus Jakarta Sans', sans-serif;
    font-size: 35px;
    font-weight: 800;
    letter-spacing: 0.45px;
    background: linear-gradient(180deg, #FEF08A 0%, #FBBF24 100%);
    -webkit-background-clip: text;
    -webkit-text-fill-color: transparent;
    line-height: 1.05;
  }}
  .brand-official {{
    font-family: 'JetBrains Mono', monospace;
    font-size: 15.5px;
    font-weight: 800;
    letter-spacing: 0.7px;
    color: #FEF08A;
    background: rgba(251,191,36,0.22);
    border: 1.5px solid rgba(251,191,36,0.58);
    padding: 4px 11px;
    border-radius: 999px;
  }}
  .brand-handle {{
    font-family: 'JetBrains Mono', monospace;
    font-size: 24px;
    font-weight: 700;
    color: #F1F5F9;
  }}
  .br-live-wrap {{
    display: flex;
    align-items: center;
    gap: 11px;
  }}
  .br-live-dot {{
    width: 11px;
    height: 11px;
    border-radius: 50%;
    background: #FBBF24;
    box-shadow: 0 0 12px rgba(251,191,36,0.95);
  }}
  .br-live {{
    font-family: 'Plus Jakarta Sans', sans-serif;
    font-size: 22px;
    font-weight: 800;
    letter-spacing: 0.85px;
    color: #FDE68A;
  }}
  .br-stack {{
    display: flex;
    flex-direction: column;
    align-items: flex-end;
    line-height: 0.98;
  }}
  .br-big {{
    font-family: 'JetBrains Mono', monospace;
    font-variant-numeric: tabular-nums;
    font-size: 44px;
    font-weight: 800;
    letter-spacing: -1px;
  }}
  .br-sub {{
    font-family: 'Plus Jakarta Sans', sans-serif;
    font-size: 16.5px;
    font-weight: 800;
    letter-spacing: 0.95px;
    color: #E2E8F0;
    margin-top: 4px;
  }}
  .br-emerald {{ color: #4DF5B5; }}
  .br-gold {{ color: #FEF08A; }}

  /* 4. Compact High-Contrast 2x2 Pro Bento Grid (slimmed so Profile+Badges bar commands focus) */
  .bento-grid {{
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 9px;
    flex-shrink: 0;
  }}
  .bcard {{
    background: linear-gradient(180deg, #1E2D4C 0%, #16223A 100%);
    border: 1.8px solid rgba(148,163,184,0.38);
    border-radius: 14px;
    padding: 9px 15px 9px 21px;
    display: flex;
    flex-direction: column;
    justify-content: center;
    gap: 5px;
    min-height: 94px;
    position: relative;
    overflow: hidden;
    box-shadow: 0 8px 22px rgba(0,0,0,0.34), inset 0 1px 0 rgba(255,255,255,0.16);
  }}
  .bcard::after {{
    content: '';
    position: absolute;
    left: 8px;
    top: 12px;
    bottom: 12px;
    width: 4.5px;
    border-radius: 999px;
  }}
  .acc-slate::after {{ background: #CBD5E1; }}
  .acc-red::after {{ background: #FF5B69; box-shadow: 0 0 12px rgba(255,91,105,0.72); }}
  .acc-emerald::after {{ background: #22E59B; box-shadow: 0 0 12px rgba(34,229,155,0.72); }}
  .acc-gold::after {{ background: #FBBF24; box-shadow: 0 0 14px rgba(251,191,36,0.82); }}

  .bcard-gold {{
    border: 2.2px solid rgba(251,191,36,0.98);
    background: linear-gradient(135deg, rgba(251,191,36,0.28) 0%, #1C2946 68%);
    box-shadow: 0 0 28px rgba(251,191,36,0.26), inset 0 1px 0 rgba(254,240,138,0.48);
  }}
  .blbl {{
    display: flex;
    align-items: center;
    gap: 8px;
    font-family: 'Plus Jakarta Sans', sans-serif;
    font-size: 19.5px;
    font-weight: 800;
    letter-spacing: 0.55px;
    color: #F8FAFC;
    text-transform: uppercase;
  }}
  .blbl-gold {{ color: #FEF08A; }}
  .bdot {{
    width: 8px;
    height: 8px;
    border-radius: 50%;
    flex-shrink: 0;
  }}
  .acc-slate .bdot {{ background: #F8FAFC; }}
  .acc-red .bdot {{ background: #FF8590; }}
  .acc-emerald .bdot {{ background: #4DF5B5; }}
  .acc-gold .bdot {{ background: #FDE047; }}

  .brow {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 9px;
    white-space: nowrap;
  }}
  .bval {{
    font-family: 'JetBrains Mono', monospace;
    font-variant-numeric: tabular-nums;
    font-size: 37px;
    font-weight: 800;
    line-height: 1.02;
    letter-spacing: -0.8px;
  }}
  .bval-md {{
    font-size: 31px;
    letter-spacing: -0.6px;
  }}
  .bval-sm {{
    font-size: 27px;
    letter-spacing: -0.45px;
  }}
  .mpill {{
    font-family: 'JetBrains Mono', monospace;
    font-variant-numeric: tabular-nums;
    font-size: 20px;
    font-weight: 800;
    padding: 5px 11px;
    border-radius: 8px;
    letter-spacing: -0.1px;
  }}
  .mp-slate {{
    background: rgba(148,163,184,0.30);
    border: 1.6px solid rgba(226,232,240,0.62);
    color: #FFFFFF;
  }}
  .mp-red {{
    background: rgba(255,91,105,0.34);
    border: 1.6px solid rgba(255,133,144,0.80);
    color: #FFFFFF;
  }}
  .mp-emerald {{
    background: rgba(34,229,155,0.32);
    border: 1.6px solid rgba(77,245,181,0.80);
    color: #ECFDF5;
  }}
  .mp-gold {{
    background: rgba(251,191,36,0.30);
    border: 1.6px solid rgba(253,224,71,0.82);
    color: #FEF9C3;
  }}
  .mp-gold-strong {{
    background: linear-gradient(180deg, #FEF08A 0%, #FBBF24 100%);
    border: none;
    color: #070A10;
    box-shadow: 0 2px 12px rgba(251,191,36,0.40);
  }}
  .val-white {{ color: #FFFFFF; }}
  .val-gold {{ color: #FDE047; }}
  .val-emerald {{ color: #4DF5B5; }}
  .val-red {{ color: #FF8590; }}

  /* 5. Bottom Feed-First ULTRA-LEGIBLE CTA Box + Disclaimer Box */
  .footer-wrap {{
    display: flex;
    flex-direction: column;
    gap: 8px;
    flex-shrink: 0;
  }}
  .cta-bar {{
    border-radius: 14px;
    padding: 11px 18px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 14px;
    font-family: 'Plus Jakarta Sans', sans-serif;
    font-size: 25px;
    font-weight: 800;
    letter-spacing: 0.1px;
    white-space: nowrap;
  }}
  .cta-left-grp {{
    display: inline-flex;
    align-items: center;
    gap: 11px;
    min-width: 0;
  }}
  .cta-outline-gold {{
    background: linear-gradient(90deg, rgba(251,191,36,0.18), rgba(251,191,36,0.32) 50%, rgba(251,191,36,0.18));
    border: 2.2px solid rgba(253,224,71,0.94);
    box-shadow: 0 0 26px rgba(251,191,36,0.26), inset 0 1px 0 rgba(254,240,138,0.38);
  }}
  .cta-chip {{
    font-family: 'JetBrains Mono', monospace;
    font-variant-numeric: tabular-nums;
    font-size: 22.5px;
    font-weight: 800;
    color: #070A10;
    background: linear-gradient(180deg, #FEF08A 0%, #FBBF24 100%);
    padding: 7px 14px;
    border-radius: 9px;
    letter-spacing: 0.1px;
  }}
  .cta-solid-gold {{
    background: linear-gradient(180deg, #FEF08A 0%, #FBBF24 52%, #E5940A 100%);
    border: none;
    color: #070A10;
    font-weight: 800;
    font-size: 25px;
    padding: 11px 18px;
    box-shadow: 0 6px 28px rgba(251,191,36,0.48), inset 0 1.5px 0 rgba(255,255,255,0.72);
  }}
  .cta-dark-txt {{ color: #070A10; font-weight: 800; letter-spacing: -0.1px; }}
  .cta-x-pill {{
    display: inline-flex;
    align-items: center;
    gap: 9px;
    padding: 8px 18px;
    border-radius: 10px;
    font-family: 'JetBrains Mono', monospace;
    font-size: 25px;
    font-weight: 800;
    letter-spacing: 0.25px;
    flex-shrink: 0;
  }}
  .cta-x-pill-gold {{
    background: linear-gradient(180deg, #FFFBEB 0%, #FDE047 52%, #F59E0B 100%);
    color: #070A10;
    box-shadow: 0 3px 16px rgba(251,191,36,0.55), inset 0 1px 0 rgba(255,255,255,0.78);
  }}
  .cta-x-pill-dark {{
    background: linear-gradient(180deg, #162138 0%, #09101E 100%);
    color: #FEF08A;
    border: 2px solid rgba(255,251,235,0.85);
    box-shadow: 0 4px 18px rgba(7,10,16,0.45);
  }}
  .cta-x-ico {{
    width: 24px;
    height: 24px;
    display: block;
    flex-shrink: 0;
  }}
  .cta-gold-txt {{ color: #FEF08A; font-weight: 800; }}
  .cta-arrow {{ color: #FDE047; font-weight: 800; }}
  .cta-sep {{ color: #E2E8F0; }}
  .cta-white-txt {{ color: #FFFFFF; font-weight: 800; }}
  .micro-footer {{
    text-align: center;
    font-family: 'Plus Jakarta Sans', sans-serif;
    font-size: 19px;
    font-weight: 700;
    color: #E2E8F0;
    letter-spacing: 0.2px;
    padding: 2px 0;
  }}
</style>
</head>
<body>
<div class="frame-shell">
<div class="frame-ring {frame_cls}">
<div class="canvas {canvas_glow_cls}">
  <div class="header">
    <div class="h-left">
      {coin_icon_html}
      <div class="ticker-block">
        <div class="ticker-main" data-asset-ident="1">${html.escape(ticker)}</div>
        <div class="ticker-sub" data-asset-ident="1">{html.escape(sym)} · {html.escape(exch)} {html.escape(mtype)} · {html.escape(tf)}</div>
      </div>
    </div>
    <div class="h-right">
      <div class="status-pill {pill_cls}">{html.escape(pill_txt)}</div>
      {header_handle_html}
    </div>
  </div>

  <div class="chart-panel">
    <div class="chart-topbar">
      <div class="tb-left">
        <span class="tb-sym" data-asset-ident="1">{html.escape(sym)} · {html.escape(tf)}</span>
        <span class="tb-ohlc">
          <span>H</span><b>{_fmt_price_adaptive(last_bar['high'])}</b>
          <span>L</span><b>{_fmt_price_adaptive(last_bar['low'])}</b>
          <span>C</span><b>{_fmt_price_adaptive(last_bar['close'])}</b>
        </span>
        <span class="tb-ema-group">
          <span class="tb-ema"><i class="tb-ema9-dash"></i>EMA 9</span>
          <span class="tb-ema"><i class="tb-ema20-dash"></i>EMA 20</span>
        </span>
      </div>
      <div class="tb-scan">SCAN: {html.escape(scan_utc)}</div>
    </div>
    <div id="chart-stage">
      <div id="chart-el"></div>
      <div id="callout-layer"></div>
      {chart_status_html}
    </div>
  </div>

  <div class="brand-bar">
    <div class="brand-left">
      {bull_img_html}
      <div class="brand-stack">
        <div class="brand-title-row">
          <div class="brand-name">BULL SCANNER</div>
          <span class="brand-official">OFFICIAL</span>
        </div>
        <div class="brand-handle">@bcs_scn</div>
      </div>
    </div>
    {brand_right_html}
  </div>

  <div class="bento-grid">
    {bento_html}
  </div>

  <div class="footer-wrap">
    <div class="cta-bar {cta_cls}">{cta_html}</div>
    <div class="micro-footer">Scanner data output simulation only · Not financial advice (NFA)</div>
  </div>
</div>
</div>
</div>

<script>
const CFG = {cfg_json};
function renderTerminalChart() {{
  const chartEl = document.getElementById('chart-el');
  const layer = document.getElementById('callout-layer');
  if (typeof LightweightCharts === 'undefined' || !chartEl) {{
    window.__CARD_ERROR = 'LightweightCharts missing';
    window.__CARD_READY = true;
    return;
  }}
  const W = chartEl.clientWidth || 1129;
  const H = chartEl.clientHeight || 860;
  const chart = LightweightCharts.createChart(chartEl, {{
    width: W,
    height: H,
    layout: {{
      background: {{ color: '#131D31' }},
      textColor: 'rgba(0, 0, 0, 0)',
      fontFamily: "'JetBrains Mono', 'DejaVu Sans Mono', monospace",
      fontSize: 17.5,
      attributionLogo: false,
    }},
    grid: {{
      vertLines: {{ color: 'rgba(148, 163, 184, 0.105)' }},
      horzLines: {{ color: 'rgba(148, 163, 184, 0.105)' }},
    }},
    rightPriceScale: {{
      borderColor: 'rgba(148, 163, 184, 0.26)',
      borderVisible: true,
      autoScale: true,
      entireTextOnly: true,
      ticksVisible: false,
      minimumWidth: 156,
      scaleMargins: {{ top: CFG.hasTopLeftStatus ? 0.095 : 0.06, bottom: 0.19 }},
    }},
    timeScale: {{
      borderColor: 'rgba(148, 163, 184, 0.26)',
      borderVisible: true,
      ticksVisible: false,
      timeVisible: true,
      secondsVisible: false,
      rightOffset: 2,
      barSpacing: 9,
      minBarSpacing: 2,
    }},
    crosshair: {{ mode: 0 }},
    localization: {{ locale: 'en-US', priceFormatter: (p) => Number(p).toFixed(CFG.decimals) }},
    handleScroll: false,
    handleScale: false,
  }});

  const fmtPriceJs = (p) => {{
    const v = Number(p);
    if (!isFinite(v)) return '';
    return v >= 1000
      ? v.toLocaleString('en-US', {{ minimumFractionDigits: CFG.decimals, maximumFractionDigits: CFG.decimals }})
      : v.toFixed(CFG.decimals);
  }};
  const minMove = Number((1 / Math.pow(10, CFG.decimals)).toFixed(CFG.decimals));
  const priceFmt = {{ type: 'custom', minMove: minMove, formatter: fmtPriceJs }};

  // Invisible bound series framing Y-axis cleanly without squashing candles
  const boundSeries = chart.addLineSeries({{
    color: 'rgba(0,0,0,0)',
    lineWidth: 1,
    priceLineVisible: false,
    lastValueVisible: false,
    crosshairMarkerVisible: false,
    priceFormat: priceFmt,
  }});
  const firstT = CFG.wsHead.length ? CFG.wsHead[0].time : CFG.candles[0].time;
  const lastT = CFG.wsTail.length ? CFG.wsTail[CFG.wsTail.length - 1].time : CFG.candles[CFG.candles.length - 1].time;
  boundSeries.setData([
    {{ time: firstT, value: CFG.yMin }},
    {{ time: lastT, value: CFG.yMax }},
  ]);

  // Translucent jade rally gradient fill UNDER candles for EARLY_R2 / EARLY_PEAK
  if (CFG.rallyArea && CFG.rallyArea.length >= 2) {{
    const areaSeries = chart.addAreaSeries({{
      lineColor: 'rgba(22, 199, 132, 0.0)',
      lineWidth: 1,
      topColor: 'rgba(22, 199, 132, 0.25)',
      bottomColor: 'rgba(22, 199, 132, 0.00)',
      priceLineVisible: false,
      lastValueVisible: false,
      crosshairMarkerVisible: false,
      priceFormat: priceFmt,
    }});
    areaSeries.setData(CFG.rallyArea);
  }}

  // Restrained pro volume histogram (bottom 14%)
  const volSeries = chart.addHistogramSeries({{
    priceFormat: {{ type: 'volume' }},
    priceScaleId: 'vol',
    lastValueVisible: false,
    priceLineVisible: false,
  }});
  chart.priceScale('vol').applyOptions({{
    scaleMargins: {{ top: 0.85, bottom: 0.01 }},
    borderVisible: false,
  }});
  volSeries.setData(CFG.volume);

  // Tuned high-luminance pro terminal candlesticks (Vivid Jade / Crisp Coral Crimson)
  const candleSeries = chart.addCandlestickSeries({{
    upColor: '#22E59B',
    downColor: '#FF5B69',
    borderUpColor: '#5AF7BC',
    borderDownColor: '#FF8590',
    wickUpColor: '#5AF7BC',
    wickDownColor: '#FF8590',
    priceFormat: priceFmt,
    lastValueVisible: false,
    priceLineVisible: false,
  }});
  candleSeries.setData(CFG.wsHead.concat(CFG.candles, CFG.wsTail));

  // Dual EMA Ribbon: EMA 20 (vivid warm gold 2.5px) + EMA 9 (crisp fast sky-cyan 1.6px)
  const ema20Series = chart.addLineSeries({{
    color: 'rgba(251, 191, 36, 0.96)',
    lineWidth: 2.5,
    priceLineVisible: false,
    lastValueVisible: false,
    crosshairMarkerVisible: false,
    priceFormat: priceFmt,
  }});
  ema20Series.setData(CFG.ema20);

  const ema9Series = chart.addLineSeries({{
    color: 'rgba(56, 189, 248, 0.92)',
    lineWidth: 1.6,
    priceLineVisible: false,
    lastValueVisible: false,
    crosshairMarkerVisible: false,
    priceFormat: priceFmt,
  }});
  ema9Series.setData(CFG.ema9);

  // Horizontal Lines ONLY (axisLabelVisible: false -> replaced by our zero-collision custom rounded pills!)
  candleSeries.createPriceLine({{
    price: CFG.refPrice,
    color: 'rgba(226, 232, 240, 0.78)',
    lineWidth: 2,
    lineStyle: 1,
    axisLabelVisible: false,
    title: '',
  }});
  candleSeries.createPriceLine({{
    price: CFG.invPrice,
    color: 'rgba(239, 68, 68, 0.88)',
    lineWidth: 2,
    lineStyle: 2,
    axisLabelVisible: false,
    title: '',
  }});

  if (CFG.variant === 'RESISTANCE_MAP') {{
    candleSeries.createPriceLine({{ price: CFG.r1Price, color: 'rgba(245, 166, 35, 0.88)', lineWidth: 2, lineStyle: 2, axisLabelVisible: false, title: '' }});
    candleSeries.createPriceLine({{ price: CFG.r2Price, color: '#F5A623', lineWidth: 2, lineStyle: 2, axisLabelVisible: false, title: '' }});
  }} else if (CFG.variant === 'EARLY_R2') {{
    candleSeries.createPriceLine({{ price: CFG.r1Price, color: 'rgba(245, 166, 35, 0.85)', lineWidth: 2, lineStyle: 2, axisLabelVisible: false, title: '' }});
    candleSeries.createPriceLine({{ price: CFG.r2Price, color: '#2EE59D', lineWidth: 2, lineStyle: 2, axisLabelVisible: false, title: '' }});
  }} else {{
    candleSeries.createPriceLine({{ price: CFG.r1Price, color: 'rgba(245, 166, 35, 0.80)', lineWidth: 2, lineStyle: 2, axisLabelVisible: false, title: '' }});
    candleSeries.createPriceLine({{ price: CFG.r2Price, color: 'rgba(245, 166, 35, 0.86)', lineWidth: 2, lineStyle: 2, axisLabelVisible: false, title: '' }});
    candleSeries.createPriceLine({{ price: CFG.peakPrice, color: 'rgba(245, 166, 35, 0.88)', lineWidth: 2, lineStyle: 1, axisLabelVisible: false, title: '' }});
  }}

  chart.timeScale().fitContent();

  // Synchronously flush rendered LightweightCharts canvas via takeScreenshot() + precision coordinate-synced overlays
  requestAnimationFrame(() => requestAnimationFrame(() => {{
    try {{
      const ts = chart.timeScale();
      const firstCandleX = ts.timeToCoordinate(CFG.candles[0].time);
      const railRight = Math.max(96, Math.min(118, (firstCandleX !== null ? firstCandleX : 108) - 8));
      const psApi = chart.priceScale('right');
      const psW = (psApi && typeof psApi.width === 'function' ? psApi.width() : 0) || 156;
      const plotRight = W - psW;
      const volLineY = Math.round(H * 0.815);
      const maxY = volLineY - 16;

      // 1) Left dark fade mask + bottom-left time-axis mask (eliminates orphan '27'/'25' tick!)
      const maskEl = document.createElement('div');
      maskEl.className = 'left-rail-mask';
      maskEl.style.width = (railRight + 10) + 'px';
      layer.appendChild(maskEl);

      const timeMask = document.createElement('div');
      timeMask.className = 'left-time-mask';
      const timeMaskW = Math.max(0, Math.round((firstCandleX !== null ? firstCandleX : railRight) - 44));
      timeMask.style.width = timeMaskW + 'px';
      layer.appendChild(timeMask);

      // 2) Right-axis volume-zone opaque mask (100% hides irrelevant price ticks beside VOL bars) + subtle VOL divider + VOL tag
      const volMask = document.createElement('div');
      volMask.className = 'right-vol-mask';
      volMask.style.left = (plotRight + 1) + 'px';
      volMask.style.top = (volLineY - 10) + 'px';
      volMask.style.width = psW + 'px';
      layer.appendChild(volMask);

      const volDiv = document.createElement('div');
      volDiv.className = 'vol-divider';
      volDiv.style.left = (railRight + 8) + 'px';
      volDiv.style.width = Math.max(200, plotRight - railRight - 10) + 'px';
      volDiv.style.top = volLineY + 'px';
      layer.appendChild(volDiv);

      const volEl = document.createElement('div');
      volEl.className = 'vol-tag';
      volEl.style.left = (railRight + 14) + 'px';
      volEl.style.top = (volLineY + 7) + 'px';
      volEl.textContent = 'VOL';
      layer.appendChild(volEl);

      // 3) Subtle Horizontal Liquidity Zone Micro-Glow Ribbons
      const addZoneGlow = (priceVal, cls) => {{
        const yz = candleSeries.priceToCoordinate(priceVal);
        if (yz === null || !isFinite(yz) || yz < 14 || yz > maxY) return;
        const g = document.createElement('div');
        g.className = 'zone-glow ' + cls;
        g.style.left = (railRight + 4) + 'px';
        g.style.width = Math.max(100, plotRight - railRight - 6) + 'px';
        g.style.top = Math.round(yz) + 'px';
        layer.appendChild(g);
      }};
      addZoneGlow(CFG.invPrice, 'zg-red');
      addZoneGlow(CFG.r1Price, 'zg-gold');
      addZoneGlow(CFG.r2Price, CFG.variant === 'EARLY_R2' ? 'zg-emerald' : 'zg-gold');

      // 4) Ultra-slim left-side short-code level labels (REF / INV / R1 / R2 — ZERO SL/TP)
      const rawLabels = [];
      const rawRightPills = [];
      if (CFG.variant === 'RESISTANCE_MAP') {{
        rawLabels.push({{ price: CFG.r2Price, title: 'R2', pct: '+' + CFG.r2Pct.toFixed(1) + '%', cls: 'll-gold' }});
        rawLabels.push({{ price: CFG.r1Price, title: 'R1', pct: '+' + CFG.r1Pct.toFixed(1) + '%', cls: 'll-gold' }});
        rawLabels.push({{ price: CFG.refPrice, title: 'REF', pct: '', cls: 'll-white' }});
        rawLabels.push({{ price: CFG.invPrice, title: 'INV', pct: '-' + CFG.riskPct.toFixed(1) + '%', cls: 'll-red' }});
        rawRightPills.push({{ price: CFG.r2Price, cls: 'rp-gold' }});
        rawRightPills.push({{ price: CFG.r1Price, cls: 'rp-gold' }});
        rawRightPills.push({{ price: CFG.refPrice, cls: 'rp-white' }});
        rawRightPills.push({{ price: CFG.invPrice, cls: 'rp-red' }});
      }} else if (CFG.variant === 'EARLY_R2') {{
        rawLabels.push({{ price: CFG.r2Price, title: 'R2', pct: '+' + CFG.r2Pct.toFixed(1) + '%', cls: 'll-emerald' }});
        rawLabels.push({{ price: CFG.r1Price, title: '✓ R1', pct: '+' + CFG.r1Pct.toFixed(1) + '%', cls: 'll-gold' }});
        rawLabels.push({{ price: CFG.refPrice, title: 'REF', pct: '', cls: 'll-white' }});
        rawLabels.push({{ price: CFG.invPrice, title: 'INV', pct: '-' + CFG.riskPct.toFixed(1) + '%', cls: 'll-red' }});
        rawRightPills.push({{ price: CFG.r2Price, cls: 'rp-emerald' }});
        rawRightPills.push({{ price: CFG.r1Price, cls: 'rp-gold' }});
        rawRightPills.push({{ price: CFG.refPrice, cls: 'rp-white' }});
        rawRightPills.push({{ price: CFG.invPrice, cls: 'rp-red' }});
      }} else {{
        rawLabels.push({{ price: CFG.r2Price, title: (CFG.highestLv >= 2 ? '✓ R2' : 'R2'), pct: '+' + CFG.r2Pct.toFixed(1) + '%', cls: 'll-gold' }});
        rawLabels.push({{ price: CFG.r1Price, title: (CFG.highestLv >= 1 ? '✓ R1' : 'R1'), pct: '+' + CFG.r1Pct.toFixed(1) + '%', cls: 'll-gold' }});
        rawLabels.push({{ price: CFG.refPrice, title: 'REF', pct: '', cls: 'll-white' }});
        rawLabels.push({{ price: CFG.invPrice, title: 'INV', pct: '-' + CFG.riskPct.toFixed(1) + '%', cls: 'll-red' }});
        rawRightPills.push({{ price: CFG.peakPrice, cls: 'rp-gold' }});
        rawRightPills.push({{ price: CFG.r2Price, cls: 'rp-gold' }});
        rawRightPills.push({{ price: CFG.r1Price, cls: 'rp-gold' }});
        rawRightPills.push({{ price: CFG.refPrice, cls: 'rp-white' }});
        rawRightPills.push({{ price: CFG.invPrice, cls: 'rp-red' }});
      }}

      const minY = CFG.hasTopLeftStatus ? 64 : 24;
      const relaxList = (arr, gapFn, hiBoundY) => {{
        for (let i = 0; i < arr.length; i++) {{
          arr[i].y = Math.max(minY, Math.min(hiBoundY, arr[i].y));
          if (i > 0) {{
            const g = gapFn(arr[i - 1], arr[i]);
            if (arr[i].y - arr[i - 1].y < g) arr[i].y = arr[i - 1].y + g;
          }}
        }}
        if (arr.length && arr[arr.length - 1].y > hiBoundY) {{
          arr[arr.length - 1].y = hiBoundY;
          for (let i = arr.length - 2; i >= 0; i--) {{
            const g = gapFn(arr[i], arr[i + 1]);
            if (arr[i + 1].y - arr[i].y < g) arr[i].y = Math.max(minY, arr[i + 1].y - g);
          }}
        }}
      }};

      const placedL = rawLabels
        .map((lb) => ({{ ...lb, y: candleSeries.priceToCoordinate(lb.price) }}))
        .filter((lb) => lb.y !== null && isFinite(lb.y))
        .sort((a, b) => a.y - b.y);
      relaxList(placedL, (a, b) => (a.pct ? 50 : 32) + (b.pct ? 8 : 4), maxY);

      placedL.forEach((lb) => {{
        const el = document.createElement('div');
        el.className = 'left-lvl ' + lb.cls;
        el.style.width = (railRight - 14) + 'px';
        el.style.top = Math.round(lb.y) + 'px';
        el.innerHTML =
          '<div class="left-lvl-title">' + lb.title + '</div>' +
          (lb.pct ? '<div class="left-lvl-pct">' + lb.pct + '</div>' : '');
        layer.appendChild(el);
      }});

      // 5) Custom Zero-Collision Rounded Right Y-Axis Price Pills (Feed-First XL mono type)
      const placedR = rawRightPills
        .map((rp) => ({{ ...rp, y: candleSeries.priceToCoordinate(rp.price), text: fmtPriceJs(rp.price) }}))
        .filter((rp) => rp.y !== null && isFinite(rp.y))
        .sort((a, b) => a.y - b.y);
      relaxList(placedR, () => 42, maxY + 6);

      placedR.forEach((rp) => {{
        const sh = document.createElement('div');
        sh.className = 'rp-shield';
        sh.style.left = (plotRight + 1) + 'px';
        sh.style.width = psW + 'px';
        sh.style.top = Math.round(rp.y) + 'px';
        layer.appendChild(sh);

        const el = document.createElement('div');
        el.className = 'rp-pill ' + rp.cls;
        el.style.left = (plotRight + 6) + 'px';
        el.style.width = Math.max(114, psW - 12) + 'px';
        el.style.top = Math.round(rp.y) + 'px';
        const fsz = rp.text.length >= 11 ? 15.5 : (rp.text.length >= 9 ? 17.5 : 20);
        el.style.fontSize = fsz + 'px';
        el.textContent = rp.text;
        layer.appendChild(el);
      }});

      // 6) Compact, proportional Golden SCAN REF box tightly anchored around detection price (never swallows R1/R2/PEAK)
      const sIdx = Math.max(0, Math.min(CFG.candles.length - 1, CFG.scanIdx));
      const tfUp = String(CFG.tf || '').toUpperCase();
      const is4H = tfUp.indexOf('4H') !== -1;
      const is1H = tfUp.indexOf('1H') !== -1;
      const boxBack = is4H ? 3 : (is1H ? 4 : (CFG.variant === 'RESISTANCE_MAP' ? 6 : 7));
      const bStart = Math.max(0, sIdx - boxBack);
      const bEnd = sIdx;
      const x1Raw = ts.timeToCoordinate(CFG.candles[bStart].time);
      const x2Raw = ts.timeToCoordinate(CFG.candles[bEnd].time);
      if (x1Raw !== null && x2Raw !== null) {{
        let bx2 = Math.min(plotRight - 10, x2Raw + 10);
        let bx1 = x1Raw - 8;
        const maxBoxW = is4H ? 116 : (is1H ? 128 : 148);
        const minBoxW = 78;
        if (bx2 - bx1 > maxBoxW) bx1 = bx2 - maxBoxW;
        if (bx2 - bx1 < minBoxW) bx1 = bx2 - minBoxW;
        bx1 = Math.max(railRight + 6, bx1);
        bx2 = Math.min(plotRight - 10, Math.max(bx1 + 64, bx2));

        let cLo = Infinity;
        let cHi = -Infinity;
        for (let j = bStart; j <= bEnd; j++) {{
          if (CFG.candles[j].low < cLo) cLo = CFG.candles[j].low;
          if (CFG.candles[j].high > cHi) cHi = CFG.candles[j].high;
        }}
        // Hard price-band guard around REF so historical spike wicks never inflate SCAN REF into R1/R2/PEAK!
        const r1Ceil = CFG.r1Price > CFG.refPrice
          ? (CFG.refPrice + (CFG.r1Price - CFG.refPrice) * 0.42)
          : (CFG.refPrice * 1.03);
        const invFloor = CFG.invPrice < CFG.refPrice
          ? (CFG.invPrice + (CFG.refPrice - CFG.invPrice) * 0.25)
          : (CFG.refPrice * 0.96);
        const topPrice = Math.min(Math.max(cHi, CFG.refPrice), r1Ceil);
        const botPrice = Math.max(Math.min(cLo, CFG.refPrice), invFloor);
        const yRefPx = candleSeries.priceToCoordinate(CFG.refPrice);
        let by1 = candleSeries.priceToCoordinate(topPrice);
        let by2 = candleSeries.priceToCoordinate(botPrice);
        if (by1 !== null && by2 !== null) {{
          by1 = Math.max(46, by1 - 8);
          by2 = Math.min(maxY - 6, by2 + 8);
          const maxBoxH = 86;
          const minBoxH = 44;
          if (by2 - by1 > maxBoxH) {{
            const anchorY = (yRefPx !== null && isFinite(yRefPx)) ? yRefPx : ((by1 + by2) / 2);
            by1 = Math.max(46, anchorY - maxBoxH * 0.50);
            by2 = Math.min(maxY - 6, by1 + maxBoxH);
          }} else if (by2 - by1 < minBoxH) {{
            const mid = (by1 + by2) / 2;
            by1 = Math.max(46, mid - minBoxH / 2);
            by2 = Math.min(maxY - 6, mid + minBoxH / 2);
          }}
          const box = document.createElement('div');
          box.className = 'scan-ref-box';
          box.style.left = Math.round(bx1) + 'px';
          box.style.top = Math.round(by1) + 'px';
          box.style.width = Math.round(bx2 - bx1) + 'px';
          box.style.height = Math.round(by2 - by1) + 'px';
          box.innerHTML = '<div class="scan-ref-box-lbl">SCAN REF</div>';
          layer.appendChild(box);
        }}
      }}

      // 6b) Bottom time axis: ONLY exact minute-precision scan detection timestamp pinned under detection candle
      const scanAnchorX = ts.timeToCoordinate(CFG.candles[sIdx].time);
      if (scanAnchorX !== null && isFinite(scanAnchorX) && CFG.scanTimeLabel) {{
        const tickX = Math.max(railRight + 16, Math.min(plotRight - 16, scanAnchorX));
        const pillX = Math.max(railRight + 128, Math.min(plotRight - 128, tickX));
        const tTick = document.createElement('div');
        tTick.className = 'scan-time-tick';
        tTick.style.left = Math.round(tickX) + 'px';
        layer.appendChild(tTick);

        const tPill = document.createElement('div');
        tPill.className = 'scan-time-pill';
        tPill.style.left = Math.round(pillX) + 'px';
        tPill.textContent = '▲ ' + CFG.scanTimeLabel;
        layer.appendChild(tPill);
      }}

      // 7) Glowing Beacon Node + SVG Leader Line + Glass Callout Card (EARLY_R2 / EARLY_PEAK)
      const svgNS = 'http://www.w3.org/2000/svg';
      const svg = document.createElementNS(svgNS, 'svg');
      svg.setAttribute('class', 'callout-svg');
      svg.setAttribute('width', String(W));
      svg.setAttribute('height', String(H));
      svg.innerHTML =
        '<defs>' +
        '<radialGradient id="glowEm"><stop offset="0%" stop-color="#ECFDF5" stop-opacity="1"/><stop offset="30%" stop-color="#2EE59D" stop-opacity="0.95"/><stop offset="68%" stop-color="#16C784" stop-opacity="0.36"/><stop offset="100%" stop-color="#16C784" stop-opacity="0"/></radialGradient>' +
        '<radialGradient id="glowGd"><stop offset="0%" stop-color="#FEFCE8" stop-opacity="1"/><stop offset="30%" stop-color="#FCD34D" stop-opacity="0.95"/><stop offset="66%" stop-color="#F5A623" stop-opacity="0.40"/><stop offset="100%" stop-color="#F5A623" stop-opacity="0"/></radialGradient>' +
        '</defs>';
      layer.appendChild(svg);

      const drawBeaconAndCallout = (tVal, pVal, mode) => {{
        const bx = ts.timeToCoordinate(tVal);
        const by = candleSeries.priceToCoordinate(pVal);
        if (bx === null || by === null) return;
        const cx = Math.max(railRight + 30, Math.min(plotRight - 14, bx));
        const cy = Math.max(26, Math.min(maxY - 20, by));

        const isGold = mode === 'gold';
        const halo = document.createElementNS(svgNS, 'circle');
        halo.setAttribute('cx', String(cx));
        halo.setAttribute('cy', String(cy));
        halo.setAttribute('r', isGold ? '21' : '19');
        halo.setAttribute('fill', isGold ? 'url(#glowGd)' : 'url(#glowEm)');
        svg.appendChild(halo);

        const core = document.createElementNS(svgNS, 'circle');
        core.setAttribute('cx', String(cx));
        core.setAttribute('cy', String(cy));
        core.setAttribute('r', '5.2');
        core.setAttribute('fill', isGold ? '#FEF08A' : '#A7F3D0');
        svg.appendChild(core);

        const card = document.createElement('div');
        card.className = 'callout-card ' + (isGold ? 'cc-gold' : 'cc-emerald');
        if (isGold) {{
          card.innerHTML =
            '<div class="cc-main">PEAK +' + CFG.peakPct.toFixed(1) + '%</div>' +
            '<div class="cc-sub">' + fmtPriceJs(CFG.peakPrice) + '</div>';
        }} else {{
          card.innerHTML = '<div class="cc-main">R2 +' + CFG.r2Pct.toFixed(1) + '%</div>';
        }}
        layer.appendChild(card);

        const cw = card.offsetWidth || (isGold ? 210 : 172);
        const ch = card.offsetHeight || (isGold ? 64 : 44);
        const placeLeft = cx > railRight + cw + 55;
        let lx = placeLeft ? (cx - cw - 38) : (cx + 38);
        lx = Math.max(railRight + 16, Math.min(plotRight - 12 - cw, lx));
        let ly = isGold ? (cy - ch * 0.48) : (cy + 24);
        ly = Math.max(18, Math.min(maxY - ch - 12, ly));
        card.style.left = Math.round(lx) + 'px';
        card.style.top = Math.round(ly) + 'px';

        const line = document.createElementNS(svgNS, 'line');
        const ax = placeLeft ? (lx + cw) : lx;
        const ay = isGold ? (ly + ch * 0.48) : (ly + 6);
        line.setAttribute('x1', String(cx));
        line.setAttribute('y1', String(cy));
        line.setAttribute('x2', String(ax));
        line.setAttribute('y2', String(ay));
        line.setAttribute('stroke', isGold ? '#F5A623' : '#2EE59D');
        line.setAttribute('stroke-width', '1.8');
        line.setAttribute('stroke-opacity', '0.92');
        svg.appendChild(line);
      }};

      if (CFG.variant === 'EARLY_R2' && CFG.r2HitTime) {{
        drawBeaconAndCallout(CFG.r2HitTime, CFG.r2Price, 'emerald');
      }} else if (CFG.variant === 'EARLY_PEAK' && CFG.peakTime) {{
        drawBeaconAndCallout(CFG.peakTime, CFG.peakPrice, 'gold');
      }}

      if (typeof chart.takeScreenshot === 'function') {{
        const snap = chart.takeScreenshot();
        if (snap && snap.width > 0 && snap.height > 0) {{
          try {{
            const ctx = snap.getContext('2d');
            if (ctx) {{
              const d = ctx.getImageData(0, 0, snap.width, snap.height).data;
              let painted = 0;
              for (let i = 0; i < d.length; i += 16) {{
                if (Math.abs(d[i] - 19) + Math.abs(d[i + 1] - 29) + Math.abs(d[i + 2] - 49) > 22) painted++;
              }}
              window.__CHART_PAINTED_SAMPLES = painted;
            }}
          }} catch (_e) {{}}
          // Keep live native HiDPI LightweightCharts DOM intact (do NOT overwrite with 1x snap canvas!)
        }}
      }}
    }} catch (e) {{
      window.__CARD_ERROR = String(e);
    }}
    window.__CARD_READY = true;
  }}));
}}

if (document.fonts && document.fonts.ready) {{
  document.fonts.ready.then(renderTerminalChart, renderTerminalChart);
}} else {{
  renderTerminalChart();
}}
</script>
</body>
</html>
"""
    visible = re.sub(r"<(script|style)\b[^>]*>.*?</\1>", " ", html_doc, flags=re.IGNORECASE | re.DOTALL)
    # 2-2: Exclude literal asset identifier elements (ticker/symbol/monogram) from compliance word checks
    visible = re.sub(r"<(div|span)\b[^>]*\bdata-asset-ident=\"1\"[^>]*>.*?</\1>", " ", visible, flags=re.IGNORECASE | re.DOTALL)
    visible = re.sub(r"<[^>]+>", " ", visible)
    assert_x_card_image_compliant(visible)
    return html_doc


def render_x_card_png(item: Dict[str, Any], out_png: str) -> str:
    """Render ultra-crisp 4K (3200x4000) native HiDPI sRGB lossless PNG using Playwright Chromium + LightweightCharts."""
    from playwright.sync_api import sync_playwright

    os.makedirs(os.path.dirname(os.path.abspath(out_png)), exist_ok=True)
    html_path = os.path.splitext(out_png)[0] + ".html"
    Path(html_path).write_text(build_x_card_html(item), encoding="utf-8")

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=["--no-sandbox", "--disable-setuid-sandbox", "--disable-dev-shm-usage", "--force-color-profile=srgb"],
        )
        try:
            page = browser.new_page(
                viewport={"width": CARD_WIDTH, "height": CARD_HEIGHT},
                device_scale_factor=CARD_SCALE_FACTOR,
            )
            page_errors: List[str] = []
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.goto(Path(html_path).resolve().as_uri(), wait_until="load")
            try:
                page.wait_for_function("() => window.__CARD_READY === true", timeout=8000)
            except Exception:
                page.wait_for_timeout(800)
            page.wait_for_timeout(150)
            card_err = page.evaluate("() => window.__CARD_ERROR || ''")
            painted_samples = int(page.evaluate("() => Number(window.__CHART_PAINTED_SAMPLES || 0)"))
            if page_errors or card_err:
                raise RuntimeError(f"4:5 card JS error ({item['symbol']}): page_errors={page_errors} card_err={card_err}")
            print(f"[render_x_card_runner] rendered {item['symbol']} ({item['variant']}): chart_painted_samples={painted_samples}")
            page.screenshot(path=out_png, full_page=False)
        finally:
            browser.close()
    return out_png


def _build_x_search_url(ticker: str, symbol: str) -> str:
    clean_t = str(ticker or "").strip().upper()
    clean_s = str(symbol or clean_t).strip().upper()
    if len(clean_t) <= 2 or clean_t.isdigit():
        q = f"from:bcs_scn {clean_s}"
    else:
        q = f"from:bcs_scn ${clean_t}"
    return f"https://x.com/search?q={urllib.parse.quote(q, safe='')}&f=live"


def build_operator_card_delivery_spec(item: Dict[str, Any]) -> Dict[str, Any]:
    """
    Build Operator (@an_roro_bot) delivery spec (Option 1):
      - Initial capture cards (RESISTANCE_MAP / EARLY_R2 / EARLY_PEAK):
        Single lossless 2400x3000 PNG Document with `[✍️ X 원문 작성]` button.
      - Milestone cards (MILESTONE_R2 / MILESTONE_PEAK):
        1st: Lossless 2400x3000 PNG Document with ZERO buttons (`reply_markup=None`).
        2nd: Immediately followed by the bundled R2/Closed operator text alert + 3 buttons
             so card & buttons never confuse the operator as separate posts!
    """
    post_text = build_x_card_post_text(item)
    intent_url = build_x_card_intent_url(post_text)
    is_milestone = item["variant"] in ("MILESTONE_R2", "MILESTONE_PEAK")

    highest_lv_spec = int(item.get("highest_lv") or 0)
    is_r3_spec = bool(item["variant"] in ("EARLY_R2", "MILESTONE_R2") and highest_lv_spec >= 3 and float(item["peak_pct"]) > float(item["r2"]["pct"]))
    r_disp_lv = highest_lv_spec if is_r3_spec else 2
    r_disp_pct = float(item["peak_pct"]) if is_r3_spec else float(item["r2"]["pct"])

    variant_ko = {
        "RESISTANCE_MAP": "신규 포착 (RESISTANCE MAP)",
        "EARLY_R2": (
            f"조기 R{r_disp_lv} 돌파 즉시 카드 (+{r_disp_pct:.1f}%)"
            if item.get("early_trigger")
            else f"조기 R{r_disp_lv} 도달 (+{r_disp_pct:.1f}%)"
        ),
        "EARLY_PEAK": (
            f"조기 전략종료 즉시 카드 (피크 +{item['peak_pct']:.1f}%)"
            if item.get("early_trigger")
            else f"조기 전략종료 (피크 +{item['peak_pct']:.1f}%)"
        ),
        "MILESTONE_R2": f"R{r_disp_lv} 도달 마일스톤 카드 (+{r_disp_pct:.1f}%)",
        "MILESTONE_PEAK": f"전략종료 마일스톤 카드 (피크 +{item['peak_pct']:.1f}%)",
    }.get(item["variant"], item["variant"])

    r1_note = (
        f" · (12h 내 R1 이미 도달 · 피크 +{item['peak_pct']:.1f}%)"
        if item.get("r1_already_touched")
        else ""
    )
    r1_detail_line = (
        f"\n📌 <i>12시간 내 이미 R1 돌파 이력(피크 +{item['peak_pct']:.1f}%) · 무료채널엔 포착+R1 답글 동시 발송됨</i>"
        if item.get("r1_already_touched")
        else ""
    )
    # P4 (1-5, 1-11, 1-9): Operator-only Telegram caption notes (cards ALWAYS stay Peak-Discovery enabled!)
    live_px_s = item.get("live_price")
    live_pct_s = item.get("live_pct")
    operator_state_note = ""
    if item["variant"] in ("EARLY_R2", "MILESTONE_R2") and live_px_s and live_pct_s is not None:
        if float(live_px_s) < float(item["r2"]["price"]) * 0.985:
            operator_state_note = (
                f"\n📌 <i>참고: R{r_disp_lv} 피크(+{item['peak_pct']:.1f}%) 달성 후 현재가 {float(live_pct_s):+.1f}% 조정 중</i>"
            )
    elif item["variant"] == "RESISTANCE_MAP" and live_pct_s is not None and float(live_pct_s) <= -3.5:
        operator_state_note = (
            f"\n⚠️ <i>12h 현재가 {float(live_pct_s):+.1f}% (무효화 -{item['risk_pct']:.1f}% 근접 · 게시 전 확인 권장)</i>"
        )

    if is_milestone:
        sub_note = f"실시간 스캐너 마일스톤 카드 (SCAN {html.escape(item['scan_utc'])})"
    elif item["variant"] in ("EARLY_R2", "EARLY_PEAK") and item.get("early_trigger"):
        sub_note = f"실시간 조기 돌파/마감 X 카드 · 무료채널 12h 유지 (SCAN {html.escape(item['scan_utc'])})"
    else:
        sub_note = f"실시간 스캐너 감지 알림 · 12시간 지연 공개 (SCAN {html.escape(item['scan_utc'])})"
    meta_header = (
        f"🃏 <b>${html.escape(item['ticker'])} ({html.escape(item['exchange'])})</b> · <b>{html.escape(variant_ko)}</b>{r1_note}\n"
        f"<i>{sub_note} · 무손실 4K {CARD_OUTPUT_WIDTH}×{CARD_OUTPUT_HEIGHT} PNG</i>{r1_detail_line}{operator_state_note}"
    )

    if is_milestone:
        fallback_kb = {
            "inline_keyboard": [
                [{"text": "✍️ X 원문 작성", "url": intent_url}],
                [{"text": "🔍 X(@bcs_scn) 내 포착글 검색", "url": _build_x_search_url(item["ticker"], item["symbol"])}],
            ]
        }
        bundled_txt = str(item.get("followup_alert_text") or "").strip()
        bundled_kb = item.get("followup_reply_markup") if isinstance(item.get("followup_reply_markup"), dict) else None
        followup_txt = bundled_txt or (
            f"📍 <b>${html.escape(item['symbol'])}</b> · <b>{html.escape(variant_ko)}</b>\n"
            f"<i>위 무손실 카드를 저장한 뒤 아래 버튼으로 X 인용·작성하세요.</i>"
        )
        return {
            "split": False,
            "photo_caption": meta_header,
            "reply_markup": None,  # ZERO buttons underneath milestone PNG card!
            "followup_text": followup_txt,
            "followup_reply_markup": bundled_kb or fallback_kb,
            "post_text": post_text,
            "intent_url": intent_url,
        }

    reply_markup = {"inline_keyboard": [[{"text": "✍️ X 원문 작성", "url": intent_url}]]}
    return {
        "split": False,
        "photo_caption": meta_header,
        "reply_markup": reply_markup,
        "followup_text": "",
        "followup_reply_markup": None,
        "post_text": post_text,
        "intent_url": intent_url,
    }


def _send_operator_photo(op_token: str, op_chat_id: str, png_path: str, caption: str, reply_markup: Optional[Dict[str, Any]] = None) -> bool:
    data: Dict[str, Any] = {
        "chat_id": str(op_chat_id),
        "caption": caption,
        "parse_mode": "HTML",
    }
    if reply_markup:
        data["reply_markup"] = json.dumps(reply_markup, ensure_ascii=False)
    with open(png_path, "rb") as fh:
        resp = requests.post(
            f"https://api.telegram.org/bot{op_token}/sendPhoto",
            data=data,
            files={"photo": (os.path.basename(png_path), fh, "image/png")},
            timeout=30,
        )
    if resp.status_code != 200:
        print(f"[render_x_card_runner] sendPhoto HTTP {resp.status_code}: {resp.text[:220]}")
        return False
    return True


def _extract_telegram_retry_after(resp: Any, default_wait: float) -> float:
    """3-7: Respect Telegram HTTP 429 parameters.retry_after (+1s buffer, capped at 60s)."""
    if getattr(resp, "status_code", 0) == 429:
        try:
            body = resp.json() or {}
            ra = to_float((body.get("parameters") or {}).get("retry_after"), 0.0)
            if ra > 0:
                return min(60.0, max(1.0, ra) + 1.0)
        except Exception:
            pass
    return default_wait


def _send_operator_document(
    op_token: str,
    op_chat_id: str,
    png_path: str,
    filename: str,
    caption: str,
    reply_markup: Optional[Dict[str, Any]] = None,
    max_attempts: int = 3,
) -> bool:
    """Send 100% uncompressed lossless 4K original PNG as a Telegram Document with transient-timeout & 429 retries."""
    data: Dict[str, Any] = {
        "chat_id": str(op_chat_id),
        "caption": caption,
        "parse_mode": "HTML",
    }
    if reply_markup:
        data["reply_markup"] = json.dumps(reply_markup, ensure_ascii=False)
    backoffs = (2.0, 5.0, 10.0)
    for attempt in range(1, max(1, int(max_attempts)) + 1):
        wait_sec = backoffs[min(attempt - 1, len(backoffs) - 1)]
        try:
            with open(png_path, "rb") as fh:
                resp = requests.post(
                    f"https://api.telegram.org/bot{op_token}/sendDocument",
                    data=data,
                    files={"document": (filename, fh, "image/png")},
                    timeout=(15, 75),
                )
            if resp.status_code == 200:
                return True
            print(f"[render_x_card_runner] sendDocument attempt {attempt} HTTP {resp.status_code}: {resp.text[:220]}")
            if resp.status_code < 500 and resp.status_code != 429:
                return False
            wait_sec = _extract_telegram_retry_after(resp, wait_sec)
        except (requests.exceptions.RequestException, TimeoutError, OSError) as exc:
            print(f"[render_x_card_runner] sendDocument attempt {attempt} error: {exc}")
        if attempt < max_attempts:
            time.sleep(wait_sec)
    return False


def _send_operator_message(
    op_token: str,
    op_chat_id: str,
    text: str,
    reply_markup: Optional[Dict[str, Any]] = None,
    max_attempts: int = 3,
) -> bool:
    payload: Dict[str, Any] = {
        "chat_id": str(op_chat_id),
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if reply_markup:
        payload["reply_markup"] = reply_markup
    backoffs = (2.0, 5.0, 10.0)
    for attempt in range(1, max(1, int(max_attempts)) + 1):
        wait_sec = backoffs[min(attempt - 1, len(backoffs) - 1)]
        try:
            resp = requests.post(
                f"https://api.telegram.org/bot{op_token}/sendMessage",
                json=payload,
                timeout=(10, 30),
            )
            if resp.status_code == 200:
                return True
            print(f"[render_x_card_runner] sendMessage attempt {attempt} HTTP {resp.status_code}: {resp.text[:220]}")
            if resp.status_code < 500 and resp.status_code != 429:
                return False
            wait_sec = _extract_telegram_retry_after(resp, wait_sec)
        except (requests.exceptions.RequestException, TimeoutError, OSError) as exc:
            print(f"[render_x_card_runner] sendMessage attempt {attempt} error: {exc}")
        if attempt < max_attempts:
            time.sleep(wait_sec)
    return False


def run_x_cards_from_payload(payload_path: str, *, dry_run_dir: str = "") -> Dict[str, Any]:
    os.environ["BCS_NO_EXCHANGE_API"] = "1"
    raw = json.loads(Path(payload_path).read_text(encoding="utf-8"))
    raw_items = list(raw.get("items") or [])
    if not raw_items:
        return {"ok": True, "rendered": 0, "sent": 0, "files": []}

    out_dir = dry_run_dir or TMP_X_CARDS_DIR
    os.makedirs(out_dir, exist_ok=True)
    op_token = str(os.getenv("OPERATOR_BOT_TOKEN") or "").strip()
    op_chat_id = str(os.getenv("OPERATOR_CHAT_ID") or "").strip()
    op_dm_enabled = str(os.getenv("OPERATOR_DM_ENABLED", "true") or "true").strip().lower() not in ("0", "false", "no", "off")

    rendered = 0
    sent = 0
    files: List[str] = []
    errors: List[str] = []
    allow_synth_run = bool(dry_run_dir) or str(os.getenv("BCS_OFFLINE_TEST") or "").strip() == "1"
    for idx, raw_it in enumerate(raw_items):
        sym_dbg = str((raw_it or {}).get("symbol") or f"item_{idx}") if isinstance(raw_it, dict) else f"item_{idx}"
        try:
            item = normalize_x_card_item(raw_it, fetch_icon=True, allow_synthetic=allow_synth_run)
            fname = f"{idx + 1:02d}_{item['symbol'].lower()}_{item['variant'].lower()}.png"
            png_path = os.path.join(out_dir, fname)
            render_x_card_png(item, png_path)
            rendered += 1
            files.append(png_path)

            if dry_run_dir:
                continue
            if op_dm_enabled and op_token and op_chat_id:
                if sent > 0:
                    time.sleep(1.2)
                spec = build_operator_card_delivery_spec(item)
                hd_fname = f"{item['symbol']}_{item['variant']}_{CARD_OUTPUT_WIDTH}x{CARD_OUTPUT_HEIGHT}_4K.png"
                if _send_operator_document(op_token, op_chat_id, png_path, hd_fname, spec["photo_caption"], spec["reply_markup"]):
                    sent += 1
                    if spec.get("followup_text"):
                        if not _send_operator_message(op_token, op_chat_id, spec["followup_text"], spec.get("followup_reply_markup")):
                            errors.append(f"{sym_dbg}:followup_send_failed")
                else:
                    errors.append(f"{sym_dbg}:telegram_send_failed")
                    # 3-3: Emergency fallback so deferred milestone R2/Closed text+buttons are never silently lost!
                    if spec.get("followup_text"):
                        fb_txt = f"⚠️ <b>[카드 PNG 전송 실패 — 아래 텍스트·버튼으로 우선 복구]</b>\n\n{spec['followup_text']}"
                        _send_operator_message(op_token, op_chat_id, fb_txt, spec.get("followup_reply_markup"))
        except Exception as item_exc:
            err_msg = f"{sym_dbg}:{str(item_exc)[:180]}"
            errors.append(err_msg)
            print(f"[render_x_card_runner] isolated item error ({err_msg})")

    # 3-1: Surface silent Actions render/send failures to Operator @an_roro_bot as a single concise line
    if errors and not dry_run_dir and op_dm_enabled and op_token and op_chat_id:
        try:
            err_summary = " | ".join(errors[:5])
            if len(errors) > 5:
                err_summary += f" (+{len(errors) - 5} more)"
            _send_operator_message(
                op_token,
                op_chat_id,
                f"⚠️ <b>X 카드 렌더/전송 일부 오류 ({len(errors)}건)</b>\n<code>{html.escape(err_summary)}</code>",
            )
        except Exception as alert_exc:
            print(f"[render_x_card_runner] operator error alert failed: {alert_exc}")

    return {"ok": rendered > 0 or not raw_items, "rendered": rendered, "sent": sent, "files": files, "errors": errors}


def main() -> None:
    parser = argparse.ArgumentParser(description="4:5 Premium X Card Renderer (1200x1500 PNG)")
    parser.add_argument("--payload", default="queue/x_card_payload.json")
    parser.add_argument("--dry-run-dir", default="", help="Render PNGs into this directory without sending Telegram messages")
    args = parser.parse_args()
    try:
        res = run_x_cards_from_payload(args.payload, dry_run_dir=args.dry_run_dir)
        print(f"[render_x_card_runner] done: {json.dumps(res, ensure_ascii=False)}")
    finally:
        if not args.dry_run_dir:
            shutil.rmtree(TMP_X_CARDS_DIR, ignore_errors=True)


if __name__ == "__main__":
    main()
