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


def assert_x_card_image_compliant(visible_text: str) -> str:
    txt = str(visible_text or "")
    for pat in FORBIDDEN_IMAGE_PATTERNS:
        if re.search(pat, txt, flags=re.IGNORECASE):
            raise ValueError(f"Forbidden wording detected inside 4:5 card image: {pat}")
    return txt


def assert_x_post_compliant(post_text: str) -> str:
    txt = str(post_text or "")
    for pat in FORBIDDEN_POST_PATTERNS:
        if re.search(pat, txt, flags=re.IGNORECASE):
            raise ValueError(f"Forbidden wording detected inside X post copy: {pat}")
    return txt


def _load_local_asset_text(rel_path: str) -> str:
    root = Path(__file__).resolve().parent
    p = root / rel_path
    if p.exists():
        return p.read_text(encoding="utf-8")
    return ""


def _load_bull_logo_data_uri() -> str:
    svg_txt = _load_local_asset_text(os.path.join("assets", "bull_logo.svg"))
    if not svg_txt:
        return ""
    b64 = base64.b64encode(svg_txt.encode("utf-8")).decode("ascii")
    return f"data:image/svg+xml;base64,{b64}"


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
            return trimmed[:2]
    return clean[:2]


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


def normalize_x_card_item(raw_item: Dict[str, Any], *, fetch_icon: bool = True) -> Dict[str, Any]:
    sym, ticker = _normalize_symbol_parts(str(raw_item.get("symbol") or "BTCUSDT"))
    exch = _normalize_exchange_display(str(raw_item.get("exchange") or "BINANCE"))
    market_type = str(raw_item.get("market_type") or "PERP").upper().strip() or "PERP"
    variant = str(raw_item.get("card_type") or raw_item.get("variant") or "RESISTANCE_MAP").upper().strip()
    if variant not in ("RESISTANCE_MAP", "EARLY_R2", "EARLY_PEAK"):
        variant = "RESISTANCE_MAP"

    det_ts = int(to_float(raw_item.get("detected_at"), int(time.time())))
    closed_ts = int(to_float(raw_item.get("closed_at") or raw_item.get("updated_at"), det_ts + 12 * 3600))
    lv_info = _resolve_levels(raw_item)
    ref_p = lv_info["ref_price"]
    sl_p = lv_info["sl_price"]
    levels = lv_info["levels"]
    r1, r2, r5 = levels[0], levels[1], levels[4]

    candles_15m = _normalize_candles(raw_item.get("candles_15m"))
    candles_1h = _normalize_candles(raw_item.get("candles_1h"))

    # Select timeframe: RESISTANCE_MAP uses 15M up to T0; EARLY_PEAK switches to 1H when span is long (> 10h)
    tf_label = "15M"
    chosen = candles_15m
    if variant == "RESISTANCE_MAP":
        pre = [c for c in candles_15m if c["time"] <= det_ts + 900]
        chosen = pre[-88:] if len(pre) >= 16 else candles_15m[-88:]
    elif variant == "EARLY_PEAK":
        span_sec = max(0, closed_ts - det_ts)
        if len(candles_1h) >= 24 and (span_sec >= 10 * 3600 or len(candles_15m) > 120):
            chosen = candles_1h[-84:]
            tf_label = "1H"
        else:
            chosen = candles_15m[-104:]
            tf_label = "15M"
    else:  # EARLY_R2
        if len(candles_15m) >= 20:
            chosen = candles_15m[-104:]
            tf_label = "15M"
        elif candles_1h:
            chosen = candles_1h[-84:]
            tf_label = "1H"

    # Synthetic safety fallback only if a test/payload omits candles entirely
    if len(chosen) < 6:
        step = 3600 if tf_label == "1H" else 900
        start_t = det_ts - 40 * step
        chosen = []
        px = ref_p * 0.96
        for i in range(44):
            t_i = start_t + i * step
            drift = (ref_p - px) * 0.08 if i < 40 else (r2["price"] - px) * 0.25 if variant != "RESISTANCE_MAP" else 0.0
            o_i = px
            c_i = max(ref_p * 0.5, px + drift)
            h_i = max(o_i, c_i) * 1.006
            l_i = min(o_i, c_i) * 0.994
            chosen.append({"time": t_i, "open": o_i, "high": h_i, "low": l_i, "close": c_i, "volume": 1000.0 + i * 35.0})
            px = c_i

    peak_px = to_float(raw_item.get("peak_price_7d"), max((c["high"] for c in chosen), default=ref_p))
    if peak_px <= 0:
        peak_px = ref_p
    peak_pct = max(0.0, to_float(raw_item.get("peak_pct_7d"), ((peak_px - ref_p) / ref_p) * 100.0))
    if variant == "EARLY_PEAK":
        peak_pct = max(peak_pct, r1["pct"])
        peak_px = max(peak_px, ref_p * (1.0 + peak_pct / 100.0))

    highest_lv = int(max(0, to_float(raw_item.get("highest_level_crossed") or raw_item.get("highest_level_reached"), 0)))
    if highest_lv == 0:
        for i_lv, lv in enumerate(levels, start=1):
            if peak_px >= lv["price"]:
                highest_lv = i_lv
    if variant == "EARLY_R2" and highest_lv < 2:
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

    return {
        "signal_id": str(raw_item.get("signal_id") or f"{sym}_{det_ts}"),
        "symbol": sym,
        "ticker": ticker,
        "monogram": _monogram_label(ticker),
        "exchange": exch,
        "market_type": market_type,
        "tf_label": tf_label,
        "variant": variant,
        "detected_at": det_ts,
        "scan_utc": _fmt_scan_utc(det_ts),
        "ref_price": ref_p,
        "sl_price": sl_p,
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

    if variant == "EARLY_R2":
        post = (
            f"${ticker} ({sym}) — Real-Time Scanner Alert · 12h Delayed Release\n"
            f"Already cleared R2 (+{r2['pct']:.1f}%) before our 12h delayed X release.\n\n"
            f"Scan Ref: {ref_s} → R2: {r2_s} | Invalidation: {inv_s}\n\n"
            "Missed this move? No worries—full R3–R5 Live Dashboard & real-time access guide are in our free Telegram (@bcs_scn bio).\n"
            "Be sure to check our upcoming YouTube peak recap video for the exact scanner detection criteria. NFA."
        )
    elif variant == "EARLY_PEAK":
        post = (
            f"${ticker} ({sym}) — Real-Time Scanner Alert · 12h Delayed Release\n"
            f"Closed at Peak +{item['peak_pct']:.1f}% before our 12h delayed X release.\n\n"
            f"Scan Ref: {ref_s} → Peak: {peak_s} ({item['max_r_cleared']}) | Initial Invalidation: {inv_s}\n\n"
            "Missed this move? No worries—full 12h delayed archive & real-time access guide are in our free Telegram (@bcs_scn bio).\n"
            "Be sure to check our upcoming YouTube peak recap video for the exact scanner detection criteria. NFA."
        )
    else:
        post = (
            f"${ticker} ({sym}) — Real-Time Scanner Alert · 12h Delayed Release\n\n"
            f"• Scan Reference: {ref_s} (alerted live 12h earlier)\n"
            f"• Invalidation: {inv_s} ({sl_str})\n\n"
            "[Mapped Resistance Zones]\n"
            f"• R1: {r1_s} (+{r1['pct']:.1f}% · {r1['r_mult']:.1f}R) — Near-term resistance\n"
            f"• R2: {r2_s} (+{r2['pct']:.1f}% · {r2['r_mult']:.1f}R) — Key mid-range supply & breakout pivot\n"
            f"• R3–R5 Extended Map (up to +{r5['pct']:.1f}%): Bull Engine Live Dashboard (real-time access guide in our free Telegram)\n\n"
            "Be sure to check our upcoming YouTube peak recap video for the exact scanner detection criteria.\n"
            "Full 12h delayed feed & daily market briefings → @bcs_scn bio.\n\n"
            "Scanner data output simulation only. Not financial advice (NFA)."
        )

    post = _shrink_x_post_to_intent_limit(post, ticker, sym, ref_s, inv_s)
    return assert_x_post_compliant(post)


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
    variant = item["variant"]
    scan_utc = item["scan_utc"]
    ref_p = item["ref_price"]
    sl_p = item["sl_price"]
    r1, r2, r5 = item["r1"], item["r2"], item["r5"]
    peak_p = item["peak_price"]
    peak_pct = item["peak_pct"]
    dec = item["decimals"]

    candles = item["candles"]
    closes = [c["close"] for c in candles]
    emas = _compute_ema(closes, period=20)
    last_bar = candles[-1]
    last_ema = emas[-1] if emas else last_bar["close"]

    # Determine key bar timestamps for markers/callouts
    det_ts = item["detected_at"]
    scan_idx = 0
    best_dist = 10**18
    for idx_c, c in enumerate(candles):
        d = abs(c["time"] - det_ts)
        if d < best_dist:
            best_dist = d
            scan_idx = idx_c
    if variant == "RESISTANCE_MAP":
        scan_idx = len(candles) - 1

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

    # Status pill, brand strip right metric, bento cards, CTA
    if variant == "EARLY_R2":
        pill_cls = "pill-emerald"
        pill_txt = "R2 RESISTANCE REACHED"
        brand_right_cls = "br-emerald"
        brand_right_txt = f"+{r2['pct']:.1f}% R2 REACHED"
        bento_cards = [
            ("MILESTONE", "R2 Reached", f"+{r2['pct']:.1f}% · {r2['r_mult']:.1f}R Cleared", "bcard-emerald", "val-emerald"),
            ("SCAN REFERENCE", _fmt_price_adaptive(ref_p), f"R2: {_fmt_price_adaptive(r2['price'])}", "", "val-white"),
            ("INVALIDATION", _fmt_price_adaptive(sl_p), f"Intact · -{item['risk_pct']:.1f}% Floor", "", "val-red"),
            ("EXTENDED MAP", "R3–R5 Tracking", f"Up to +{r5['pct']:.1f}% Live", "", "val-gold"),
        ]
        cta_html = (
            f'<span>R3–R5 Extended Map (+{r5["pct"]:.1f}%)</span>'
            f'<span class="cta-arrow">→</span>'
            f'<span class="cta-em">Bull Engine Live Dashboard · @bcs_scn bio</span>'
        )
    elif variant == "EARLY_PEAK":
        pill_cls = "pill-gold"
        pill_txt = "STRATEGY CLOSED · PEAK"
        brand_right_cls = "br-gold"
        brand_right_txt = f"+{peak_pct:.1f}% PEAK MOVE"
        bento_cards = [
            ("FINAL STATUS", f"Closed · {item['max_r_cleared']}", f"Hold: {item['hold_time']}", "bcard-gold", "val-gold"),
            ("PEAK MOVE", f"+{peak_pct:.1f}%", f"{_fmt_price_adaptive(ref_p)} → {_fmt_price_adaptive(peak_p)}", "", "val-emerald"),
            ("INVALIDATION", _fmt_price_adaptive(sl_p), f"Logged (-{item['risk_pct']:.1f}% Floor)", "", "val-red"),
            ("RANGE RATIO", f"{item['range_ratio']:.1f}×", "Move / Invalidation Floor", "", "val-white"),
        ]
        cta_html = (
            '<span>100% Resistance &amp; Invalidation Logged</span>'
            '<span class="cta-dot">·</span>'
            '<span class="cta-em">@bcs_scn bio</span>'
        )
    else:
        pill_cls = "pill-gold"
        pill_txt = "RESISTANCE MAP"
        brand_right_cls = "br-subtle"
        brand_right_txt = "LIVE RESISTANCE LOG"
        bento_cards = [
            ("SCAN REFERENCE", _fmt_price_adaptive(ref_p), "Locked at Scan UTC", "", "val-white"),
            ("INVALIDATION", _fmt_price_adaptive(sl_p), f"-{item['risk_pct']:.1f}% Hard Floor", "", "val-red"),
            ("R1 RESISTANCE", _fmt_price_adaptive(r1["price"]), f"+{r1['pct']:.1f}% · {r1['r_mult']:.1f}R", "", "val-emerald"),
            ("R2 RESISTANCE", _fmt_price_adaptive(r2["price"]), f"+{r2['pct']:.1f}% · {r2['r_mult']:.1f}R", "bcard-gold", "val-gold"),
        ]
        cta_html = (
            f'<span>R3–R5 Extended Map (+{r5["pct"]:.1f}%)</span>'
            f'<span class="cta-arrow">→</span>'
            f'<span class="cta-em">Bull Engine Live Dashboard · @bcs_scn bio</span>'
        )

    bento_html = "".join(
        f'<div class="bcard {cls_extra}">'
        f'<div class="blbl">{html.escape(lbl)}</div>'
        f'<div class="bval {val_cls}">{html.escape(val)}</div>'
        f'<div class="bsub">{html.escape(sub)}</div>'
        f"</div>"
        for lbl, val, sub, cls_extra, val_cls in bento_cards
    )

    if item["icon_b64"]:
        coin_icon_html = (
            f'<div class="coin-icon-wrap">'
            f'<img src="{item["icon_b64"]}" alt="{html.escape(ticker)}" class="coin-icon-img"/>'
            f"</div>"
        )
    else:
        mono = html.escape(item["monogram"])
        mono_sz = "26px" if len(item["monogram"]) <= 2 else ("22px" if len(item["monogram"]) == 3 else "18px")
        coin_icon_html = (
            f'<div class="coin-icon-wrap coin-monogram" style="font-size:{mono_sz}">{mono}</div>'
        )

    bull_uri = _load_bull_logo_data_uri()
    bull_img_html = (
        f'<img src="{bull_uri}" alt="BULL SCANNER" class="bull-logo"/>'
        if bull_uri
        else '<div class="bull-logo bull-mono">B</div>'
    )

    # Whitespace padding bars on right so lines & pills breathe cleanly
    step_sec = (candles[-1]["time"] - candles[-2]["time"]) if len(candles) >= 2 else (3600 if tf == "1H" else 900)
    step_sec = max(60, int(step_sec))
    right_pad = 14 if variant == "RESISTANCE_MAP" else 10
    ws_tail = [{"time": int(candles[-1]["time"] + step_sec * i)} for i in range(1, right_pad + 1)]

    # Tight Y-axis bounds (exclude R3-R5 so candles NEVER squash!)
    lo_bound = min(sl_p, min(c["low"] for c in candles))
    hi_candidates = [r2["price"], max(c["high"] for c in candles)]
    if variant == "EARLY_PEAK":
        hi_candidates.append(peak_p)
    hi_bound = max(hi_candidates)
    span_y = max(hi_bound - lo_bound, ref_p * 0.04, 1e-12)
    y_min = max(1e-12, lo_bound - span_y * 0.08)
    y_max = hi_bound + span_y * 0.09

    chart_cfg = {
        "variant": variant,
        "decimals": dec,
        "candles": [{"time": c["time"], "open": c["open"], "high": c["high"], "low": c["low"], "close": c["close"]} for c in candles],
        "volume": [
            {
                "time": c["time"],
                "value": c["volume"],
                "color": "rgba(16,185,129,0.34)" if c["close"] >= c["open"] else "rgba(239,68,68,0.34)",
            }
            for c in candles
        ],
        "ema20": [{"time": candles[i]["time"], "value": emas[i]} for i in range(len(candles))],
        "wsTail": ws_tail,
        "yMin": y_min,
        "yMax": y_max,
        "refPrice": ref_p,
        "invPrice": sl_p,
        "r1Price": r1["price"],
        "r2Price": r2["price"],
        "r1Pct": r1["pct"],
        "r2Pct": r2["pct"],
        "peakPrice": peak_p,
        "peakPct": peak_pct,
        "scanTime": candles[scan_idx]["time"],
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
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  html, body {{
    width: {CARD_WIDTH}px;
    height: {CARD_HEIGHT}px;
    background: #06080D;
    color: #F8FAFC;
    font-family: 'Inter', 'Noto Sans', -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
    overflow: hidden;
    -webkit-font-smoothing: antialiased;
  }}
  .canvas {{
    width: 1200px;
    height: 1500px;
    padding: 28px 34px 22px 34px;
    display: flex;
    flex-direction: column;
    gap: 16px;
    background: radial-gradient(circle at 82% 8%, rgba(245,166,35,0.08), transparent 40%), #06080D;
  }}
  /* 1. Top Header (~8% = 112px) */
  .header {{
    height: 98px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 0 4px;
    flex-shrink: 0;
  }}
  .h-left {{
    display: flex;
    align-items: center;
    gap: 18px;
    min-width: 0;
  }}
  .coin-icon-wrap {{
    width: 66px;
    height: 66px;
    border-radius: 50%;
    overflow: hidden;
    border: 2.5px solid #F5A623;
    background: #0B0F17;
    display: flex;
    align-items: center;
    justify-content: center;
    flex-shrink: 0;
    box-shadow: 0 0 18px rgba(245,166,35,0.22);
  }}
  .coin-icon-img {{
    width: 100%;
    height: 100%;
    object-fit: cover;
  }}
  .coin-monogram {{
    font-weight: 900;
    color: #F5A623;
    letter-spacing: 0.5px;
    background: radial-gradient(circle at 30% 25%, #1A2233, #070A10);
  }}
  .ticker-block {{
    display: flex;
    flex-direction: column;
    gap: 4px;
  }}
  .ticker-main {{
    font-size: 40px;
    font-weight: 900;
    letter-spacing: -0.6px;
    line-height: 1.05;
    color: #FFFFFF;
  }}
  .ticker-sub {{
    font-size: 17px;
    font-weight: 700;
    letter-spacing: 0.7px;
    color: #94A3B8;
  }}
  .status-pill {{
    padding: 12px 24px;
    border-radius: 999px;
    font-size: 17px;
    font-weight: 900;
    letter-spacing: 1px;
    text-transform: uppercase;
    white-space: nowrap;
  }}
  .pill-gold {{
    background: rgba(245,166,35,0.14);
    border: 2px solid #F5A623;
    color: #FCD34D;
    box-shadow: 0 0 20px rgba(245,166,35,0.18);
  }}
  .pill-emerald {{
    background: rgba(16,185,129,0.15);
    border: 2px solid #10B981;
    color: #34D399;
    box-shadow: 0 0 20px rgba(16,185,129,0.20);
  }}

  /* 2. Expanded Dark Terminal Chart (~60% = 890px) */
  .chart-panel {{
    flex: 1;
    min-height: 850px;
    background: #0B0F17;
    border: 1.5px solid #1E2636;
    border-radius: 20px;
    display: flex;
    flex-direction: column;
    overflow: hidden;
    position: relative;
  }}
  .chart-topbar {{
    height: 50px;
    padding: 0 20px;
    border-bottom: 1px solid #1E2636;
    background: #0D121C;
    display: flex;
    align-items: center;
    justify-content: space-between;
    font-family: 'JetBrains Mono', 'DejaVu Sans Mono', monospace;
    font-size: 14px;
    font-weight: 700;
    flex-shrink: 0;
  }}
  .tb-left {{
    display: flex;
    align-items: center;
    gap: 14px;
    color: #CBD5E1;
  }}
  .tb-sym {{ color: #F8FAFC; font-weight: 800; }}
  .tb-ohlc span {{ color: #64748B; margin-right: 3px; }}
  .tb-ohlc b {{ color: #E2E8F0; margin-right: 9px; font-weight: 700; }}
  .tb-ema {{ color: #F5A623; }}
  .tb-scan {{
    color: #FCD34D;
    background: rgba(245,166,35,0.12);
    border: 1px solid rgba(245,166,35,0.38);
    padding: 5px 12px;
    border-radius: 8px;
    font-size: 13.5px;
    letter-spacing: 0.4px;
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
  }}
  .callout-badge {{
    position: absolute;
    transform: translate(-50%, -125%);
    padding: 7px 14px;
    border-radius: 10px;
    font-family: 'JetBrains Mono', monospace;
    font-size: 15px;
    font-weight: 900;
    white-space: nowrap;
    letter-spacing: 0.3px;
  }}
  .cb-emerald {{
    background: rgba(6, 78, 59, 0.94);
    border: 2px solid #10B981;
    color: #6EE7B7;
    box-shadow: 0 4px 18px rgba(16,185,129,0.35);
  }}
  .cb-gold {{
    background: rgba(69, 26, 3, 0.94);
    border: 2px solid #F5A623;
    color: #FDE047;
    box-shadow: 0 4px 18px rgba(245,166,35,0.38);
  }}
  .cb-ref {{
    transform: translate(-50%, 36%);
    background: rgba(15, 23, 42, 0.92);
    border: 1.5px solid #94A3B8;
    color: #F8FAFC;
    font-size: 13px;
    padding: 4px 10px;
  }}

  /* 3. Middle Brand Profile Bar */
  .brand-bar {{
    height: 70px;
    background: #111622;
    border: 1.5px solid #1E2636;
    border-radius: 16px;
    padding: 0 22px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    flex-shrink: 0;
  }}
  .brand-left {{
    display: flex;
    align-items: center;
    gap: 14px;
  }}
  .bull-logo {{
    width: 46px;
    height: 46px;
    border-radius: 50%;
    flex-shrink: 0;
  }}
  .bull-mono {{
    background: #0B0F17;
    border: 2px solid #F5A623;
    color: #F5A623;
    font-weight: 900;
    font-size: 22px;
    display: flex;
    align-items: center;
    justify-content: center;
  }}
  .brand-name {{
    font-size: 20px;
    font-weight: 900;
    letter-spacing: 0.9px;
    color: #F8FAFC;
  }}
  .brand-handle {{
    font-size: 15px;
    font-weight: 700;
    color: #F5A623;
    margin-left: 8px;
  }}
  .brand-right {{
    font-size: 20px;
    font-weight: 900;
    letter-spacing: 0.6px;
  }}
  .br-subtle {{
    color: #CBD5E1;
    font-size: 16px;
    background: rgba(30,38,54,0.75);
    border: 1px solid #2A3548;
    padding: 7px 16px;
    border-radius: 10px;
  }}
  .br-emerald {{ color: #10B981; }}
  .br-gold {{ color: #F5A623; }}

  /* 4. Bottom Slim 2x2 Bento Grid (~16% = 236px) */
  .bento-grid {{
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 14px;
    flex-shrink: 0;
  }}
  .bcard {{
    background: #111622;
    border: 1.5px solid #1E2636;
    border-radius: 16px;
    padding: 15px 22px;
    display: flex;
    flex-direction: column;
    gap: 4px;
  }}
  .bcard-gold {{
    border: 2px solid #F5A623;
    background: linear-gradient(135deg, rgba(245,166,35,0.10), #111622 65%);
    box-shadow: 0 0 18px rgba(245,166,35,0.12);
  }}
  .bcard-emerald {{
    border: 2px solid #10B981;
    background: linear-gradient(135deg, rgba(16,185,129,0.11), #111622 65%);
  }}
  .blbl {{
    font-size: 13.5px;
    font-weight: 800;
    letter-spacing: 1px;
    color: #94A3B8;
    text-transform: uppercase;
  }}
  .bval {{
    font-family: 'JetBrains Mono', 'DejaVu Sans Mono', monospace;
    font-size: 30px;
    font-weight: 900;
    line-height: 1.12;
  }}
  .val-white {{ color: #F8FAFC; }}
  .val-gold {{ color: #FCD34D; }}
  .val-emerald {{ color: #34D399; }}
  .val-red {{ color: #F87171; }}
  .bsub {{
    font-size: 15px;
    font-weight: 700;
    color: #94A3B8;
  }}

  /* 5. Bottom Slim CTA + Micro Footer */
  .footer-wrap {{
    display: flex;
    flex-direction: column;
    gap: 8px;
    flex-shrink: 0;
  }}
  .cta-bar {{
    background: #111622;
    border: 1.5px solid #263248;
    border-radius: 13px;
    padding: 12px 20px;
    display: flex;
    align-items: center;
    justify-content: center;
    gap: 10px;
    font-size: 16.5px;
    font-weight: 800;
    color: #E2E8F0;
  }}
  .cta-arrow, .cta-dot {{ color: #F5A623; font-weight: 900; }}
  .cta-em {{ color: #FCD34D; }}
  .micro-footer {{
    text-align: center;
    font-size: 13px;
    font-weight: 600;
    color: #64748B;
    letter-spacing: 0.3px;
  }}
</style>
</head>
<body>
<div class="canvas">
  <div class="header">
    <div class="h-left">
      {coin_icon_html}
      <div class="ticker-block">
        <div class="ticker-main">${html.escape(ticker)}</div>
        <div class="ticker-sub">{html.escape(sym)} · {html.escape(exch)} {html.escape(mtype)} · {html.escape(tf)}</div>
      </div>
    </div>
    <div class="status-pill {pill_cls}">{html.escape(pill_txt)}</div>
  </div>

  <div class="chart-panel">
    <div class="chart-topbar">
      <div class="tb-left">
        <span class="tb-sym">{html.escape(sym)} · {html.escape(tf)} · UTC</span>
        <span class="tb-ohlc">
          <span>O</span><b>{_fmt_price_adaptive(last_bar['open'])}</b>
          <span>H</span><b>{_fmt_price_adaptive(last_bar['high'])}</b>
          <span>L</span><b>{_fmt_price_adaptive(last_bar['low'])}</b>
          <span>C</span><b>{_fmt_price_adaptive(last_bar['close'])}</b>
        </span>
        <span class="tb-ema">EMA 20 {_fmt_price_adaptive(last_ema)}</span>
      </div>
      <div class="tb-scan">SCAN: {html.escape(scan_utc)}</div>
    </div>
    <div id="chart-stage">
      <div id="chart-el"></div>
      <div id="callout-layer"></div>
    </div>
  </div>

  <div class="brand-bar">
    <div class="brand-left">
      {bull_img_html}
      <div>
        <span class="brand-name">BULL SCANNER</span>
        <span class="brand-handle">@bcs_scn</span>
      </div>
    </div>
    <div class="brand-right {brand_right_cls}">{html.escape(brand_right_txt)}</div>
  </div>

  <div class="bento-grid">
    {bento_html}
  </div>

  <div class="footer-wrap">
    <div class="cta-bar">{cta_html}</div>
    <div class="micro-footer">Scanner data output simulation only · Not financial advice (NFA)</div>
  </div>
</div>

<script>
const CFG = {cfg_json};
(function renderTerminalChart() {{
  const chartEl = document.getElementById('chart-el');
  const layer = document.getElementById('callout-layer');
  if (typeof LightweightCharts === 'undefined' || !chartEl) {{
    window.__CARD_ERROR = 'LightweightCharts missing';
    window.__CARD_READY = true;
    return;
  }}
  const W = chartEl.clientWidth || 1129;
  const H = chartEl.clientHeight || 800;
  const chart = LightweightCharts.createChart(chartEl, {{
    width: W,
    height: H,
    layout: {{
      background: {{ color: '#0B0F17' }},
      textColor: '#94A3B8',
      fontFamily: "'DejaVu Sans Mono', 'JetBrains Mono', monospace",
      fontSize: 13,
      attributionLogo: false,
    }},
    grid: {{
      vertLines: {{ color: 'rgba(30, 38, 54, 0.65)' }},
      horzLines: {{ color: 'rgba(30, 38, 54, 0.65)' }},
    }},
    rightPriceScale: {{
      borderColor: '#1E2636',
      autoScale: true,
      entireTextOnly: true,
      ticksVisible: true,
      minimumWidth: 104,
      scaleMargins: {{ top: 0.08, bottom: 0.20 }},
    }},
    timeScale: {{
      borderColor: '#1E2636',
      timeVisible: true,
      secondsVisible: false,
      rightOffset: 2,
      barSpacing: CFG.variant === 'RESISTANCE_MAP' ? 11 : 10,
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

  // Invisible bound series so R2/PEAK and INVALIDATION are always framed cleanly without squashing candles
  const boundSeries = chart.addLineSeries({{
    color: 'rgba(0,0,0,0)',
    lineWidth: 1,
    priceLineVisible: false,
    lastValueVisible: false,
    crosshairMarkerVisible: false,
    priceFormat: priceFmt,
  }});
  const firstT = CFG.candles[0].time;
  const lastT = CFG.wsTail.length ? CFG.wsTail[CFG.wsTail.length - 1].time : CFG.candles[CFG.candles.length - 1].time;
  boundSeries.setData([
    {{ time: firstT, value: CFG.yMin }},
    {{ time: lastT, value: CFG.yMax }},
  ]);

  const volSeries = chart.addHistogramSeries({{
    priceFormat: {{ type: 'volume' }},
    priceScaleId: 'vol',
    lastValueVisible: false,
    priceLineVisible: false,
  }});
  chart.priceScale('vol').applyOptions({{
    scaleMargins: {{ top: 0.80, bottom: 0.0 }},
    borderVisible: false,
  }});
  volSeries.setData(CFG.volume);

  const candleSeries = chart.addCandlestickSeries({{
    upColor: '#10B981',
    downColor: '#EF4444',
    borderUpColor: '#10B981',
    borderDownColor: '#EF4444',
    wickUpColor: '#10B981',
    wickDownColor: '#EF4444',
    priceFormat: priceFmt,
    lastValueVisible: false,
    priceLineVisible: false,
  }});
  candleSeries.setData(CFG.candles.concat(CFG.wsTail));

  const emaSeries = chart.addLineSeries({{
    color: '#F5A623',
    lineWidth: 2,
    priceLineVisible: false,
    lastValueVisible: false,
    crosshairMarkerVisible: false,
    priceFormat: priceFmt,
  }});
  emaSeries.setData(CFG.ema20);

  // Horizontal Reference & Resistance Lines with Right-Axis Colored Pills (integer lineWidth per v4.2 spec)
  candleSeries.createPriceLine({{
    price: CFG.refPrice,
    color: '#E2E8F0',
    lineWidth: 2,
    lineStyle: 2,
    axisLabelVisible: true,
    axisLabelColor: '#334155',
    axisLabelTextColor: '#FFFFFF',
    title: 'SCAN REF',
  }});
  candleSeries.createPriceLine({{
    price: CFG.invPrice,
    color: '#EF4444',
    lineWidth: 2,
    lineStyle: 2,
    axisLabelVisible: true,
    axisLabelColor: '#DC2626',
    axisLabelTextColor: '#FFFFFF',
    title: 'INVALIDATION',
  }});

  if (CFG.variant === 'RESISTANCE_MAP') {{
    candleSeries.createPriceLine({{
      price: CFG.r1Price,
      color: '#F5A623',
      lineWidth: 2,
      lineStyle: 2,
      axisLabelVisible: true,
      axisLabelColor: '#B45309',
      axisLabelTextColor: '#FFFFFF',
      title: 'R1 (+' + CFG.r1Pct.toFixed(1) + '%)',
    }});
    candleSeries.createPriceLine({{
      price: CFG.r2Price,
      color: '#FBBF24',
      lineWidth: 2,
      lineStyle: 2,
      axisLabelVisible: true,
      axisLabelColor: '#F5A623',
      axisLabelTextColor: '#06080D',
      title: 'R2 (+' + CFG.r2Pct.toFixed(1) + '%)',
    }});
  }} else if (CFG.variant === 'EARLY_R2') {{
    candleSeries.createPriceLine({{
      price: CFG.r1Price,
      color: 'rgba(16,185,129,0.80)',
      lineWidth: 2,
      lineStyle: 2,
      axisLabelVisible: true,
      axisLabelColor: '#065F46',
      axisLabelTextColor: '#A7F3D0',
      title: '✓ R1',
    }});
    candleSeries.createPriceLine({{
      price: CFG.r2Price,
      color: '#10B981',
      lineWidth: 2,
      lineStyle: 0,
      axisLabelVisible: true,
      axisLabelColor: '#10B981',
      axisLabelTextColor: '#06080D',
      title: 'R2 HIT +' + CFG.r2Pct.toFixed(1) + '%',
    }});
  }} else {{
    candleSeries.createPriceLine({{
      price: CFG.r1Price,
      color: 'rgba(16,185,129,0.65)',
      lineWidth: 1,
      lineStyle: 2,
      axisLabelVisible: true,
      axisLabelColor: '#065F46',
      axisLabelTextColor: '#A7F3D0',
      title: '✓ R1',
    }});
    candleSeries.createPriceLine({{
      price: CFG.r2Price,
      color: 'rgba(16,185,129,0.80)',
      lineWidth: 2,
      lineStyle: 2,
      axisLabelVisible: true,
      axisLabelColor: '#047857',
      axisLabelTextColor: '#D1FAE5',
      title: '✓ R2',
    }});
    candleSeries.createPriceLine({{
      price: CFG.peakPrice,
      color: '#F5A623',
      lineWidth: 2,
      lineStyle: 0,
      axisLabelVisible: true,
      axisLabelColor: '#F5A623',
      axisLabelTextColor: '#06080D',
      title: 'PEAK +' + CFG.peakPct.toFixed(1) + '%',
    }});
  }}

  // Chart Bar Markers (integer sizes)
  const markers = [{{
    time: CFG.scanTime,
    position: 'belowBar',
    color: '#E2E8F0',
    shape: 'arrowUp',
    text: 'SCAN REF',
    size: 2,
  }}];
  if (CFG.variant === 'EARLY_R2') {{
    if (CFG.r1HitTime && CFG.r1HitTime !== CFG.r2HitTime) {{
      markers.push({{ time: CFG.r1HitTime, position: 'aboveBar', color: '#34D399', shape: 'circle', text: '✓ R1', size: 1 }});
    }}
    if (CFG.r2HitTime) {{
      markers.push({{ time: CFG.r2HitTime, position: 'aboveBar', color: '#10B981', shape: 'circle', text: '', size: 2 }});
    }}
  }} else if (CFG.variant === 'EARLY_PEAK') {{
    if (CFG.r1HitTime && CFG.r1HitTime !== CFG.peakTime) {{
      markers.push({{ time: CFG.r1HitTime, position: 'aboveBar', color: '#34D399', shape: 'circle', text: '✓ R1', size: 1 }});
    }}
    if (CFG.r2HitTime && CFG.r2HitTime !== CFG.peakTime && CFG.r2HitTime !== CFG.r1HitTime) {{
      markers.push({{ time: CFG.r2HitTime, position: 'aboveBar', color: '#10B981', shape: 'circle', text: '✓ R2', size: 1 }});
    }}
    if (CFG.peakTime) {{
      markers.push({{ time: CFG.peakTime, position: 'aboveBar', color: '#F5A623', shape: 'circle', text: '', size: 2 }});
    }}
  }}
  markers.sort((a, b) => a.time - b.time);
  candleSeries.setMarkers(markers);
  chart.timeScale().fitContent();

  // Synchronously flush rendered LightweightCharts canvas via takeScreenshot() + add floating callout overlays
  requestAnimationFrame(() => requestAnimationFrame(() => {{
    try {{
      const addCallout = (tVal, pVal, text, cls) => {{
        const x = chart.timeScale().timeToCoordinate(tVal);
        const y = candleSeries.priceToCoordinate(pVal);
        if (x === null || y === null) return;
        const clampedX = Math.max(130, Math.min(W - 180, x));
        const clampedY = Math.max(58, Math.min(H - 60, y));
        const el = document.createElement('div');
        el.className = 'callout-badge ' + cls;
        el.style.left = clampedX + 'px';
        el.style.top = clampedY + 'px';
        el.textContent = text;
        layer.appendChild(el);
      }};
      if (CFG.variant === 'EARLY_R2' && CFG.r2HitTime) {{
        addCallout(CFG.r2HitTime, CFG.r2Price, 'R2 HIT · +' + CFG.r2Pct.toFixed(1) + '%', 'cb-emerald');
      }} else if (CFG.variant === 'EARLY_PEAK' && CFG.peakTime) {{
        addCallout(CFG.peakTime, CFG.peakPrice, 'PEAK · +' + CFG.peakPct.toFixed(1) + '%', 'cb-gold');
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
                if (Math.abs(d[i] - 11) + Math.abs(d[i + 1] - 15) + Math.abs(d[i + 2] - 23) > 24) painted++;
              }}
              window.__CHART_PAINTED_SAMPLES = painted;
            }}
          }} catch (_e) {{}}
          snap.style.width = W + 'px';
          snap.style.height = H + 'px';
          snap.style.display = 'block';
          chartEl.innerHTML = '';
          chartEl.appendChild(snap);
        }}
      }}
    }} catch (e) {{
      window.__CARD_ERROR = String(e);
    }}
    window.__CARD_READY = true;
  }}));
}})();
</script>
</body>
</html>
"""
    visible = re.sub(r"<(script|style)\b[^>]*>.*?</\1>", " ", html_doc, flags=re.IGNORECASE | re.DOTALL)
    visible = re.sub(r"<[^>]+>", " ", visible)
    assert_x_card_image_compliant(visible)
    return html_doc


def render_x_card_png(item: Dict[str, Any], out_png: str) -> str:
    """Render exact 1200x1500 PNG using Playwright Chromium + local LightweightCharts."""
    from playwright.sync_api import sync_playwright

    os.makedirs(os.path.dirname(os.path.abspath(out_png)), exist_ok=True)
    html_path = os.path.splitext(out_png)[0] + ".html"
    Path(html_path).write_text(build_x_card_html(item), encoding="utf-8")

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=["--no-sandbox", "--disable-setuid-sandbox", "--disable-dev-shm-usage"],
        )
        try:
            page = browser.new_page(viewport={"width": CARD_WIDTH, "height": CARD_HEIGHT}, device_scale_factor=1)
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


def build_operator_card_delivery_spec(item: Dict[str, Any]) -> Dict[str, Any]:
    """
    Build Operator (@an_roro_bot) sendPhoto / split-sendMessage spec obeying Telegram's
    1,024-char photo caption limit and 1,500-byte x.com/intent/tweet URL limit.
    """
    post_text = build_x_card_post_text(item)
    intent_url = build_x_card_intent_url(post_text)
    reply_markup = {"inline_keyboard": [[{"text": "✍️ X 원문 작성", "url": intent_url}]]}

    variant_ko = {
        "RESISTANCE_MAP": "신규 포착 (RESISTANCE MAP)",
        "EARLY_R2": f"조기 R2 도달 (+{item['r2']['pct']:.1f}%)",
        "EARLY_PEAK": f"조기 전략종료 (피크 +{item['peak_pct']:.1f}%)",
    }.get(item["variant"], item["variant"])

    r1_note = " · (R1 이미 터치)" if item.get("r1_already_touched") else ""
    meta_header = (
        f"🃏 <b>${html.escape(item['ticker'])} ({html.escape(item['exchange'])})</b> · <b>{html.escape(variant_ko)}</b>{r1_note}\n"
        f"<i>실시간 스캐너 감지 알림 · 12시간 지연 공개 (SCAN {html.escape(item['scan_utc'])})</i>"
    )
    code_block = f"<pre><code>{html.escape(post_text)}</code></pre>"
    combined_caption = f"{meta_header}\n\n{code_block}"

    if len(combined_caption) <= TELEGRAM_PHOTO_CAPTION_SAFE_MAX:
        return {
            "split": False,
            "photo_caption": combined_caption,
            "followup_text": "",
            "reply_markup": reply_markup,
            "post_text": post_text,
            "intent_url": intent_url,
        }
    return {
        "split": True,
        "photo_caption": meta_header,
        "followup_text": f"📝 <b>${html.escape(item['ticker'])} X 영문 원문 (복사/원클릭 작성)</b>\n\n{code_block}",
        "reply_markup": reply_markup,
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


def _send_operator_message(op_token: str, op_chat_id: str, text: str, reply_markup: Optional[Dict[str, Any]] = None) -> bool:
    payload: Dict[str, Any] = {
        "chat_id": str(op_chat_id),
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if reply_markup:
        payload["reply_markup"] = reply_markup
    resp = requests.post(
        f"https://api.telegram.org/bot{op_token}/sendMessage",
        json=payload,
        timeout=20,
    )
    if resp.status_code != 200:
        print(f"[render_x_card_runner] sendMessage HTTP {resp.status_code}: {resp.text[:220]}")
        return False
    return True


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
    for idx, raw_it in enumerate(raw_items):
        item = normalize_x_card_item(raw_it, fetch_icon=True)
        fname = f"{idx + 1:02d}_{item['symbol'].lower()}_{item['variant'].lower()}.png"
        png_path = os.path.join(out_dir, fname)
        render_x_card_png(item, png_path)
        rendered += 1
        files.append(png_path)

        if dry_run_dir:
            continue
        if op_dm_enabled and op_token and op_chat_id:
            if idx > 0:
                time.sleep(1.2)
            spec = build_operator_card_delivery_spec(item)
            if spec["split"]:
                p_ok = _send_operator_photo(op_token, op_chat_id, png_path, spec["photo_caption"], None)
                m_ok = _send_operator_message(op_token, op_chat_id, spec["followup_text"], spec["reply_markup"])
                if p_ok and m_ok:
                    sent += 1
            else:
                if _send_operator_photo(op_token, op_chat_id, png_path, spec["photo_caption"], spec["reply_markup"]):
                    sent += 1

    return {"ok": True, "rendered": rendered, "sent": sent, "files": files}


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
