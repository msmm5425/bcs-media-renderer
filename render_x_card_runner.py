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

    # Determine key bar timestamps for boxes/beacons/callouts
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
        if variant == "EARLY_R2" and r2_hit_idx is None:
            r2_hit_idx = peak_idx

    # Status pill, canvas ambient glow, brand strip right metric, slim 2-line bento cards, CTA
    header_handle_html = ""
    if variant == "EARLY_R2":
        canvas_glow_cls = "glow-emerald"
        pill_cls = "pill-emerald"
        pill_txt = "R2 RESISTANCE REACHED"
        header_handle_html = '<span class="header-handle">@bcs_scn</span>'
        brand_right_html = (
            f'<div class="br-stack">'
            f'<div class="br-big br-emerald">+{r2["pct"]:.1f}%</div>'
            f'<div class="br-sub">R2 REACHED</div>'
            f"</div>"
        )
        bento_cards = [
            ("MILESTONE", f"R2 Reached · {_fmt_price_adaptive(r2['price'])}", "", "", "val-emerald", ""),
            ("SCAN REFERENCE", _fmt_price_adaptive(ref_p), "", "", "val-white", ""),
            ("INVALIDATION", f"{_fmt_price_adaptive(sl_p)} (-{item['risk_pct']:.1f}%) · Intact", "", "", "val-red", ""),
            ("EXTENDED MAP", "R3–R5 Tracking Live", "", "bcard-gold", "val-gold", ""),
        ]
        cta_cls = "cta-outline-gold"
        cta_html = (
            f'<span class="cta-gold-txt">R3–R5 Extended Map (+{r5["pct"]:.1f}%)</span>'
            f'<span class="cta-arrow">→</span>'
            f'<span class="cta-white-txt">Bull Engine Live Dashboard · @bcs_scn bio</span>'
        )
    elif variant == "EARLY_PEAK":
        canvas_glow_cls = "glow-gold"
        pill_cls = "pill-gold"
        pill_txt = "STRATEGY CLOSED · PEAK"
        brand_right_html = (
            f'<div class="br-stack">'
            f'<div class="br-big br-gold">+{peak_pct:.1f}%</div>'
            f'<div class="br-sub">PEAK MOVE</div>'
            f"</div>"
        )
        bento_cards = [
            ("FINAL STATUS", f"Closed · {item['max_r_cleared']}", "", "", "val-emerald", ""),
            ("PEAK MOVE", f"{_fmt_price_adaptive(ref_p)} → {_fmt_price_adaptive(peak_p)}", "", "", "val-gold", ""),
            ("INVALIDATION", f"{_fmt_price_adaptive(sl_p)} (-{item['risk_pct']:.1f}%) Logged", "", "", "val-red", ""),
            ("RANGE RATIO", f"{item['range_ratio']:.1f}× Move / Floor", "", "", "val-white", ""),
        ]
        cta_cls = "cta-solid-gold"
        cta_html = '<span>100% Resistance &amp; Invalidation Logged · @bcs_scn bio</span>'
    else:
        canvas_glow_cls = "glow-gold"
        pill_cls = "pill-gold"
        pill_txt = "RESISTANCE MAP"
        brand_right_html = '<div class="br-live">LIVE RESISTANCE LOG</div>'
        bento_cards = [
            ("SCAN REFERENCE", _fmt_price_adaptive(ref_p), "", "", "val-white", ""),
            ("INVALIDATION", f"{_fmt_price_adaptive(sl_p)} (-{item['risk_pct']:.1f}%)", "", "", "val-red", ""),
            ("R1 RESISTANCE", _fmt_price_adaptive(r1["price"]), f"+{r1['pct']:.1f}% · {r1['r_mult']:.1f}R", "", "val-white", "binline-gold"),
            ("R2 RESISTANCE", _fmt_price_adaptive(r2["price"]), f"+{r2['pct']:.1f}% · {r2['r_mult']:.1f}R", "bcard-gold", "val-gold", "binline-gold-soft"),
        ]
        cta_cls = "cta-outline-gold"
        cta_html = (
            f'<span class="cta-gold-txt">R3–R5 Extended Map (+{r5["pct"]:.1f}%)</span>'
            f'<span class="cta-arrow">→</span>'
            f'<span class="cta-white-txt">Bull Engine Live Dashboard · @bcs_scn bio</span>'
        )

    bento_html = "".join(
        f'<div class="bcard {cls_extra}">'
        f'<div class="blbl{" blbl-gold" if cls_extra == "bcard-gold" else ""}">{html.escape(lbl)}</div>'
        f'<div class="brow">'
        f'<span class="bval {val_cls}">{html.escape(val)}</span>'
        + (f'<span class="binline {inl_cls}">{html.escape(inl)}</span>' if inl else "")
        + "</div></div>"
        for lbl, val, inl, cls_extra, val_cls, inl_cls in bento_cards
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
            f'<div class="coin-icon-wrap coin-monogram" style="font-size:{mono_sz}">{mono}</div>'
        )

    bull_uri = _load_bull_logo_data_uri()
    bull_img_html = (
        f'<img src="{bull_uri}" alt="BULL SCANNER" class="bull-logo"/>'
        if bull_uri
        else '<div class="bull-logo bull-mono">B</div>'
    )

    # Whitespace padding bars: left rail space so candles NEVER overlap left labels + clean right breathing room
    step_sec = (candles[-1]["time"] - candles[-2]["time"]) if len(candles) >= 2 else (3600 if tf == "1H" else 900)
    step_sec = max(60, int(step_sec))
    left_pad = max(11, int(round(len(candles) * 0.21)))
    right_pad = 10 if variant == "RESISTANCE_MAP" else 6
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
        "decimals": dec,
        "candles": [{"time": c["time"], "open": c["open"], "high": c["high"], "low": c["low"], "close": c["close"]} for c in candles],
        "volume": [
            {
                "time": c["time"],
                "value": c["volume"],
                "color": "rgba(16,185,129,0.42)" if c["close"] >= c["open"] else "rgba(239,68,68,0.42)",
            }
            for c in candles
        ],
        "ema20": [{"time": candles[i]["time"], "value": emas[i]} for i in range(len(candles))],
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
        "scanIdx": scan_idx,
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
    padding: 26px 34px 20px 34px;
    display: flex;
    flex-direction: column;
    gap: 14px;
    position: relative;
  }}
  .glow-gold {{
    background:
      radial-gradient(ellipse 560px 310px at 84% 4%, rgba(245,166,35,0.14), transparent 72%),
      radial-gradient(ellipse 360px 220px at 14% 6%, rgba(56,189,248,0.04), transparent 70%),
      #06080D;
  }}
  .glow-emerald {{
    background:
      radial-gradient(ellipse 600px 340px at 82% 4%, rgba(16,185,129,0.18), transparent 72%),
      radial-gradient(ellipse 360px 220px at 14% 6%, rgba(56,189,248,0.04), transparent 70%),
      #06080D;
  }}

  /* 1. Top Header (~6.3% = 94px) */
  .header {{
    height: 92px;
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
    font-size: 19px;
    font-weight: 600;
    color: #94A3B8;
    letter-spacing: 0.2px;
  }}
  .coin-icon-wrap {{
    width: 68px;
    height: 68px;
    border-radius: 50%;
    overflow: hidden;
    border: 2px solid rgba(148,163,184,0.30);
    background: #0B1120;
    display: flex;
    align-items: center;
    justify-content: center;
    flex-shrink: 0;
    box-shadow: 0 0 22px rgba(245,166,35,0.16), inset 0 1px 0 rgba(255,255,255,0.16);
  }}
  .coin-icon-img {{
    width: 100%;
    height: 100%;
    object-fit: cover;
  }}
  .coin-monogram {{
    border: 2.5px solid #F5A623;
    font-weight: 900;
    color: #FCD34D;
    letter-spacing: 0.5px;
    background: radial-gradient(circle at 30% 25%, #232D42, #070A10);
    box-shadow: 0 0 22px rgba(245,166,35,0.28);
  }}
  .ticker-block {{
    display: flex;
    flex-direction: column;
    gap: 4px;
  }}
  .ticker-main {{
    font-size: 44px;
    font-weight: 900;
    letter-spacing: -0.9px;
    line-height: 1.02;
    color: #FFFFFF;
  }}
  .ticker-sub {{
    font-size: 16.5px;
    font-weight: 600;
    letter-spacing: 0.9px;
    color: #94A3B8;
  }}
  .status-pill {{
    padding: 13px 28px;
    border-radius: 999px;
    font-size: 17.5px;
    font-weight: 900;
    letter-spacing: 0.85px;
    text-transform: uppercase;
    white-space: nowrap;
  }}
  .pill-gold {{
    background: linear-gradient(180deg, #FCE08B 0%, #F5A623 58%, #D9860F 100%);
    color: #080B11;
    box-shadow: 0 0 28px rgba(245,166,35,0.42), 0 4px 14px rgba(0,0,0,0.45), inset 0 1px 0 rgba(255,255,255,0.50);
  }}
  .pill-emerald {{
    background: linear-gradient(180deg, #5EEAD4 0%, #22C58B 52%, #059669 100%);
    color: #04130D;
    box-shadow: 0 0 32px rgba(16,185,129,0.50), 0 4px 14px rgba(0,0,0,0.45), inset 0 1px 0 rgba(255,255,255,0.50);
  }}

  /* 2. Expanded Seamless Dark Terminal Chart (~62% = 925px) */
  .chart-panel {{
    flex: 1;
    min-height: 890px;
    background: linear-gradient(180deg, #0A0F18 0%, #070B12 100%);
    border: 1.5px solid #1E283B;
    border-radius: 20px;
    display: flex;
    flex-direction: column;
    overflow: hidden;
    position: relative;
    box-shadow: 0 12px 36px rgba(0,0,0,0.45), inset 0 1px 0 rgba(255,255,255,0.03);
  }}
  .chart-topbar {{
    height: 46px;
    padding: 4px 20px 0 20px;
    background: transparent;
    display: flex;
    align-items: center;
    justify-content: space-between;
    font-family: 'DejaVu Sans Mono', 'JetBrains Mono', monospace;
    font-size: 13.5px;
    font-weight: 600;
    flex-shrink: 0;
  }}
  .tb-left {{
    display: flex;
    align-items: center;
    gap: 16px;
    color: #CBD5E1;
  }}
  .tb-sym {{ color: #E2E8F0; font-weight: 700; letter-spacing: 0.4px; }}
  .tb-ohlc span {{ color: #64748B; margin-right: 4px; }}
  .tb-ohlc b {{ color: #CBD5E1; margin-right: 10px; font-weight: 600; }}
  .tb-ema {{ display: inline-flex; align-items: center; gap: 6px; color: #CBD5E1; }}
  .tb-ema-dash {{ display: inline-block; width: 12px; height: 2px; background: #F5A623; border-radius: 1px; }}
  .tb-scan {{
    color: #F5C36A;
    background: rgba(245,166,35,0.09);
    border: 1px solid rgba(245,166,35,0.28);
    padding: 4px 10px;
    border-radius: 7px;
    font-size: 12.5px;
    font-weight: 700;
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
    overflow: hidden;
  }}
  .left-rail-mask {{
    position: absolute;
    left: 0;
    top: 0;
    bottom: 29px;
    background: linear-gradient(90deg, #090D15 0%, #090D15 84%, rgba(9,13,21,0) 100%);
    z-index: 12;
  }}
  .left-lvl {{
    position: absolute;
    left: 6px;
    transform: translateY(-50%);
    text-align: right;
    z-index: 18;
    line-height: 1.15;
    font-family: 'Inter', 'Noto Sans', sans-serif;
  }}
  .left-lvl-title {{
    font-size: 15px;
    font-weight: 800;
    letter-spacing: 0.3px;
    white-space: nowrap;
  }}
  .left-lvl-pct {{
    font-family: 'DejaVu Sans Mono', 'JetBrains Mono', monospace;
    font-size: 13px;
    font-weight: 700;
    margin-top: 2px;
    opacity: 0.92;
  }}
  .ll-gold .left-lvl-title {{ color: #F5B83D; }}
  .ll-gold .left-lvl-pct {{ color: #E2AE4B; }}
  .ll-emerald .left-lvl-title {{ color: #34D399; }}
  .ll-emerald .left-lvl-pct {{ color: #34D399; }}
  .ll-white .left-lvl-title {{ color: #F8FAFC; letter-spacing: 0.5px; }}
  .ll-red .left-lvl-title {{ color: #F87171; font-size: 14px; }}
  .ll-red .left-lvl-pct {{ color: #F87171; }}

  .scan-ref-box {{
    position: absolute;
    background: rgba(245, 166, 35, 0.11);
    border: 1.5px solid rgba(245, 166, 35, 0.72);
    border-radius: 7px;
    z-index: 14;
    box-shadow: inset 0 0 18px rgba(245,166,35,0.08);
  }}
  .scan-ref-box-lbl {{
    position: absolute;
    left: 50%;
    top: -23px;
    transform: translateX(-50%);
    font-size: 13.5px;
    font-weight: 800;
    letter-spacing: 0.6px;
    color: #F5B83D;
    white-space: nowrap;
    text-shadow: 0 1px 6px rgba(0,0,0,0.9);
  }}
  .vol-tag {{
    position: absolute;
    font-family: 'Inter', 'Noto Sans', sans-serif;
    font-size: 12px;
    font-weight: 700;
    letter-spacing: 0.8px;
    color: #64748B;
    z-index: 18;
  }}
  .callout-svg {{
    position: absolute;
    inset: 0;
    z-index: 22;
    overflow: visible;
  }}
  .callout-card {{
    position: absolute;
    z-index: 26;
    border-radius: 10px;
    padding: 8px 18px;
    text-align: center;
    white-space: nowrap;
  }}
  .cc-emerald {{
    background: rgba(7, 36, 27, 0.92);
    border: 1.6px solid #34D399;
    box-shadow: 0 6px 24px rgba(16,185,129,0.30);
  }}
  .cc-emerald .cc-main {{
    font-size: 20px;
    font-weight: 900;
    color: #4AE3A5;
    letter-spacing: 0.4px;
  }}
  .cc-gold {{
    background: rgba(22, 17, 10, 0.94);
    border: 1.6px solid #F5A623;
    box-shadow: 0 6px 26px rgba(245,166,35,0.32);
    padding: 9px 20px;
  }}
  .cc-gold .cc-main {{
    font-size: 20px;
    font-weight: 900;
    color: #FCD34D;
    letter-spacing: 0.4px;
    line-height: 1.15;
  }}
  .cc-gold .cc-sub {{
    font-family: 'DejaVu Sans Mono', 'JetBrains Mono', monospace;
    font-size: 15.5px;
    font-weight: 700;
    color: #CBD5E1;
    margin-top: 2px;
  }}

  /* 3. Middle Brand Profile Bar (~5.1% = 76px) */
  .brand-bar {{
    height: 76px;
    background: linear-gradient(180deg, #0D121D 0%, #090D16 100%);
    border: 1.2px solid #1E283B;
    border-radius: 15px;
    padding: 0 22px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    flex-shrink: 0;
  }}
  .brand-left {{
    display: flex;
    align-items: center;
    gap: 15px;
  }}
  .bull-logo {{
    width: 54px;
    height: 54px;
    border-radius: 50%;
    object-fit: cover;
    flex-shrink: 0;
    box-shadow: 0 0 18px rgba(245,166,35,0.30);
  }}
  .bull-mono {{
    background: #0B0F17;
    border: 2px solid #F5A623;
    color: #F5A623;
    font-weight: 900;
    font-size: 24px;
    display: flex;
    align-items: center;
    justify-content: center;
  }}
  .brand-stack {{
    display: flex;
    flex-direction: column;
    gap: 1px;
  }}
  .brand-name {{
    font-size: 21px;
    font-weight: 900;
    letter-spacing: 0.7px;
    color: #F5B83D;
    line-height: 1.15;
  }}
  .brand-handle {{
    font-size: 16px;
    font-weight: 600;
    color: #94A3B8;
  }}
  .br-live {{
    font-size: 18px;
    font-weight: 800;
    letter-spacing: 0.9px;
    color: #D4B878;
  }}
  .br-stack {{
    display: flex;
    flex-direction: column;
    align-items: flex-end;
    line-height: 1.05;
  }}
  .br-big {{
    font-size: 32px;
    font-weight: 900;
    letter-spacing: -0.5px;
  }}
  .br-sub {{
    font-size: 13px;
    font-weight: 700;
    letter-spacing: 0.9px;
    color: #94A3B8;
    margin-top: 3px;
  }}
  .br-emerald {{ color: #34D399; }}
  .br-gold {{ color: #FBBF24; }}

  /* 4. Bottom Slim 2-Line 2x2 Bento Grid (~12% = 176px) */
  .bento-grid {{
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 12px;
    flex-shrink: 0;
  }}
  .bcard {{
    background: linear-gradient(180deg, #101624 0%, #0C111C 100%);
    border: 1.4px solid #1E283B;
    border-radius: 14px;
    padding: 13px 22px;
    display: flex;
    flex-direction: column;
    justify-content: center;
    gap: 5px;
    min-height: 82px;
  }}
  .bcard-gold {{
    border: 1.8px solid #F5A623;
    background: linear-gradient(135deg, rgba(245,166,35,0.14), #101624 72%);
    box-shadow: 0 0 22px rgba(245,166,35,0.14), inset 0 1px 0 rgba(252,211,77,0.12);
  }}
  .blbl {{
    font-size: 13px;
    font-weight: 700;
    letter-spacing: 0.9px;
    color: #94A3B8;
    text-transform: uppercase;
  }}
  .blbl-gold {{ color: #F5B83D; }}
  .brow {{
    display: flex;
    align-items: baseline;
    gap: 12px;
    flex-wrap: nowrap;
    white-space: nowrap;
  }}
  .bval {{
    font-family: 'Inter', 'Noto Sans', sans-serif;
    font-size: 26px;
    font-weight: 800;
    line-height: 1.1;
    letter-spacing: -0.3px;
  }}
  .binline {{
    font-size: 18px;
    font-weight: 700;
    letter-spacing: 0.1px;
  }}
  .binline-gold {{ color: #F5A623; }}
  .binline-gold-soft {{ color: #E8BA62; }}
  .val-white {{ color: #F8FAFC; }}
  .val-gold {{ color: #FBBF24; }}
  .val-emerald {{ color: #34D399; }}
  .val-red {{ color: #F87171; }}

  /* 5. Bottom Slim CTA + Micro Footer */
  .footer-wrap {{
    display: flex;
    flex-direction: column;
    gap: 8px;
    flex-shrink: 0;
  }}
  .cta-bar {{
    border-radius: 12px;
    padding: 13px 22px;
    display: flex;
    align-items: center;
    justify-content: center;
    gap: 9px;
    font-size: 17px;
    font-weight: 800;
    letter-spacing: 0.15px;
  }}
  .cta-outline-gold {{
    background: linear-gradient(90deg, rgba(245,166,35,0.06), rgba(245,166,35,0.14), rgba(245,166,35,0.06));
    border: 1.6px solid rgba(245,166,35,0.72);
    box-shadow: 0 0 18px rgba(245,166,35,0.10);
  }}
  .cta-solid-gold {{
    background: linear-gradient(180deg, #FBD674 0%, #F5A623 55%, #DE8D12 100%);
    border: none;
    color: #080B11;
    font-weight: 900;
    font-size: 18px;
    box-shadow: 0 4px 24px rgba(245,166,35,0.30), inset 0 1px 0 rgba(255,255,255,0.45);
  }}
  .cta-gold-txt {{ color: #F5B83D; }}
  .cta-arrow {{ color: #F5A623; font-weight: 900; }}
  .cta-white-txt {{ color: #F8FAFC; }}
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
<div class="canvas {canvas_glow_cls}">
  <div class="header">
    <div class="h-left">
      {coin_icon_html}
      <div class="ticker-block">
        <div class="ticker-main">${html.escape(ticker)}</div>
        <div class="ticker-sub">{html.escape(sym)} · {html.escape(exch)} {html.escape(mtype)} · {html.escape(tf)}</div>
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
        <span class="tb-sym">{html.escape(sym)} · {html.escape(tf)} · UTC</span>
        <span class="tb-ohlc">
          <span>O</span><b>{_fmt_price_adaptive(last_bar['open'])}</b>
          <span>H</span><b>{_fmt_price_adaptive(last_bar['high'])}</b>
          <span>L</span><b>{_fmt_price_adaptive(last_bar['low'])}</b>
          <span>C</span><b>{_fmt_price_adaptive(last_bar['close'])}</b>
        </span>
        <span class="tb-ema"><i class="tb-ema-dash"></i>EMA 20</span>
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
      <div class="brand-stack">
        <div class="brand-name">BULL SCANNER</div>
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
  const H = chartEl.clientHeight || 860;
  const chart = LightweightCharts.createChart(chartEl, {{
    width: W,
    height: H,
    layout: {{
      background: {{ color: '#090D15' }},
      textColor: '#8B9BB4',
      fontFamily: "'DejaVu Sans Mono', 'JetBrains Mono', monospace",
      fontSize: 13.5,
      attributionLogo: false,
    }},
    grid: {{
      vertLines: {{ color: 'rgba(30, 40, 59, 0.42)' }},
      horzLines: {{ color: 'rgba(30, 40, 59, 0.42)' }},
    }},
    rightPriceScale: {{
      borderColor: '#1B2538',
      borderVisible: true,
      autoScale: true,
      entireTextOnly: true,
      ticksVisible: false,
      minimumWidth: 102,
      scaleMargins: {{ top: 0.06, bottom: 0.22 }},
    }},
    timeScale: {{
      borderColor: '#1B2538',
      timeVisible: true,
      secondsVisible: false,
      rightOffset: 2,
      barSpacing: 11,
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

  // Translucent emerald rally gradient fill UNDER candles for EARLY_R2 / EARLY_PEAK
  if (CFG.rallyArea && CFG.rallyArea.length >= 2) {{
    const areaSeries = chart.addAreaSeries({{
      lineColor: 'rgba(16, 185, 129, 0.0)',
      lineWidth: 1,
      topColor: 'rgba(16, 185, 129, 0.28)',
      bottomColor: 'rgba(16, 185, 129, 0.00)',
      priceLineVisible: false,
      lastValueVisible: false,
      crosshairMarkerVisible: false,
      priceFormat: priceFmt,
    }});
    areaSeries.setData(CFG.rallyArea);
  }}

  const volSeries = chart.addHistogramSeries({{
    priceFormat: {{ type: 'volume' }},
    priceScaleId: 'vol',
    lastValueVisible: false,
    priceLineVisible: false,
  }});
  chart.priceScale('vol').applyOptions({{
    scaleMargins: {{ top: 0.82, bottom: 0.02 }},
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
  candleSeries.setData(CFG.wsHead.concat(CFG.candles, CFG.wsTail));

  const emaSeries = chart.addLineSeries({{
    color: 'rgba(245, 166, 35, 0.88)',
    lineWidth: 2,
    priceLineVisible: false,
    lastValueVisible: false,
    crosshairMarkerVisible: false,
    priceFormat: priceFmt,
  }});
  emaSeries.setData(CFG.ema20);

  // Horizontal Reference & Resistance Lines: title='' keeps right Y-axis pills CLEAN (pure numeric pills!)
  candleSeries.createPriceLine({{
    price: CFG.refPrice,
    color: 'rgba(226, 232, 240, 0.78)',
    lineWidth: 2,
    lineStyle: 1,
    axisLabelVisible: true,
    axisLabelColor: '#F8FAFC',
    axisLabelTextColor: '#06080D',
    title: '',
  }});
  candleSeries.createPriceLine({{
    price: CFG.invPrice,
    color: '#EF4444',
    lineWidth: 2,
    lineStyle: 2,
    axisLabelVisible: true,
    axisLabelColor: '#EF4444',
    axisLabelTextColor: '#FFFFFF',
    title: '',
  }});

  if (CFG.variant === 'RESISTANCE_MAP') {{
    candleSeries.createPriceLine({{
      price: CFG.r1Price,
      color: '#F5A623',
      lineWidth: 2,
      lineStyle: 2,
      axisLabelVisible: true,
      axisLabelColor: '#F5A623',
      axisLabelTextColor: '#06080D',
      title: '',
    }});
    candleSeries.createPriceLine({{
      price: CFG.r2Price,
      color: '#F5A623',
      lineWidth: 2,
      lineStyle: 2,
      axisLabelVisible: true,
      axisLabelColor: '#F5A623',
      axisLabelTextColor: '#06080D',
      title: '',
    }});
  }} else if (CFG.variant === 'EARLY_R2') {{
    candleSeries.createPriceLine({{
      price: CFG.r1Price,
      color: '#F5A623',
      lineWidth: 2,
      lineStyle: 2,
      axisLabelVisible: true,
      axisLabelColor: '#F5A623',
      axisLabelTextColor: '#06080D',
      title: '',
    }});
    candleSeries.createPriceLine({{
      price: CFG.r2Price,
      color: '#34D399',
      lineWidth: 2,
      lineStyle: 2,
      axisLabelVisible: true,
      axisLabelColor: '#34D399',
      axisLabelTextColor: '#04130D',
      title: '',
    }});
  }} else {{
    candleSeries.createPriceLine({{
      price: CFG.r1Price,
      color: '#F5A623',
      lineWidth: 2,
      lineStyle: 2,
      axisLabelVisible: true,
      axisLabelColor: '#F5A623',
      axisLabelTextColor: '#06080D',
      title: '',
    }});
    candleSeries.createPriceLine({{
      price: CFG.r2Price,
      color: '#F5A623',
      lineWidth: 2,
      lineStyle: 2,
      axisLabelVisible: true,
      axisLabelColor: '#F5A623',
      axisLabelTextColor: '#06080D',
      title: '',
    }});
    candleSeries.createPriceLine({{
      price: CFG.peakPrice,
      color: 'rgba(245, 166, 35, 0.85)',
      lineWidth: 2,
      lineStyle: 1,
      axisLabelVisible: true,
      axisLabelColor: '#F5A623',
      axisLabelTextColor: '#06080D',
      title: '',
    }});
  }}

  chart.timeScale().fitContent();

  // Synchronously flush rendered LightweightCharts canvas via takeScreenshot() + precision coordinate-synced overlays
  requestAnimationFrame(() => requestAnimationFrame(() => {{
    try {{
      const ts = chart.timeScale();
      const firstCandleX = ts.timeToCoordinate(CFG.candles[0].time);
      const railRight = Math.max(134, Math.min(172, (firstCandleX !== null ? firstCandleX : 162) - 12));

      // 1) Left dark fade mask terminating horizontal dashed lines cleanly next to left labels
      const maskEl = document.createElement('div');
      maskEl.className = 'left-rail-mask';
      maskEl.style.width = (railRight + 10) + 'px';
      layer.appendChild(maskEl);

      // 2) VOL label floating cleanly above volume histogram
      const volEl = document.createElement('div');
      volEl.className = 'vol-tag';
      volEl.style.left = (railRight + 14) + 'px';
      volEl.style.top = Math.round(H * 0.775) + 'px';
      volEl.textContent = 'VOL';
      layer.appendChild(volEl);

      // 3) Left-side level labels with automatic vertical collision avoidance
      const rawLabels = [];
      if (CFG.variant === 'RESISTANCE_MAP') {{
        rawLabels.push({{ price: CFG.r2Price, title: 'R2', pct: '+' + CFG.r2Pct.toFixed(1) + '%', cls: 'll-gold' }});
        rawLabels.push({{ price: CFG.r1Price, title: 'R1', pct: '+' + CFG.r1Pct.toFixed(1) + '%', cls: 'll-gold' }});
        rawLabels.push({{ price: CFG.refPrice, title: 'SCAN REF', pct: '', cls: 'll-white' }});
        rawLabels.push({{ price: CFG.invPrice, title: 'INVALIDATION', pct: '-' + CFG.riskPct.toFixed(1) + '%', cls: 'll-red' }});
      }} else if (CFG.variant === 'EARLY_R2') {{
        rawLabels.push({{ price: CFG.r2Price, title: 'R2 HIT', pct: '+' + CFG.r2Pct.toFixed(1) + '%', cls: 'll-emerald' }});
        rawLabels.push({{ price: CFG.r1Price, title: '✓ R1', pct: '+' + CFG.r1Pct.toFixed(1) + '%', cls: 'll-gold' }});
        rawLabels.push({{ price: CFG.refPrice, title: 'SCAN REF', pct: '', cls: 'll-white' }});
        rawLabels.push({{ price: CFG.invPrice, title: 'INVALIDATION', pct: '-' + CFG.riskPct.toFixed(1) + '%', cls: 'll-red' }});
      }} else {{
        const yR2 = candleSeries.priceToCoordinate(CFG.r2Price);
        const yInv = candleSeries.priceToCoordinate(CFG.invPrice);
        const tight = (yR2 !== null && yInv !== null && Math.abs(yInv - yR2) < 125);
        rawLabels.push({{ price: CFG.r2Price, title: '✓ R2', pct: '+' + CFG.r2Pct.toFixed(1) + '%', cls: 'll-gold' }});
        rawLabels.push({{ price: CFG.r1Price, title: '✓ R1', pct: '+' + CFG.r1Pct.toFixed(1) + '%', cls: 'll-gold' }});
        rawLabels.push({{ price: CFG.refPrice, title: 'SCAN REF', pct: '', cls: 'll-white' }});
        rawLabels.push(
          tight
            ? {{ price: CFG.invPrice, title: 'INVALIDATION -' + CFG.riskPct.toFixed(1) + '%', pct: '', cls: 'll-red' }}
            : {{ price: CFG.invPrice, title: 'INVALIDATION', pct: '-' + CFG.riskPct.toFixed(1) + '%', cls: 'll-red' }}
        );
      }}

      const placed = rawLabels
        .map((lb) => ({{ ...lb, y: candleSeries.priceToCoordinate(lb.price) }}))
        .filter((lb) => lb.y !== null && isFinite(lb.y))
        .sort((a, b) => a.y - b.y);

      const minY = 26;
      const maxY = Math.round(H * 0.765);
      for (let i = 0; i < placed.length; i++) {{
        placed[i].y = Math.max(minY, Math.min(maxY, placed[i].y));
        if (i > 0) {{
          const gap = (placed[i - 1].pct ? 34 : 24) + (placed[i].pct ? 6 : 2);
          if (placed[i].y - placed[i - 1].y < gap) {{
            placed[i].y = placed[i - 1].y + gap;
          }}
        }}
      }}
      if (placed.length && placed[placed.length - 1].y > maxY) {{
        placed[placed.length - 1].y = maxY;
        for (let i = placed.length - 2; i >= 0; i--) {{
          const gap = (placed[i].pct ? 34 : 24) + (placed[i + 1].pct ? 6 : 2);
          if (placed[i + 1].y - placed[i].y < gap) {{
            placed[i].y = Math.max(minY, placed[i + 1].y - gap);
          }}
        }}
      }}

      placed.forEach((lb) => {{
        const el = document.createElement('div');
        el.className = 'left-lvl ' + lb.cls;
        el.style.width = (railRight - 14) + 'px';
        el.style.top = Math.round(lb.y) + 'px';
        el.innerHTML =
          '<div class="left-lvl-title">' + lb.title + '</div>' +
          (lb.pct ? '<div class="left-lvl-pct">' + lb.pct + '</div>' : '');
        layer.appendChild(el);
      }});

      // 4) Golden SCAN REF highlight box around scan detection candle cluster
      const sIdx = Math.max(0, Math.min(CFG.candles.length - 1, CFG.scanIdx));
      const boxBack = CFG.variant === 'RESISTANCE_MAP' ? 8 : 11;
      const bStart = Math.max(0, sIdx - boxBack);
      const bEnd = sIdx;
      const x1Raw = ts.timeToCoordinate(CFG.candles[bStart].time);
      const x2Raw = ts.timeToCoordinate(CFG.candles[bEnd].time);
      if (x1Raw !== null && x2Raw !== null) {{
        let bx1 = x1Raw - 8;
        let bx2 = x2Raw + 10;
        if (bx2 - bx1 < 96) bx1 = bx2 - 96;
        bx1 = Math.max(railRight + 6, bx1);
        bx2 = Math.min(W - 116, Math.max(bx1 + 60, bx2));
        let cLo = Infinity;
        let cHi = -Infinity;
        for (let j = bStart; j <= bEnd; j++) {{
          if (CFG.candles[j].low < cLo) cLo = CFG.candles[j].low;
          if (CFG.candles[j].high > cHi) cHi = CFG.candles[j].high;
        }}
        const topPrice = Math.max(cHi, CFG.refPrice);
        const botPrice = CFG.variant === 'RESISTANCE_MAP'
          ? cLo
          : Math.min(cLo, CFG.invPrice + (CFG.refPrice - CFG.invPrice) * 0.18);
        let by1 = candleSeries.priceToCoordinate(topPrice);
        let by2 = candleSeries.priceToCoordinate(botPrice);
        if (by1 !== null && by2 !== null) {{
          by1 = Math.max(28, by1 - 10);
          by2 = Math.min(maxY, by2 + 10);
          if (by2 - by1 < 46) {{
            const mid = (by1 + by2) / 2;
            by1 = Math.max(28, mid - 23);
            by2 = Math.min(maxY, mid + 23);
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

      // 5) Glowing Beacon Node + SVG Leader Line + Callout Card (EARLY_R2 / EARLY_PEAK)
      const svgNS = 'http://www.w3.org/2000/svg';
      const svg = document.createElementNS(svgNS, 'svg');
      svg.setAttribute('class', 'callout-svg');
      svg.setAttribute('width', String(W));
      svg.setAttribute('height', String(H));
      svg.innerHTML =
        '<defs>' +
        '<radialGradient id="glowEm"><stop offset="0%" stop-color="#ECFDF5" stop-opacity="1"/><stop offset="32%" stop-color="#34D399" stop-opacity="0.95"/><stop offset="68%" stop-color="#10B981" stop-opacity="0.35"/><stop offset="100%" stop-color="#10B981" stop-opacity="0"/></radialGradient>' +
        '<radialGradient id="glowGd"><stop offset="0%" stop-color="#FEFCE8" stop-opacity="1"/><stop offset="30%" stop-color="#FBBF24" stop-opacity="0.95"/><stop offset="66%" stop-color="#F5A623" stop-opacity="0.38"/><stop offset="100%" stop-color="#F5A623" stop-opacity="0"/></radialGradient>' +
        '</defs>';
      layer.appendChild(svg);

      const drawBeaconAndCallout = (tVal, pVal, mode) => {{
        const bx = ts.timeToCoordinate(tVal);
        const by = candleSeries.priceToCoordinate(pVal);
        if (bx === null || by === null) return;
        const cx = Math.max(railRight + 30, Math.min(W - 118, bx));
        const cy = Math.max(26, Math.min(maxY - 20, by));

        const isGold = mode === 'gold';
        const halo = document.createElementNS(svgNS, 'circle');
        halo.setAttribute('cx', String(cx));
        halo.setAttribute('cy', String(cy));
        halo.setAttribute('r', isGold ? '20' : '18');
        halo.setAttribute('fill', isGold ? 'url(#glowGd)' : 'url(#glowEm)');
        svg.appendChild(halo);

        const core = document.createElementNS(svgNS, 'circle');
        core.setAttribute('cx', String(cx));
        core.setAttribute('cy', String(cy));
        core.setAttribute('r', '5.5');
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
        lx = Math.max(railRight + 16, Math.min(W - 118 - cw, lx));
        let ly = isGold ? (cy - ch * 0.48) : (cy + 22);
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
        line.setAttribute('stroke', isGold ? '#F5A623' : '#34D399');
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
                if (Math.abs(d[i] - 9) + Math.abs(d[i + 1] - 13) + Math.abs(d[i + 2] - 21) > 22) painted++;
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
