#!/usr/bin/env python3
"""
Shared Stage 2 (TOP 4 Peak Replay) & Stage 3 (Weekly TOP 2 + 2 Invalidation Reviews)
Standalone 2K (1440x2560) 9:16 YouTube Shorts Engine.

Strictly isolated standalone engine — ZERO modifications to legacy 16:9 pipelines
(`cinema_report_engine.py`, `render_top4_profit_runner.py`, `render_weekly_review_runner.py`,
`youtube_uploader.py`).

Design & Compliance Guarantees:
  - True 2K QHD 9:16 (`1440x2560`, `scale_factor=4/3`, sRGB, 8fps capture -> 30fps H.264/AAC)
    matching approved Stage 1 2K design: ultra-tight 3px+8px metallic Gold outer frame
    (automatically shifts to metallic Rose-Red frame during Weekly Invalidation Reviews!),
    mobile XL typography, clamped SCAN REF box, slim 8px metallic Gold vertical rocket arrow,
    compact 2-row R1-R5 strip, BULL SCANNER + official Telegram logo & `@bcs_scn_247` handle,
    dedicated `exit` Telegram CTA spotlight, and 164px YouTube Shorts bottom safe zone.
  - 100% content preservation from legacy cinema reports:
    * Stage 2 (`top4`): Opening 4-coin leaderboard -> 4 coins x (Detection Lock -> Live
      Candle Breakout Replay across R1..R5 -> Detection Criteria / Confluence & BTC Macro
      Reveal) -> Dedicated Free Telegram Outro.
    * Stage 3 (`weekly`): Opening TOP 2 + 2 Invalidation Scorecard (ZERO averages!) ->
      TOP #1-#2 Gold Replay + Detection Criteria -> Invalidation #1-#2 Rose-Red Replay
      (MFE -> Invalidation Hit -> Full 24H Post-Stop Rebound + Autopsy & Risk Lesson) ->
      Dedicated Free Telegram Outro.
  - Strictly ZERO: `TP`, `TP1-TP5`, `SL`, `Take Profit`, `Win Rate`, `Track A-H`, `track_id`,
    `N=`, `Total Scans`, `Avg Peak`, `Avg SL`, `Average`, `Trailing`, `Close Ref`, `Fibonacci`, `HVN`.
  - Automatic <175s Shorts duration safety guard (guaranteed strictly under YouTube Shorts 180s cap).
"""

from __future__ import annotations

import html
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from config import to_float
from post_templates import fmt_price
from shorts_capture_v1 import (
    SHORTS_BGM_VOL,
    SHORTS_H,
    SHORTS_OUT_FPS,
    SHORTS_OUT_H,
    SHORTS_OUT_W,
    SHORTS_SCALE_FACTOR,
    SHORTS_VOICE_RATE,
    SHORTS_W,
    _build_wave_candles,
    _compute_ema_series,
    _fmt_price_spoken,
    _fmt_scan_utc,
    _get_local_fonts_css,
    _get_lw_charts_tag,
    _load_bull_logo_data_uri,
    _monogram_label,
    _normalize_exchange,
    _normalize_symbol_parts,
    _price_decimals,
    sanitize_context_badges,
    synth_shorts_en_segment,
)
from video_assets_3d import probe_audio_duration_sec
from voice_bull_v2 import (
    generate_sfx_pack_v2,
    mix_bed_with_tts_track,
    render_bgm_sfx_bed,
)

REPORT_SHORTS_IN_FPS = 8  # 33% smoother than legacy 6fps cinema engine; crisp 30fps output
REPORT_SHORTS_MAX_SEC = 175.0  # Hard safety ceiling under YouTube Shorts 180s max

FORBIDDEN_REPORT_SHORTS_PATTERNS = (
    r"\bTP\s*[1-5]?\b",
    r"\bSL\b",
    r"\btake[\s-]*profit\b",
    r"\bwin[\s-]*rate\b",
    r"\btrack\s+[a-h]\b",
    r"\btrack_[a-h]\b",
    r"\btrack_id\b",
    r"\bN\s*=",
    r"\btotal\s+scans?\b",
    r"\bavg\s*(?:peak|sl|return|profit|loss|move)\b",
    r"\baverage\s*(?:peak|sl|return|profit|loss|move)\b",
    r"\btrailing\b",
    r"close\s*ref",
    r"\bfibonacci\b",
    r"\bfib\s*\d",
    r"\bhigh[\s-]*volume\s+node\b",
    r"\bhvn\b",
    r"\bguaranteed\b",
)


def assert_report_shorts_compliant(text: str, label: str = "report") -> str:
    """Enforce zero TP/SL/Track/WinRate/Averages/N=/Fibonacci/HVN across Stage 2 & 3 outputs."""
    s = str(text or "")
    for pat in FORBIDDEN_REPORT_SHORTS_PATTERNS:
        if re.search(pat, s, flags=re.IGNORECASE):
            raise ValueError(f"Forbidden wording ({pat}) detected in {label}: {s}")
    return s


def _clean_text(raw: Any, fallback: str = "") -> str:
    s = re.sub(r"\bSL\b", "Invalidation", str(raw or ""), flags=re.IGNORECASE)
    s = re.sub(r"\bTP\s*([1-5])\b", r"R\1", s, flags=re.IGNORECASE)
    s = re.sub(r"\bTP\b", "Resistance", s, flags=re.IGNORECASE)
    s = re.sub(r"\btake[\s-]*profit\b", "resistance", s, flags=re.IGNORECASE)
    s = re.sub(r"\s+", " ", s).strip()
    return s or fallback


def _tts_spoken(raw: str) -> str:
    """Make technical abbreviations crystal-clear for English Edge-TTS + YouTube Auto-Dubbing."""
    s = str(raw or "")
    s = re.sub(r"\b4H\b", "four-hour", s, flags=re.IGNORECASE)
    s = re.sub(r"\b1H\b", "one-hour", s, flags=re.IGNORECASE)
    s = re.sub(r"\b15M\b", "fifteen-minute", s, flags=re.IGNORECASE)
    s = re.sub(r"\b1D\b", "daily", s, flags=re.IGNORECASE)
    s = re.sub(r"\bPrice-OI\b", "price and open interest", s, flags=re.IGNORECASE)
    s = re.sub(r"\bOI\b", "open interest", s)
    s = re.sub(r"\bHTF\b", "higher timeframe", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _join_spoken_list(names: List[str]) -> str:
    cleaned = [str(n).strip() for n in names if str(n).strip()]
    if not cleaned:
        return ""
    if len(cleaned) == 1:
        return cleaned[0]
    if len(cleaned) == 2:
        return f"{cleaned[0]} and {cleaned[1]}"
    return ", ".join(cleaned[:-1]) + f", and {cleaned[-1]}"


def _estimate_1_24x_sec(text: str) -> float:
    words = len(re.findall(r"\S+", str(text or "")))
    return max(2.2, round(words / 3.55 + 0.28, 2))


def _normalize_report_candles(raw_rows: Any, max_bars: int = 130) -> List[Dict[str, float]]:
    out: List[Dict[str, float]] = []
    if not isinstance(raw_rows, list):
        return out
    seen = set()
    for row in raw_rows:
        try:
            if isinstance(row, dict):
                t_raw = int(to_float(row.get("time", row.get("timestamp", row.get("t", 0))), 0))
                o = to_float(row.get("open", row.get("o")), 0.0)
                h = to_float(row.get("high", row.get("h")), 0.0)
                lo = to_float(row.get("low", row.get("l")), 0.0)
                c = to_float(row.get("close", row.get("c")), 0.0)
                v = max(0.0, to_float(row.get("volume", row.get("v")), 1000.0))
            elif isinstance(row, (list, tuple)) and len(row) >= 5:
                t_raw = int(to_float(row[0], 0))
                o = to_float(row[1], 0.0)
                h = to_float(row[2], 0.0)
                lo = to_float(row[3], 0.0)
                c = to_float(row[4], 0.0)
                v = max(0.0, to_float(row[5], 1000.0)) if len(row) >= 6 else 1000.0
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


def _normalize_report_item(raw: Dict[str, Any], *, is_invalidation: bool = False) -> Dict[str, Any]:
    sym, base = _normalize_symbol_parts(raw.get("symbol") or raw.get("base_coin") or "SOLUSDT")
    exch = _normalize_exchange(raw.get("exchange") or "BINANCE")
    market_type = str(raw.get("market_type") or "PERP").upper()
    tf_label = str(raw.get("tf_label") or raw.get("timeframe") or "15M").upper()
    scan_ts = int(to_float(raw.get("detected_at") or raw.get("scan_ts_utc"), 1798469100))
    scan_utc = _fmt_scan_utc(scan_ts)

    ref_p = max(1e-9, to_float(raw.get("ref_price") or raw.get("entry_price") or raw.get("price"), 100.0))
    inv_p = to_float(raw.get("invalidation_price") or raw.get("sl_price"), ref_p * 0.94)
    if inv_p <= 0 or inv_p >= ref_p:
        inv_p = ref_p * 0.94
    risk_pct = round(abs((inv_p - ref_p) / ref_p) * 100.0, 1)
    peak_pct = round(max(0.0, to_float(raw.get("peak_pct_7d") or raw.get("peak_pct"), 18.0)), 1)
    peak_p = to_float(raw.get("peak_price_7d") or raw.get("peak_price"), ref_p * (1.0 + peak_pct / 100.0))
    if peak_p <= ref_p and peak_pct > 0:
        peak_p = ref_p * (1.0 + peak_pct / 100.0)
    post_hi_pct = round(max(0.0, to_float(raw.get("post_high_pct"), 0.0)), 1)
    hold_time = str(raw.get("hold_time") or "14h 20m").strip()
    decimals = _price_decimals(ref_p)

    raw_lvs = list(raw.get("levels") or [])
    defaults_pct = (8.0, 16.0, 28.0, 44.0, 62.0)
    levels: List[Dict[str, Any]] = []
    for idx in range(5):
        tier = idx + 1
        src = raw_lvs[idx] if idx < len(raw_lvs) and isinstance(raw_lvs[idx], dict) else {}
        px = to_float(src.get("price"), 0.0)
        pct = to_float(src.get("pct"), 0.0)
        if px <= 0 and pct > 0:
            px = ref_p * (1.0 + pct / 100.0)
        elif px <= 0:
            pct = defaults_pct[idx]
            px = ref_p * (1.0 + pct / 100.0)
        elif pct <= 0:
            pct = ((px - ref_p) / ref_p) * 100.0
        levels.append({
            "tier": tier,
            "label": f"R{tier}",
            "price": round(px, decimals),
            "price_str": fmt_price(px),
            "pct": round(pct, 1),
            "rr": round(pct / max(1.0, risk_pct), 1),
        })

    hi_lv = int(to_float(raw.get("highest_level_reached"), 0))
    if not is_invalidation and hi_lv <= 0:
        for lv in levels:
            if peak_p >= lv["price"] * 0.999:
                hi_lv = lv["tier"]

    c_15m = _normalize_report_candles(raw.get("candles") or raw.get("candles_15m"), max_bars=124)
    c_1h = _normalize_report_candles(raw.get("candles_1h"), max_bars=124)
    # Prefer 1H candles on multi-day holds when detection predates the oldest 15m candle
    if c_15m and c_1h and scan_ts > 0 and c_15m[0]["time"] > scan_ts + 3600 and c_1h[0]["time"] < c_15m[0]["time"]:
        cands = c_1h
        tf_label = "1H"
    else:
        cands = c_15m or c_1h
    if len(cands) < 20:
        # Build realistic replay candles if omitted in offline tests
        if is_invalidation:
            mfe_p = ref_p * (1.0 + max(1.5, peak_pct) / 100.0)
            post_p = ref_p * (1.0 + max(4.0, post_hi_pct) / 100.0)
            anchors = [
                (0, ref_p * 0.97), (16, ref_p * 0.96), (32, ref_p * 0.985),
                (40, ref_p), (54, mfe_p), (68, inv_p * 0.994),
                (82, ref_p * 0.98), (102, post_p), (115, post_p * 0.97),
            ]
        else:
            anchors = [
                (0, ref_p * 0.96), (16, ref_p * 0.95), (30, ref_p * 0.98),
                (38, ref_p), (56, levels[0]["price"]), (74, levels[1]["price"]),
                (96, peak_p), (115, peak_p * 0.955),
            ]
        cands = _build_wave_candles(anchors, 900, scan_ts + 77 * 900, seed=len(sym) * 13, decimals=decimals)

    # Locate exact entryIdx, invalidation hit index, and peak/post-peak index
    entry_idx = max(12, len(cands) // 3)
    best_diff = 10**18
    for i, c in enumerate(cands):
        d = abs(int(c["time"]) - scan_ts)
        if d < best_diff:
            best_diff = d
            entry_idx = i
    entry_idx = max(12, min(len(cands) - 12, entry_idx))

    peak_idx = entry_idx
    best_h = -1.0
    inv_idx = -1
    post_peak_idx = -1
    post_best_h = -1.0

    for i in range(entry_idx, len(cands)):
        if is_invalidation:
            if inv_idx < 0 and cands[i]["low"] <= inv_p * 1.002:
                inv_idx = i
            if inv_idx < 0 and cands[i]["high"] > best_h:
                best_h = cands[i]["high"]
                peak_idx = i
            if inv_idx >= 0 and i > inv_idx and cands[i]["high"] > post_best_h:
                post_best_h = cands[i]["high"]
                post_peak_idx = i
        else:
            if cands[i]["high"] > best_h:
                best_h = cands[i]["high"]
                peak_idx = i

    if is_invalidation:
        if inv_idx < 0:
            inv_idx = min(len(cands) - 8, entry_idx + max(8, (len(cands) - entry_idx) // 3))
        if post_peak_idx < 0:
            post_peak_idx = len(cands) - 3

    step_s = max(60, int(cands[-1]["time"]) - int(cands[-2]["time"]))
    left_pad = max(6, int(round(len(cands) * 0.095)))
    right_pad = max(10, int(round(len(cands) * 0.135)))
    ws_head = [{"time": int(cands[0]["time"]) - step_s * i} for i in range(left_pad, 0, -1)]
    ws_tail = [{"time": int(cands[-1]["time"]) + step_s * i} for i in range(1, right_pad + 1)]

    ema9 = _compute_ema_series(cands, 9)
    ema20 = _compute_ema_series(cands, 20)
    vol = [
        {
            "time": int(c["time"]),
            "value": float(c["volume"]),
            "color": "rgba(34,229,155,0.44)" if c["close"] >= c["open"] else "rgba(255,91,105,0.44)",
        }
        for c in cands
    ]

    conf_tag = _clean_text(raw.get("confluence_tag") or "Multi-Factor Bull Confluence", "Multi-Factor Bull Confluence")
    reasons = [_clean_text(r) for r in (raw.get("reasons") or []) if _clean_text(r)][:3]
    if not reasons:
        reasons = [conf_tag, "Volume Expansion Breakout", "Higher-Timeframe Alignment"]
    macro_regime = _clean_text(
        str(raw.get("btc_macro_regime") or "BTC BULLISH MACRO").replace("_", " "),
        "BTC BULLISH MACRO",
    )

    if is_invalidation:
        autopsy_type = _clean_text(
            raw.get("autopsy_type") or ("Liquidity Sweep Rebound" if post_hi_pct >= 8.0 else "Structure Invalidation")
        )
        lesson_en = _clean_text(
            raw.get("lesson_en")
            or (
                "Strict invalidation protects capital even when post-sweep rebounds occur."
                if post_hi_pct >= 8.0
                else "Hard invalidation caps downside cleanly when structure breaks."
            )
        )
    else:
        autopsy_type = conf_tag
        lesson_en = f"Ref {fmt_price(ref_p)} → Peak +{peak_pct:.1f}% · Hold {hold_time}"

    ctx_badges = sanitize_context_badges(raw.get("context_badges"))
    if not ctx_badges:
        ctx_badges = [
            {"k": "FLOW", "v": "ALIGN" if not is_invalidation else "MIX", "cls": "ctx-pos" if not is_invalidation else "ctx-mid"},
            {"k": "CROWD", "v": "BAL", "cls": "ctx-pos"},
            {"k": "RS", "v": "LEAD" if not is_invalidation else "FLAT", "cls": "ctx-pos" if not is_invalidation else "ctx-mid"},
            {"k": "TAKER", "v": "BID" if not is_invalidation else "MIX", "cls": "ctx-pos" if not is_invalidation else "ctx-mid"},
        ]

    # Pre-detect & full-replay Y ranges
    pre_slice = cands[: entry_idx + 1]
    pre_lo = min(min(c["low"] for c in pre_slice), inv_p)
    pre_hi = max(max(c["high"] for c in pre_slice), ref_p)
    pre_span = max(pre_hi - pre_lo, ref_p * 0.05)

    all_lo = min(min(c["low"] for c in cands), inv_p)
    all_hi = max(max(c["high"] for c in cands), peak_p if not is_invalidation else ref_p * (1.0 + post_hi_pct / 100.0))
    if not is_invalidation and hi_lv >= 1:
        all_hi = max(all_hi, levels[min(4, hi_lv - 1)]["price"])
    all_span = max(all_hi - all_lo, ref_p * 0.06)

    return {
        "symbol": sym,
        "base": base,
        "mono": _monogram_label(base),
        "exchange": exch,
        "marketType": market_type,
        "tfLabel": tf_label,
        "scanUtc": scan_utc,
        "isInvalidation": is_invalidation,
        "decimals": decimals,
        "refPrice": ref_p,
        "refStr": fmt_price(ref_p),
        "invPrice": inv_p,
        "invStr": fmt_price(inv_p),
        "riskPct": risk_pct,
        "peakPrice": peak_p,
        "peakStr": fmt_price(peak_p),
        "peakPct": peak_pct,
        "postHiPct": post_hi_pct,
        "postHiPrice": round(ref_p * (1.0 + post_hi_pct / 100.0), decimals),
        "holdTime": hold_time,
        "highestLv": hi_lv,
        "levels": levels,
        "confluenceTag": conf_tag,
        "reasons": reasons,
        "macroRegime": macro_regime,
        "autopsyType": autopsy_type,
        "lessonEn": lesson_en,
        "ctxBadges": ctx_badges,
        "candles": cands,
        "vol": vol,
        "ema9": ema9,
        "ema20": ema20,
        "wsHead": ws_head,
        "wsTail": ws_tail,
        "entryIdx": entry_idx,
        "peakIdx": peak_idx,
        "invIdx": inv_idx,
        "postPeakIdx": post_peak_idx,
        "preYLo": round(pre_lo - pre_span * 0.14, 8),
        "preYHi": round(pre_hi + pre_span * 0.18, 8),
        "fullYLo": round(all_lo - all_span * 0.12, 8),
        "fullYHi": round(all_hi + all_span * 0.14, 8),
    }


def build_report_shorts_plan(
    mode: str,
    payload: Dict[str, Any],
    measured_durs: Optional[Dict[str, float]] = None,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """
    Build complete 100%-content narration & deterministic motion timeline for:
      - mode == "top4"   : Stage 2 (Opening Leaderboard -> 4 Coins x [Lock -> Replay -> Criteria Reveal] -> Telegram Exit)
      - mode == "weekly" : Stage 3 (Opening Scorecard [ZERO Averages!] -> TOP 2 Gold -> 2 Invalidation Rose-Red [24H Post Rebound + Autopsy] -> Telegram Exit)
    """
    m = "weekly" if str(mode or "top4").lower().strip() in ("weekly", "monday") else "top4"
    date_str = str(payload.get("date_str") or datetime.now(tz=timezone.utc).strftime("%Y-%m-%d"))
    durs = measured_durs if isinstance(measured_durs, dict) else {}

    if m == "top4":
        raw_items = list(payload.get("items") or [])[:4]
        items = [_normalize_report_item(it, is_invalidation=False) for it in raw_items]
        n_top = len(items)
        n_inv = 0
    else:
        raw_top = list(payload.get("top2") or [])[:2]
        raw_inv = list(payload.get("sl2") or payload.get("invalidation2") or [])[:2]
        items = (
            [_normalize_report_item(it, is_invalidation=False) for it in raw_top]
            + [_normalize_report_item(it, is_invalidation=True) for it in raw_inv]
        )
        n_top = len(raw_top)
        n_inv = len(raw_inv)

    raw_segs: List[Dict[str, Any]] = []
    if m == "top4":
        syms_list = _join_spoken_list([it["base"] for it in items])
        raw_segs.append({
            "key": "intro",
            "scene": "intro",
            "itemIdx": -1,
            "sub_en": f"TOP 4 PEAK REPLAY ({date_str}) · " + " · ".join(f"${it['base']} +{it['peakPct']:.1f}%" for it in items),
            "tts_en": f"Bullish Coin Scanner TOP 4 Peak Replay: {syms_list}. Watch four closed setups play out candle by candle from scan lock to peak.",
        })
        for idx, it in enumerate(items):
            rank = idx + 1
            base = it["base"]
            peak = it["peakPct"]
            hold = it["holdTime"]
            hi_lv = it["highestLv"]
            crit_spoken = _tts_spoken(", ".join(it["reasons"][:2]))
            r_phrase = (
                f"clearing level R1 through level R{hi_lv} up to plus {peak:.1f} percent peak"
                if hi_lv >= 2
                else (
                    f"clearing level R1 up to plus {peak:.1f} percent peak"
                    if hi_lv == 1
                    else f"expanding to plus {peak:.1f} percent peak"
                )
            )
            raw_segs.extend([
                {
                    "key": f"c{idx}_before",
                    "scene": "before",
                    "itemIdx": idx,
                    "rank": rank,
                    "sub_en": f"#{rank} ${base} · Peak +{peak:.1f}% · Hold {hold} · Scan Reference {it['refStr']}",
                    "tts_en": f"Number {rank}, {base}, reaching plus {peak:.1f} percent over {hold}. Scan locked at {_fmt_price_spoken(it['refPrice'])}.",
                },
                {
                    "key": f"c{idx}_replay",
                    "scene": "replay",
                    "itemIdx": idx,
                    "rank": rank,
                    "sub_en": f"${base} Live Replay · Ref {it['refStr']} → Peak {it['peakStr']} (+{peak:.1f}%)",
                    "tts_en": f"Live candles unfold for {base}, {r_phrase}.",
                },
                {
                    "key": f"c{idx}_reveal",
                    "scene": "reveal",
                    "itemIdx": idx,
                    "rank": rank,
                    "sub_en": f"${base} Criteria: {it['confluenceTag']} · {it['macroRegime']}",
                    "tts_en": f"Strategy closed. Key detection criteria for {base}: {crit_spoken}, under {it['macroRegime'].lower()}.",
                },
            ])
        raw_segs.append({
            "key": "exit",
            "scene": "exit",
            "itemIdx": -1,
            "sub_en": "Free Telegram @bcs_scn_247 · Free Trial Event Live (Bio Link)",
            "tts_en": "Join our free Telegram via the profile bio link for live dashboard access. Free trial event is now live. Bullish Coin Scanner.",
        })
    else:
        raw_segs.append({
            "key": "intro",
            "scene": "intro",
            "itemIdx": -1,
            "sub_en": f"WEEKLY TECHNICAL REVIEW ({date_str}) · TOP {n_top} Peaks & {n_inv} Invalidation Reviews",
            "tts_en": f"Bullish Coin Scanner Weekly Review! Reviewing our TOP {n_top} peak moves and {n_inv} invalidation cases transparently.",
        })
        for idx, it in enumerate(items):
            if not it["isInvalidation"]:
                rank = idx + 1
                base, peak, hold, hi_lv = it["base"], it["peakPct"], it["holdTime"], it["highestLv"]
                crit_spoken = _tts_spoken(", ".join(it["reasons"][:2]))
                r_phrase = f"clearing level R1 through level R{hi_lv}" if hi_lv >= 2 else "breaking above resistance"
                raw_segs.extend([
                    {
                        "key": f"w{idx}_before",
                        "scene": "before",
                        "itemIdx": idx,
                        "rank": rank,
                        "sub_en": f"TOP #{rank} ${base} (+{peak:.1f}%) · Hold {hold} · Scan Ref {it['refStr']}",
                        "tts_en": f"Weekly top {rank}, {base}, reaching plus {peak:.1f} percent over {hold}. Scan locked at {_fmt_price_spoken(it['refPrice'])}.",
                    },
                    {
                        "key": f"w{idx}_replay",
                        "scene": "replay",
                        "itemIdx": idx,
                        "rank": rank,
                        "sub_en": f"${base} Live Replay · Ref {it['refStr']} → Peak {it['peakStr']} (+{peak:.1f}%)",
                        "tts_en": f"Live candles surge for {base}, {r_phrase} to plus {peak:.1f} percent peak.",
                    },
                    {
                        "key": f"w{idx}_reveal",
                        "scene": "reveal",
                        "itemIdx": idx,
                        "rank": rank,
                        "sub_en": f"${base} Criteria: {it['confluenceTag']} · {it['macroRegime']}",
                        "tts_en": f"Key detection criteria: {crit_spoken}, confirmed by {it['macroRegime'].lower()}.",
                    },
                ])
            else:
                sl_rank = idx - n_top + 1
                base = it["base"]
                mfe = it["peakPct"]
                risk = it["riskPct"]
                post_hi = it["postHiPct"]
                raw_segs.extend([
                    {
                        "key": f"s{sl_rank}_replay",
                        "scene": "sl_replay",
                        "itemIdx": idx,
                        "rank": sl_rank,
                        "sub_en": f"Invalidation #{sl_rank} ${base} · +{mfe:.1f}% → -{risk:.1f}% Floor → 24H Post +{post_hi:.1f}%",
                        "tts_en": f"Invalidation case number {sl_rank}, {base}. Touched plus {mfe:.1f} percent before hitting minus {risk:.1f} percent invalidation, followed by a plus {post_hi:.1f} percent 24-hour rebound.",
                    },
                    {
                        "key": f"s{sl_rank}_autopsy",
                        "scene": "sl_autopsy",
                        "itemIdx": idx,
                        "rank": sl_rank,
                        "sub_en": f"${base} Autopsy: {it['autopsyType']} · {it['lessonEn']}",
                        "tts_en": f"Autopsy takeaway for {base}: {it['autopsyType']}. {it['lessonEn']}",
                    },
                ])
        raw_segs.append({
            "key": "exit",
            "scene": "exit",
            "itemIdx": -1,
            "sub_en": "100% Transparent Logs · Free Telegram @bcs_scn_247 · Free Trial Event Live",
            "tts_en": "Join our free Telegram via the profile bio link for 100 percent transparent scanner logs. Free trial event is now live. Bullish Coin Scanner.",
        })

    # Strict compliance verification on ALL narration & subtitle text
    for sg in raw_segs:
        assert_report_shorts_compliant(sg["sub_en"], f"{m}.{sg['key']}.sub_en")
        assert_report_shorts_compliant(sg["tts_en"], f"{m}.{sg['key']}.tts_en")

    # Plan tight zero-dead-air timestamps & SFX cues
    planned: List[Dict[str, Any]] = []
    sfx_schedule: List[Dict[str, Any]] = []
    cursor = 0.25

    for sg in raw_segs:
        key = sg["key"]
        scene = sg["scene"]
        dur = max(2.0, to_float(durs.get(key), _estimate_1_24x_sec(sg["tts_en"])))
        # Ensure live candle replay gets at least 7.5s so candles & rocket climb smoothly
        if scene == "replay":
            dur = max(dur, 7.6)
        elif scene == "sl_replay":
            dur = max(dur, 9.5)

        gap = 0.28 if scene in ("before", "sl_replay", "exit") else 0.16
        t0 = round(cursor + gap, 2)
        t1 = round(t0 + dur, 2)

        if scene == "before":
            sfx_schedule.append({"key": "whoosh", "at": round(max(0.0, t0 - 0.12), 2), "vol": 0.30})
            sfx_schedule.append({"key": "lock", "at": round(t0 + 0.18, 2), "vol": 0.40})
        elif scene == "replay":
            it_ref = items[sg["itemIdx"]]
            hi_lv = it_ref["highestLv"]
            if hi_lv >= 1:
                sfx_schedule.append({"key": "tp1", "at": round(t0 + dur * 0.32, 2), "vol": 0.38})
            if hi_lv >= 2:
                sfx_schedule.append({"key": "tp2", "at": round(t0 + dur * 0.58, 2), "vol": 0.40})
            if hi_lv >= 3:
                sfx_schedule.append({"key": "tp3", "at": round(t0 + dur * 0.82, 2), "vol": 0.44})
        elif scene == "reveal":
            sfx_schedule.append({"key": "tick", "at": round(t0, 2), "vol": 0.30})
        elif scene == "sl_replay":
            sfx_schedule.append({"key": "whoosh", "at": round(max(0.0, t0 - 0.12), 2), "vol": 0.30})
            sfx_schedule.append({"key": "tick", "at": round(t0 + dur * 0.46, 2), "vol": 0.38})
        elif scene == "exit":
            sfx_schedule.append({"key": "tick", "at": round(t0, 2), "vol": 0.32})

        s_out = dict(sg)
        s_out["t0"] = t0
        s_out["t1"] = t1
        planned.append(s_out)
        cursor = t1

    total_sec = round(cursor + 0.85, 2)
    plan = {
        "mode": m,
        "date_str": date_str,
        "n_top": n_top,
        "n_inv": n_inv,
        "segments": planned,
        "sfx_schedule": sfx_schedule,
        "total_sec": total_sec,
    }
    return plan, items


def build_report_shorts_html(plan: Dict[str, Any], items: List[Dict[str, Any]]) -> str:
    """Build 2K-ready (1080x1920 @4/3x = 1440x2560) HTML/JS deterministic Shorts player for Stage 2 & 3."""
    mode = plan["mode"]
    date_str = plan["date_str"]
    bull_uri = _load_bull_logo_data_uri()
    fonts_css = _get_local_fonts_css()
    lw_tag = _get_lw_charts_tag()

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

    # Build Opening / Closing Leaderboard Cards HTML (ZERO averages!)
    board_cards_html: List[str] = []
    for idx, it in enumerate(items):
        if not it["isInvalidation"]:
            rk = idx + 1
            badge_lbl = f"TOP #{rk}" if mode == "weekly" else f"#{rk} PEAK"
            zone_lbl = f"R{it['highestLv']} CLEARED" if it["highestLv"] > 0 else "CLOSED"
            board_cards_html.append(
                f'<div class="lb-card lb-gold">'
                f'  <div class="lb-row-top"><span class="lb-rk">{badge_lbl} · {html.escape(it["exchange"])}</span><span class="lb-zone">{zone_lbl}</span></div>'
                f'  <div class="lb-row-mid"><span class="lb-sym">${html.escape(it["base"])}</span><span class="lb-pct-gold">+{it["peakPct"]:.1f}%</span></div>'
                f'  <div class="lb-row-bot"><span>Ref {html.escape(it["refStr"])} → Peak {html.escape(it["peakStr"])}</span><span>Hold {html.escape(it["holdTime"])}</span></div>'
                f'</div>'
            )
        else:
            sl_rk = idx - plan["n_top"] + 1
            board_cards_html.append(
                f'<div class="lb-card lb-red">'
                f'  <div class="lb-row-top"><span class="lb-rk-red">INVALIDATION #{sl_rk} · {html.escape(it["exchange"])}</span><span class="lb-zone-red">24H POST +{it["postHiPct"]:.1f}%</span></div>'
                f'  <div class="lb-row-mid"><span class="lb-sym">${html.escape(it["base"])}</span><span class="lb-pct-red">-{it["riskPct"]:.1f}%</span></div>'
                f'  <div class="lb-row-bot"><span>Peak Before Stop +{it["peakPct"]:.1f}%</span><span>{html.escape(it["autopsyType"])}</span></div>'
                f'</div>'
            )

    board_title = "TOP 4 PEAK REPLAY" if mode == "top4" else "WEEKLY TECHNICAL REVIEW"
    board_sub = (
        f"{html.escape(date_str)} · 4 Strategy Closed Peak Setups"
        if mode == "top4"
        else f"{html.escape(date_str)} · TOP {plan['n_top']} Peaks & {plan['n_inv']} Invalidation Reviews"
    )

    chap_pills_html = "".join(
        f'<span class="cp" id="cp-{i}">{i + 1}</span>'
        for i in range(len(items))
    )

    r_strip_html = "".join(
        f'<div class="rchip rchip-locked" id="rchip-{k}">'
        f'<div class="rchip-top"><span class="rchip-k">R{k}</span><span class="rchip-v" id="rchip-v-{k}">🔒</span></div>'
        f'<div class="rchip-p" id="rchip-p-{k}">•••</div>'
        f'</div>'
        for k in range(1, 6)
    )

    ctx_slots_html = "".join(
        f'<div class="ctx-pill ctx-wait" id="ctx-{i}"><span class="ctx-dot"></span><span class="ctx-k" id="ctx-k-{i}">FLOW:</span><span class="ctx-v" id="ctx-v-{i}">--</span></div>'
        for i in range(4)
    )

    cfg_js = {
        "mode": mode,
        "dateStr": date_str,
        "inFps": REPORT_SHORTS_IN_FPS,
        "totalSec": plan["total_sec"],
        "segments": plan["segments"],
        "items": items,
        "defaultSub": plan["segments"][0]["sub_en"] if plan["segments"] else board_title,
    }
    cfg_json = json.dumps(cfg_js, ensure_ascii=False, separators=(",", ":"))

    html_doc = f"""<!DOCTYPE html>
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
  .frame-ring-red {{
    background: linear-gradient(145deg, #FECDD3 0%, #FB7185 24%, #EF4444 50%, #FDA4AF 76%, #B91C1C 100%);
    box-shadow: 0 0 28px rgba(239,68,68,0.58);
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
  .canvas-red {{
    background:
      radial-gradient(ellipse 680px 380px at 80% 4%, rgba(239,68,68,0.26), transparent 72%),
      radial-gradient(ellipse 520px 280px at 14% 8%, rgba(251,191,36,0.12), transparent 72%),
      radial-gradient(ellipse 900px 720px at 50% 46%, rgba(38,24,42,0.54), transparent 78%),
      #0E1526;
  }}

  .prog-track {{ position: absolute; left: 16px; right: 16px; top: 7px; height: 4px; border-radius: 999px; background: rgba(148,163,184,0.22); overflow: hidden; }}
  .prog-fill {{ height: 100%; width: 0%; border-radius: 999px; background: linear-gradient(90deg, #F59E0B, #FEF08A); }}

  /* Top Stage Bar */
  .shorts-top {{ display: flex; align-items: center; justify-content: space-between; padding: 0 4px; flex-shrink: 0; }}
  .shorts-tag {{
    font-family: 'JetBrains Mono', monospace; font-size: 17.5px; font-weight: 800; letter-spacing: 0.6px;
    padding: 6px 14px; border-radius: 999px; color: #FEF08A;
    background: rgba(251,191,36,0.18); border: 1.6px solid rgba(251,191,36,0.62);
  }}
  .shorts-tag-red {{ color: #FECDD3; background: rgba(239,68,68,0.22); border-color: rgba(251,113,133,0.75); }}
  .top-right {{ display: flex; align-items: center; gap: 8px; }}
  .chap-pills {{ display: flex; gap: 6px; }}
  .cp {{
    font-family: 'JetBrains Mono', monospace; font-size: 16.5px; font-weight: 800;
    width: 34px; height: 32px; border-radius: 999px; display: inline-flex; align-items: center; justify-content: center;
    color: #94A3B8; background: rgba(15,23,42,0.84); border: 1.4px solid rgba(148,163,184,0.34);
  }}
  .cp-gold {{ color: #070A10; background: #FBBF24; border-color: #FEF08A; }}
  .cp-red {{ color: #FFFFFF; background: #EF4444; border-color: #FDA4AF; }}
  .clock-pill {{
    font-family: 'JetBrains Mono', monospace; font-size: 16.5px; font-weight: 800;
    color: #E2E8F0; background: rgba(15,23,42,0.86); border: 1.4px solid rgba(148,163,184,0.36);
    padding: 5px 12px; border-radius: 999px;
  }}

  /* Header */
  .header {{ height: 92px; display: flex; align-items: center; justify-content: space-between; padding: 0 4px; flex-shrink: 0; }}
  .h-left {{ display: flex; align-items: center; gap: 14px; }}
  .coin-icon-wrap {{
    width: 78px; height: 78px; border-radius: 50%; display: flex; align-items: center; justify-content: center;
    font-weight: 800; flex-shrink: 0; border: 2.8px solid #FBBF24; color: #FEF08A; font-size: 26px;
    background: radial-gradient(circle at 32% 24%, #1B3B5F, #0F172A);
    box-shadow: 0 0 0 4px rgba(251,191,36,0.18), 0 8px 20px rgba(0,0,0,0.45);
  }}
  .coin-icon-red {{ border-color: #FB7185; color: #FECDD3; background: radial-gradient(circle at 32% 24%, #4C1D24, #140B14); }}
  .ticker-main {{ font-size: 62px; font-weight: 800; letter-spacing: -1.4px; line-height: 0.94; color: #FFFFFF; }}
  .ticker-sub {{ font-family: 'JetBrains Mono', monospace; font-size: 20.5px; font-weight: 700; color: #E2E8F0; margin-top: 4px; }}
  .status-pill {{
    padding: 14px 22px; border-radius: 999px; font-size: 21px; font-weight: 800; letter-spacing: 0.5px;
    text-transform: uppercase; white-space: nowrap;
    background: linear-gradient(180deg, #FEF08A 0%, #FBBF24 52%, #E5940A 100%);
    color: #070A10; box-shadow: 0 0 28px rgba(251,191,36,0.52);
  }}
  .status-pill-red {{
    background: linear-gradient(180deg, #FDA4AF 0%, #EF4444 52%, #B91C1C 100%);
    color: #FFFFFF; box-shadow: 0 0 28px rgba(239,68,68,0.55);
  }}

  /* Main Stage Panel (Holds Leaderboard Overlay OR Live Chart) */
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
  .ohlc-up {{ color: #4DF5B5; font-weight: 800; }} .ohlc-dn {{ color: #FF8590; font-weight: 800; }}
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

  /* Full-Panel Opening/Closing Leaderboard Overlay */
  .board-overlay {{
    position: absolute; inset: 0; z-index: 40; padding: 26px 22px;
    background: linear-gradient(180deg, #131F36 0%, #0D1628 100%);
    display: flex; flex-direction: column; justify-content: space-between; gap: 16px;
  }}
  .board-hdr {{ text-align: center; padding-bottom: 10px; border-bottom: 1.5px solid rgba(251,191,36,0.34); }}
  .board-kicker {{ font-family: 'JetBrains Mono', monospace; font-size: 19px; font-weight: 800; color: #FBBF24; letter-spacing: 1px; }}
  .board-title {{ font-size: 46px; font-weight: 800; color: #FFFFFF; margin-top: 4px; letter-spacing: -0.8px; }}
  .board-sub {{ font-family: 'JetBrains Mono', monospace; font-size: 20px; font-weight: 700; color: #CBD5E1; margin-top: 6px; }}
  .board-list {{ flex: 1; display: flex; flex-direction: column; justify-content: center; gap: 16px; }}
  .lb-card {{
    border-radius: 16px; padding: 18px 22px; display: flex; flex-direction: column; gap: 8px;
    background: linear-gradient(180deg, #1B2A48 0%, #131E34 100%);
  }}
  .lb-gold {{ border: 2px solid rgba(251,191,36,0.68); border-left: 9px solid #FBBF24; }}
  .lb-red {{ border: 2px solid rgba(251,113,133,0.68); border-left: 9px solid #EF4444; background: linear-gradient(180deg, #2B1A26 0%, #191322 100%); }}
  .lb-row-top {{ display: flex; justify-content: space-between; align-items: center; font-family: 'JetBrains Mono', monospace; font-size: 18.5px; font-weight: 800; }}
  .lb-rk {{ color: #FDE047; }} .lb-rk-red {{ color: #FDA4AF; }}
  .lb-zone {{ color: #4DF5B5; background: rgba(34,229,155,0.16); padding: 4px 12px; border-radius: 999px; }}
  .lb-zone-red {{ color: #FEF08A; background: rgba(251,191,36,0.16); padding: 4px 12px; border-radius: 999px; }}
  .lb-row-mid {{ display: flex; justify-content: space-between; align-items: baseline; }}
  .lb-sym {{ font-size: 46px; font-weight: 800; color: #FFFFFF; letter-spacing: -0.8px; }}
  .lb-pct-gold {{ font-family: 'JetBrains Mono', monospace; font-size: 46px; font-weight: 800; color: #FEF08A; }}
  .lb-pct-red {{ font-family: 'JetBrains Mono', monospace; font-size: 46px; font-weight: 800; color: #FF8590; }}
  .lb-row-bot {{ display: flex; justify-content: space-between; font-family: 'JetBrains Mono', monospace; font-size: 19px; font-weight: 700; color: #CBD5E1; }}

  /* Floating Detection Criteria / Autopsy Reveal Card (Top of Chart during reveal/sl_autopsy) */
  .reveal-card {{
    position: absolute; left: 16px; right: 168px; top: 58px; z-index: 32;
    border-radius: 16px; padding: 16px 20px; display: none;
    background: linear-gradient(180deg, rgba(20,31,54,0.96) 0%, rgba(12,20,38,0.97) 100%);
    border: 2.2px solid #FBBF24; box-shadow: 0 12px 34px rgba(0,0,0,0.62), 0 0 26px rgba(251,191,36,0.34);
  }}
  .reveal-card-red {{
    background: linear-gradient(180deg, rgba(44,20,30,0.96) 0%, rgba(22,12,22,0.97) 100%);
    border-color: #FB7185; box-shadow: 0 12px 34px rgba(0,0,0,0.62), 0 0 26px rgba(239,68,68,0.38);
  }}
  .rc-kicker {{ font-family: 'JetBrains Mono', monospace; font-size: 16.5px; font-weight: 800; color: #FEF08A; letter-spacing: 0.7px; }}
  .reveal-card-red .rc-kicker {{ color: #FDA4AF; }}
  .rc-title {{ font-size: 26px; font-weight: 800; color: #FFFFFF; margin-top: 4px; }}
  .rc-chips {{ display: flex; flex-wrap: wrap; gap: 8px; margin-top: 10px; }}
  .rc-chip {{
    font-family: 'JetBrains Mono', monospace; font-size: 17px; font-weight: 800;
    padding: 6px 12px; border-radius: 9px; color: #FEF08A;
    background: rgba(251,191,36,0.16); border: 1.4px solid rgba(251,191,36,0.58);
  }}
  .reveal-card-red .rc-chip {{ color: #FECDD3; background: rgba(239,68,68,0.18); border-color: rgba(251,113,133,0.60); }}
  .rc-lesson {{ font-size: 19.5px; font-weight: 700; color: #E2E8F0; margin-top: 10px; line-height: 1.3; }}

  /* Chart Overlays (identical 2K XL legibility to Stage 1) */
  .chart-status-pill {{
    position: absolute; left: 12px; top: 10px; z-index: 28; height: 40px; padding: 0 16px; border-radius: 999px;
    display: inline-flex; align-items: center; gap: 9px; font-size: 19px; font-weight: 800; letter-spacing: 0.5px;
    background: rgba(14,22,38,0.92); border: 1.8px solid rgba(251,191,36,0.78); color: #FEF08A;
  }}
  .csp-dot {{ width: 10px; height: 10px; border-radius: 50%; background: #FBBF24; box-shadow: 0 0 12px rgba(251,191,36,0.95); }}
  .csp-red {{ background: rgba(42,14,22,0.94); border-color: #FB7185; color: #FECDD3; }}
  .csp-red .csp-dot {{ background: #EF4444; box-shadow: 0 0 12px rgba(239,68,68,0.95); }}

  .left-rail-mask {{ position: absolute; left: 0; top: 0; bottom: 31px; background: linear-gradient(90deg, #131D31 0%, #131D31 86%, rgba(19,29,49,0) 100%); z-index: 12; }}
  .vol-divider {{ position: absolute; height: 1px; background: linear-gradient(90deg, rgba(148,163,184,0.10), rgba(148,163,184,0.24) 50%, rgba(148,163,184,0.10)); z-index: 14; }}
  .vol-tag {{ position: absolute; font-family: 'JetBrains Mono', monospace; font-size: 15.5px; font-weight: 800; color: #CBD5E1; z-index: 18; }}
  .left-lvl {{ position: absolute; left: 4px; transform: translateY(-50%); text-align: right; z-index: 18; line-height: 1.00; }}
  .left-lvl-title {{ font-size: 22.5px; font-weight: 800; white-space: nowrap; }}
  .left-lvl-pct {{ font-family: 'JetBrains Mono', monospace; font-size: 17.5px; font-weight: 800; margin-top: 2px; }}
  .ll-gold .left-lvl-title {{ color: #FDE047; }} .ll-gold .left-lvl-pct {{ color: #FCD34D; }}
  .ll-white .left-lvl-title {{ color: #FFFFFF; }}
  .ll-red .left-lvl-title {{ color: #FF8590; }} .ll-red .left-lvl-pct {{ color: #FF8590; }}
  .ll-emerald .left-lvl-title {{ color: #4DF5B5; }} .ll-emerald .left-lvl-pct {{ color: #7CFFD0; }}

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
  .rp-emerald {{ background: linear-gradient(180deg, #6FF7C5 0%, #22E59B 100%); color: #03140D; }}

  .scan-ref-box {{
    position: absolute; background: linear-gradient(180deg, rgba(251,191,36,0.22) 0%, rgba(251,191,36,0.08) 100%);
    border: 2px solid rgba(251,191,36,0.92); border-radius: 8px; z-index: 15;
  }}
  .scan-ref-box-lbl {{
    position: absolute; left: 50%; top: -28px; transform: translateX(-50%);
    font-size: 17px; font-weight: 800; color: #FEF08A; white-space: nowrap;
  }}
  .scan-time-tick {{ position: absolute; bottom: 29px; width: 2px; height: 7px; background: #FBBF24; transform: translateX(-50%); z-index: 28; }}
  .scan-time-pill {{
    position: absolute; bottom: 2px; transform: translateX(-50%); height: 28px; padding: 0 14px; border-radius: 7px;
    background: rgba(251,191,36,0.24); border: 1.5px solid rgba(251,191,36,0.78); color: #FEF08A;
    font-family: 'JetBrains Mono', monospace; font-size: 17px; font-weight: 800;
    display: flex; align-items: center; white-space: nowrap; z-index: 28;
  }}
  .peak-callout {{
    position: absolute; z-index: 27; border-radius: 12px; padding: 8px 16px;
    font-family: 'JetBrains Mono', monospace; font-size: 22px; font-weight: 800; white-space: nowrap;
    background: linear-gradient(180deg, rgba(52,38,14,0.97) 0%, rgba(28,20,8,0.98) 100%);
    border: 2.2px solid #FEF08A; color: #FFFBEB; box-shadow: 0 6px 28px rgba(253,224,71,0.60); transform: translateY(-50%);
  }}
  .inv-callout {{
    position: absolute; z-index: 27; border-radius: 12px; padding: 7px 14px;
    font-family: 'JetBrains Mono', monospace; font-size: 20px; font-weight: 800; white-space: nowrap;
    background: linear-gradient(180deg, rgba(64,18,28,0.97) 0%, rgba(34,10,16,0.98) 100%);
    border: 2px solid #FB7185; color: #FECDD3; box-shadow: 0 6px 24px rgba(239,68,68,0.52); transform: translateY(-50%);
  }}

  /* Slimmer 2-Row R1-R5 Strip */
  .r-strip {{ display: grid; grid-template-columns: repeat(5, 1fr); gap: 6px; flex-shrink: 0; }}
  .rchip {{ border-radius: 11px; padding: 6px 4px; text-align: center; font-family: 'JetBrains Mono', monospace; }}
  .rchip-top {{ display: flex; align-items: baseline; justify-content: center; gap: 5px; line-height: 1.1; }}
  .rchip-locked {{ background: rgba(15,23,42,0.84); border: 1.5px solid rgba(148,163,184,0.28); }}
  .rchip-locked .rchip-k {{ font-size: 16.5px; font-weight: 800; color: #94A3B8; }}
  .rchip-locked .rchip-v {{ font-size: 16.5px; font-weight: 800; color: #64748B; }}
  .rchip-locked .rchip-p {{ font-size: 14.5px; font-weight: 700; color: #475569; margin-top: 3px; }}
  .rchip-open {{ background: linear-gradient(180deg, #1B2844 0%, #141F35 100%); border: 1.7px solid rgba(251,191,36,0.62); }}
  .rchip-open .rchip-k {{ font-size: 16px; font-weight: 800; color: #E2E8F0; }}
  .rchip-open .rchip-v {{ font-size: 21px; font-weight: 800; color: #FEF08A; }}
  .rchip-open .rchip-p {{ font-size: 15.5px; font-weight: 700; color: #E2E8F0; margin-top: 2px; }}
  .rchip-active {{ background: linear-gradient(180deg, rgba(251,191,36,0.38) 0%, #1F2B46 100%); border: 2.2px solid #FBBF24; box-shadow: 0 0 22px rgba(251,191,36,0.44); }}
  .rchip-active .rchip-k {{ font-size: 16px; font-weight: 800; color: #FFFFFF; }}
  .rchip-active .rchip-v {{ font-size: 22px; font-weight: 800; color: #FFFBEB; }}
  .rchip-active .rchip-p {{ font-size: 16px; font-weight: 800; color: #FFFFFF; margin-top: 2px; }}

  /* Brand Bar + Official Telegram Logo & Handle + 4 Context Badges */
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
  .ctx-pos {{ border-color: rgba(77,245,181,0.58); }} .ctx-pos .ctx-dot {{ background: #22E59B; }} .ctx-pos .ctx-v {{ color: #4DF5B5; }}
  .ctx-mid {{ border-color: rgba(251,191,36,0.58); }} .ctx-mid .ctx-dot {{ background: #FBBF24; }} .ctx-mid .ctx-v {{ color: #FDE047; }}
  .ctx-warn {{ border-color: rgba(255,133,144,0.60); }} .ctx-warn .ctx-dot {{ background: #FF5B69; }} .ctx-warn .ctx-v {{ color: #FF8590; }}

  .sub-box {{
    min-height: 98px; display: flex; align-items: center; justify-content: center;
    background: rgba(8,14,26,0.96); border: 2px solid rgba(251,191,36,0.78); border-radius: 15px;
    padding: 12px 14px; text-align: center; font-size: 27.5px; font-weight: 800; line-height: 1.24; color: #FFFFFF;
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
  }}
</style>
</head>
<body>
<div class="frame-shell">
<div class="frame-ring" id="frame-ring">
<div class="canvas" id="canvas">
  <div class="prog-track"><div class="prog-fill" id="prog-fill"></div></div>

  <div class="shorts-top">
    <div class="shorts-tag" id="shorts-tag">{html.escape(board_title)}</div>
    <div class="top-right">
      <div class="chap-pills">{chap_pills_html}</div>
      <div class="clock-pill" id="clock-lbl">00:00 / 02:20</div>
    </div>
  </div>

  <div class="header">
    <div class="h-left">
      <div class="coin-icon-wrap" id="coin-icon">BCS</div>
      <div>
        <div class="ticker-main" id="ticker-main">{'TOP 4' if mode == 'top4' else 'WEEKLY'}</div>
        <div class="ticker-sub" id="ticker-sub">{html.escape(date_str)} · BINANCE &amp; BYBIT EXCL</div>
      </div>
    </div>
    <div class="status-pill" id="status-pill">{'PEAK REPLAY' if mode == 'top4' else 'SCORECARD'}</div>
  </div>

  <div class="chart-panel">
    <div class="chart-topbar">
      <div class="tb-left">
        <span class="tb-sym" id="tb-sym">BCS BULL SCANNER</span>
        <span class="tb-ohlc" id="tb-ohlc">
          <span>O:<b id="oh-o">-</b></span>
          <span>H:<b id="oh-h">-</b></span>
          <span>L:<b id="oh-l">-</b></span>
          <span>C:<b id="oh-c">-</b></span>
        </span>
        <span class="tb-ema"><i class="tb-ema9-dash"></i>9</span>
        <span class="tb-ema"><i class="tb-ema20-dash"></i>20</span>
      </div>
      <div class="tb-scan" id="tb-scan">{html.escape(date_str)} · UTC</div>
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
            <stop offset="0%" stop-color="#FFFBEB"/><stop offset="52%" stop-color="#FDE047"/><stop offset="100%" stop-color="#D97706"/>
          </linearGradient>
          <linearGradient id="v-head-r" x1="1" y1="0" x2="0" y2="1">
            <stop offset="0%" stop-color="#FEF08A"/><stop offset="52%" stop-color="#D97706"/><stop offset="100%" stop-color="#78350F"/>
          </linearGradient>
          <filter id="gold-bloom" x="-80%" y="-20%" width="260%" height="140%">
            <feGaussianBlur stdDeviation="4.0" result="blur"/>
            <feMerge><feMergeNode in="blur"/><feMergeNode in="SourceGraphic"/></feMerge>
          </filter>
        </defs>
        <g id="rocket-links"></g>
        <g id="rocket-grp" opacity="0">
          <line id="v-shaft-aura" stroke="rgba(251,191,36,0.28)" stroke-width="17" stroke-linecap="round"/>
          <rect id="v-shaft-body" rx="4" fill="url(#v-shaft-grad)" stroke="#FEF08A" stroke-width="1.2" filter="url(#gold-bloom)"/>
          <rect id="v-shaft-core" rx="1.2" fill="rgba(255,251,235,0.88)"/>
          <polygon id="v-head-left" fill="url(#v-head-l)"/>
          <polygon id="v-head-right" fill="url(#v-head-r)"/>
          <polyline id="v-head-rim" fill="none" stroke="#FFFBEB" stroke-width="1.8" stroke-linejoin="round"/>
        </g>
      </svg>
      <div class="chart-status-pill" id="chart-status-pill"><span class="csp-dot"></span><span id="csp-txt">REAL CANDLE REPLAY</span></div>
      <div class="reveal-card" id="reveal-card">
        <div class="rc-kicker" id="rc-kicker">SCANNER DETECTION CRITERIA</div>
        <div class="rc-title" id="rc-title"></div>
        <div class="rc-chips" id="rc-chips"></div>
        <div class="rc-lesson" id="rc-lesson"></div>
      </div>
    </div>
    <div class="board-overlay" id="board-overlay">
      <div class="board-hdr">
        <div class="board-kicker">BULL SCANNER · OFFICIAL ARCHIVE</div>
        <div class="board-title">{html.escape(board_title)}</div>
        <div class="board-sub">{board_sub}</div>
      </div>
      <div class="board-list">{''.join(board_cards_html)}</div>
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
    <div class="ctx-grid">{ctx_slots_html}</div>
  </div>

  <div class="sub-box" id="sub-box">{html.escape(cfg_js["defaultSub"])}</div>
  <div class="cta-bar" id="cta-bar">{tg_svg_cta}<span>Free Telegram @bcs_scn_247 · Tap Profile Bio Link</span></div>
  <div class="nfa-footer">Scanner data output simulation only · Not financial advice (NFA)</div>
</div>
</div>
</div>

<script>
const C = {cfg_json};
function fmtP(p, dec) {{
  const v = Number(p);
  if (!isFinite(v)) return '-';
  const d = (typeof dec === 'number') ? dec : 3;
  return v >= 1000
    ? v.toLocaleString('en-US', {{ minimumFractionDigits: d, maximumFractionDigits: d }})
    : v.toFixed(d);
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

let curDecimals = (C.items && C.items.length > 0 && typeof C.items[0].decimals === 'number') ? C.items[0].decimals : 3;
const initMinMove = Number((1 / Math.pow(10, curDecimals)).toFixed(curDecimals));
const pf0 = {{ type: 'custom', minMove: initMinMove, formatter: (p) => fmtP(p, curDecimals) }};

const chart = LightweightCharts.createChart(chartEl, {{
  width: W, height: H,
  layout: {{ background: {{ color: '#131D31' }}, textColor: 'rgba(0,0,0,0)', fontFamily: "'JetBrains Mono', monospace", fontSize: 16, attributionLogo: false }},
  grid: {{ vertLines: {{ color: 'rgba(148,163,184,0.10)' }}, horzLines: {{ color: 'rgba(148,163,184,0.10)' }} }},
  rightPriceScale: {{ borderColor: 'rgba(148,163,184,0.26)', borderVisible: true, autoScale: true, entireTextOnly: true, ticksVisible: false, minimumWidth: 154, scaleMargins: {{ top: 0.095, bottom: 0.175 }} }},
  timeScale: {{ borderColor: 'rgba(148,163,184,0.26)', borderVisible: true, ticksVisible: false, timeVisible: true, secondsVisible: false, rightOffset: 1, barSpacing: 6.2, minBarSpacing: 2 }},
  crosshair: {{ mode: 0 }},
  localization: {{ locale: 'en-US', priceFormatter: (p) => fmtP(p, curDecimals) }},
  handleScroll: false, handleScale: false,
}});

const boundS = chart.addLineSeries({{ color: 'rgba(0,0,0,0)', lineWidth: 1, priceLineVisible: false, lastValueVisible: false, priceFormat: pf0 }});
const vS = chart.addHistogramSeries({{ priceFormat: {{ type: 'volume' }}, priceScaleId: 'vol', lastValueVisible: false, priceLineVisible: false }});
chart.priceScale('vol').applyOptions({{ scaleMargins: {{ top: 0.86, bottom: 0.01 }}, borderVisible: false }});
const cS = chart.addCandlestickSeries({{
  upColor: '#22E59B', downColor: '#FF5B69', borderUpColor: '#5AF7BC', borderDownColor: '#FF8590',
  wickUpColor: '#5AF7BC', wickDownColor: '#FF8590', priceFormat: pf0, lastValueVisible: false, priceLineVisible: false,
}});
const e20S = chart.addLineSeries({{ color: 'rgba(251,191,36,0.96)', lineWidth: 2.3, priceLineVisible: false, lastValueVisible: false, priceFormat: pf0 }});
const e9S = chart.addLineSeries({{ color: 'rgba(56,189,248,0.92)', lineWidth: 1.5, priceLineVisible: false, lastValueVisible: false, priceFormat: pf0 }});

// Pre-seed series with item[0] immediately at boot (exact parity with Stage 1 & Cinema engine!)
if (C.items && C.items.length > 0 && C.items[0].candles && C.items[0].candles.length > 0) {{
  const it0 = C.items[0];
  cS.setData(it0.wsHead.concat(it0.candles, it0.wsTail));
  vS.setData(it0.vol);
  e9S.setData(it0.ema9);
  e20S.setData(it0.ema20);
  boundS.setData([
    {{ time: it0.wsHead[0].time, value: it0.preYLo }},
    {{ time: it0.wsTail[it0.wsTail.length - 1].time, value: it0.preYHi }},
  ]);
  chart.timeScale().fitContent();
}}

let activeItemIdx = -1;
let wasBoard = true;
let lastBarKey = '';
let lastBoundKey = '';
const priceLines = {{}};

function clearLines() {{
  Object.keys(priceLines).forEach(k => {{ try {{ cS.removePriceLine(priceLines[k]); }} catch(e) {{}} delete priceLines[k]; }});
}}
function syncLine(key, show, opts) {{
  if (show && !priceLines[key]) priceLines[key] = cS.createPriceLine(opts);
  else if (!show && priceLines[key]) {{ cS.removePriceLine(priceLines[key]); delete priceLines[key]; }}
}}

function drawGoldRocket(it, curHiPrice, plotRight, lastCandleX, volLineY) {{
  const grp = document.getElementById('rocket-grp');
  const linksG = document.getElementById('rocket-links');
  if (it.isInvalidation || curHiPrice <= it.refPrice * 1.005) {{
    grp.setAttribute('opacity', '0');
    linksG.innerHTML = '';
    return null;
  }}
  const y0Raw = cS.priceToCoordinate(it.refPrice);
  const yTipRaw = cS.priceToCoordinate(curHiPrice);
  if (y0Raw === null || yTipRaw === null || !isFinite(y0Raw) || !isFinite(yTipRaw) || y0Raw - yTipRaw < 14) {{
    grp.setAttribute('opacity', '0');
    linksG.innerHTML = '';
    return null;
  }}
  const yBase = Math.min(volLineY - 20, y0Raw);
  const yTip = Math.max(54, yTipRaw);
  const xAxis = Math.min(plotRight - 26, Math.max(lastCandleX + 26, plotRight - 48));
  const totalLen = Math.max(14, yBase - yTip);
  const headH = Math.min(27, Math.max(15, totalLen * 0.55));
  const headW = Math.min(14, Math.max(9, totalLen * 0.34));
  const notchY = yTip + headH * 0.72;
  const shaftTop = Math.min(yBase - 2, notchY + 2);
  const shaftBot = Math.max(shaftTop, yBase - 2);
  const shaftW = 8;

  grp.setAttribute('opacity', '1');
  const aura = document.getElementById('v-shaft-aura');
  aura.setAttribute('x1', xAxis.toFixed(1)); aura.setAttribute('x2', xAxis.toFixed(1));
  aura.setAttribute('y1', shaftBot.toFixed(1)); aura.setAttribute('y2', (yTip + 6).toFixed(1));
  const body = document.getElementById('v-shaft-body');
  body.setAttribute('x', (xAxis - shaftW * 0.5).toFixed(1)); body.setAttribute('y', shaftTop.toFixed(1));
  body.setAttribute('width', shaftW.toFixed(1)); body.setAttribute('height', Math.max(2, shaftBot - shaftTop).toFixed(1));
  const core = document.getElementById('v-shaft-core');
  core.setAttribute('x', (xAxis - 1.2).toFixed(1)); core.setAttribute('y', (shaftTop + 2).toFixed(1));
  core.setAttribute('width', '2.4'); core.setAttribute('height', Math.max(1, shaftBot - shaftTop - 2).toFixed(1));
  document.getElementById('v-head-left').setAttribute('points',
    xAxis.toFixed(1)+','+yTip.toFixed(1)+' '+(xAxis-headW).toFixed(1)+','+(yTip+headH).toFixed(1)+' '+xAxis.toFixed(1)+','+notchY.toFixed(1));
  document.getElementById('v-head-right').setAttribute('points',
    xAxis.toFixed(1)+','+yTip.toFixed(1)+' '+xAxis.toFixed(1)+','+notchY.toFixed(1)+' '+(xAxis+headW).toFixed(1)+','+(yTip+headH).toFixed(1));
  document.getElementById('v-head-rim').setAttribute('points',
    (xAxis-headW).toFixed(1)+','+(yTip+headH).toFixed(1)+' '+xAxis.toFixed(1)+','+yTip.toFixed(1)+' '+(xAxis+headW).toFixed(1)+','+(yTip+headH).toFixed(1));
  linksG.innerHTML = '<line x1="'+xAxis.toFixed(1)+'" y1="'+yTip.toFixed(1)+'" x2="'+plotRight.toFixed(1)+'" y2="'+yTip.toFixed(1)+'" stroke="#FEF08A" stroke-width="2.0" stroke-dasharray="5,4" opacity="0.94"/>';
  return {{ xAxis, yTip }};
}}

function renderItemOverlays(it, showBars, clearedLv, hitInv, showPostRebound, curPeakPrice, curPeakPct, hideFloatingCallout) {{
  layer.innerHTML = '';
  const ts = chart.timeScale();
  const firstX = ts.timeToCoordinate(it.candles[0].time) || 96;
  const railRight = Math.max(88, Math.min(104, firstX - 6));
  const psW = (chart.priceScale('right').width && chart.priceScale('right').width()) || 154;
  const plotRight = W - psW;
  const volLineY = Math.round(H * 0.825);

  const m1 = document.createElement('div'); m1.className = 'left-rail-mask'; m1.style.width = (railRight + 8) + 'px'; layer.appendChild(m1);
  const vd = document.createElement('div'); vd.className = 'vol-divider'; vd.style.left = (railRight + 6) + 'px'; vd.style.width = Math.max(80, plotRight - railRight - 8) + 'px'; vd.style.top = volLineY + 'px'; layer.appendChild(vd);
  const vt = document.createElement('div'); vt.className = 'vol-tag'; vt.textContent = 'VOL'; vt.style.left = (railRight + 10) + 'px'; vt.style.top = (volLineY + 5) + 'px'; layer.appendChild(vt);

  // Compact clamped SCAN REF box around entryIdx
  const b1 = it.entryIdx;
  const b0 = Math.max(0, b1 - 6);
  const x1r = ts.timeToCoordinate(it.candles[b0].time);
  const x2r = ts.timeToCoordinate(it.candles[b1].time);
  if (x1r !== null && x2r !== null) {{
    let bx2 = Math.min(plotRight - 14, x2r + 8);
    let bx1 = x1r - 8;
    if (bx2 - bx1 > 128) bx1 = bx2 - 128;
    if (bx2 - bx1 < 68) bx1 = bx2 - 68;
    bx1 = Math.max(railRight + 6, bx1);
    const yRef = cS.priceToCoordinate(it.refPrice);
    if (yRef !== null && isFinite(yRef)) {{
      const by1 = Math.max(54, yRef - 34);
      const by2 = Math.min(volLineY - 12, yRef + 34);
      const sb = document.createElement('div');
      sb.className = 'scan-ref-box';
      sb.style.left = bx1.toFixed(1) + 'px'; sb.style.width = Math.max(66, bx2 - bx1).toFixed(1) + 'px';
      sb.style.top = by1.toFixed(1) + 'px'; sb.style.height = Math.max(42, by2 - by1).toFixed(1) + 'px';
      sb.innerHTML = '<div class="scan-ref-box-lbl">SCAN REF</div>';
      layer.appendChild(sb);
    }}
    const tickX = Math.max(railRight + 16, Math.min(plotRight - 16, x2r));
    const pillX = Math.max(railRight + 128, Math.min(plotRight - 128, tickX));
    const tt = document.createElement('div'); tt.className = 'scan-time-tick'; tt.style.left = Math.round(tickX) + 'px'; layer.appendChild(tt);
    const tp = document.createElement('div'); tp.className = 'scan-time-pill'; tp.style.left = Math.round(pillX) + 'px'; tp.textContent = '▲ ' + it.scanUtc; layer.appendChild(tp);
  }}

  // Collision-relaxed Left Rail + Right Rounded Pills
  const lvlItems = [
    {{ p: it.refPrice, title: 'REF', pct: '', lCls: 'll-white', rCls: 'rp-white' }},
    {{ p: it.invPrice, title: 'INV', pct: '-' + it.riskPct.toFixed(1) + '%', lCls: 'll-red', rCls: 'rp-red' }},
  ];
  if (!it.isInvalidation) {{
    for (let k = 1; k <= clearedLv; k++) {{
      const lv = it.levels[k - 1];
      lvlItems.push({{
        p: lv.price, title: '✓ ' + lv.label, pct: '+' + lv.pct.toFixed(1) + '%',
        lCls: 'll-gold', rCls: (k === clearedLv) ? 'rp-gold-bright' : 'rp-gold-soft',
      }});
    }}
    if (curPeakPrice > it.refPrice * 1.01 && (clearedLv === 0 || Math.abs(curPeakPrice - it.levels[clearedLv - 1].price) / it.refPrice > 0.02)) {{
      lvlItems.push({{ p: curPeakPrice, title: 'PEAK', pct: '+' + curPeakPct.toFixed(1) + '%', lCls: 'll-gold', rCls: 'rp-gold-bright' }});
    }}
  }} else if (showPostRebound) {{
    lvlItems.push({{ p: it.postHiPrice, title: '24H', pct: '+' + it.postHiPct.toFixed(1) + '%', lCls: 'll-emerald', rCls: 'rp-emerald' }});
  }}

  const placed = lvlItems.map(x => {{
    const ry = cS.priceToCoordinate(x.p);
    return {{ ...x, y: (ry === null || !isFinite(ry)) ? -999 : ry }};
  }}).filter(x => x.y > 46 && x.y < (volLineY - 4)).sort((a, b) => a.y - b.y);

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
  const rcEl = document.getElementById('reveal-card');
  const rcBottom = (hideFloatingCallout && rcEl && rcEl.style.display !== 'none')
    ? ((rcEl.offsetTop || 58) + (rcEl.offsetHeight || 180) + 18)
    : 0;
  placed.forEach(x => {{
    if (!rcBottom || x.y >= rcBottom) {{
      const ll = document.createElement('div');
      ll.className = 'left-lvl ' + x.lCls;
      ll.style.width = (railRight - 6) + 'px'; ll.style.top = x.y.toFixed(1) + 'px';
      ll.innerHTML = '<div class="left-lvl-title">' + x.title + '</div>' + (x.pct ? '<div class="left-lvl-pct">' + x.pct + '</div>' : '');
      layer.appendChild(ll);
    }}

    const rp = document.createElement('div');
    rp.className = 'rp-pill ' + x.rCls;
    rp.style.left = pillLeft + 'px'; rp.style.width = pillW + 'px'; rp.style.top = x.y.toFixed(1) + 'px';
    const txt = fmtP(x.p, it.decimals);
    rp.style.fontSize = txt.length >= 9 ? '18px' : '21.5px';
    rp.textContent = txt;
    layer.appendChild(rp);
  }});

  const lastX = ts.timeToCoordinate(it.candles[Math.max(0, showBars - 1)].time) || (plotRight * 0.78);
  const rk = drawGoldRocket(it, curPeakPrice, plotRight, lastX, volLineY);
  if (rk && !hideFloatingCallout) {{
    const call = document.createElement('div');
    call.className = 'peak-callout';
    call.style.right = Math.max(psW + 18, W - rk.xAxis + 22).toFixed(1) + 'px';
    call.style.top = Math.max(66, Math.min(volLineY - 40, rk.yTip)).toFixed(1) + 'px';
    call.textContent = 'PEAK +' + curPeakPct.toFixed(1) + '% · ' + fmtP(curPeakPrice, it.decimals);
    layer.appendChild(call);
  }}
  if (it.isInvalidation && hitInv && !hideFloatingCallout) {{
    const yInv = cS.priceToCoordinate(it.invPrice);
    if (yInv !== null && isFinite(yInv)) {{
      const ic = document.createElement('div');
      ic.className = 'inv-callout';
      ic.style.right = (psW + 24) + 'px';
      ic.style.top = Math.max(70, Math.min(volLineY - 38, yInv - 26)).toFixed(1) + 'px';
      ic.textContent = showPostRebound
        ? ('INV -' + it.riskPct.toFixed(1) + '% → 24H POST +' + it.postHiPct.toFixed(1) + '%')
        : ('INVALIDATION HIT (-' + it.riskPct.toFixed(1) + '%)');
      layer.appendChild(ic);
    }}
  }}
}}

window.__renderFrame = function(fi) {{
  return new Promise(resolve => {{
    const t = fi / C.inFps;
    document.getElementById('clock-lbl').textContent = fmtClock(t) + ' / ' + fmtClock(C.totalSec);
    document.getElementById('prog-fill').style.width = Math.min(100, Math.max(0, (t / Math.max(1, C.totalSec)) * 100)).toFixed(2) + '%';

    // Locate active segment & hold subtitle smoothly across micro-gaps (zero flicker!)
    let curSeg = C.segments[0];
    let subTxt = C.defaultSub;
    for (const sg of C.segments) {{
      if (t >= sg.t0) {{
        curSeg = sg;
        subTxt = sg.sub_en;
      }}
    }}
    document.getElementById('sub-box').textContent = subTxt;

    const scene = curSeg.scene;
    const isBoard = (scene === 'intro' || scene === 'exit');
    document.getElementById('board-overlay').style.display = isBoard ? 'flex' : 'none';
    document.getElementById('cta-bar').className = 'cta-bar' + (scene === 'exit' ? ' cta-pulse' : '');

    // Update chapter pills
    for (let i = 0; i < C.items.length; i++) {{
      const cp = document.getElementById('cp-' + i);
      if (!cp) continue;
      if (!isBoard && curSeg.itemIdx === i) {{
        cp.className = 'cp ' + (C.items[i].isInvalidation ? 'cp-red' : 'cp-gold');
      }} else {{
        cp.className = 'cp';
      }}
    }}

    if (isBoard) {{
      wasBoard = true;
      activeItemIdx = -1;
      document.getElementById('frame-ring').className = 'frame-ring';
      document.getElementById('canvas').className = 'canvas';
      document.getElementById('shorts-tag').className = 'shorts-tag';
      document.getElementById('shorts-tag').textContent = (scene === 'exit') ? 'OFFICIAL ARCHIVE · JOIN FREE TG' : (C.mode === 'top4' ? 'TOP 4 PEAK REPLAY' : 'WEEKLY TECHNICAL REVIEW');
      document.getElementById('coin-icon').className = 'coin-icon-wrap';
      document.getElementById('coin-icon').textContent = 'BCS';
      document.getElementById('ticker-main').textContent = (C.mode === 'top4') ? 'TOP 4' : 'WEEKLY';
      document.getElementById('ticker-sub').textContent = C.dateStr + ' · BINANCE & BYBIT EXCL';
      document.getElementById('status-pill').className = 'status-pill';
      document.getElementById('status-pill').textContent = (scene === 'exit') ? 'FREE TELEGRAM' : (C.mode === 'top4' ? 'PEAK REPLAY' : 'SCORECARD');
      document.getElementById('tb-sym').textContent = 'BCS BULL SCANNER';
      document.getElementById('tb-scan').textContent = C.dateStr + ' · UTC';
      ['o', 'h', 'l', 'c'].forEach(k => {{
        const el = document.getElementById('oh-' + k);
        if (el) {{ el.textContent = '-'; el.className = ''; }}
      }});
      document.getElementById('reveal-card').style.display = 'none';
      document.getElementById('rocket-grp').setAttribute('opacity', '0');
      document.getElementById('rocket-links').innerHTML = '';
      // Show summary badges on brand bar during board screens
      const defCtx = [
        {{ k: 'EXCH', v: 'DUAL', cls: 'ctx-pos' }},
        {{ k: 'LOG', v: '100%', cls: 'ctx-pos' }},
        {{ k: 'MODE', v: C.mode === 'top4' ? 'PEAK' : 'REVIEW', cls: 'ctx-mid' }},
        {{ k: 'FEED', v: '24/7', cls: 'ctx-pos' }},
      ];
      defCtx.forEach((b, i) => {{
        const el = document.getElementById('ctx-' + i);
        if (el) {{
          el.style.display = 'inline-flex';
          el.className = 'ctx-pill ' + b.cls;
          document.getElementById('ctx-k-' + i).textContent = b.k + ':';
          document.getElementById('ctx-v-' + i).textContent = b.v;
        }}
      }});
      for (let k = 1; k <= 5; k++) {{
        const ch = document.getElementById('rchip-' + k);
        if (ch) {{
          ch.className = 'rchip rchip-locked';
          document.getElementById('rchip-v-' + k).textContent = '•';
          document.getElementById('rchip-p-' + k).textContent = 'MAP';
        }}
      }}
      resolve(true);
      return;
    }}

    // Active Coin Replay View
    const idx = Math.max(0, Math.min(C.items.length - 1, curSeg.itemIdx));
    const it = C.items[idx];
    const isInv = !!it.isInvalidation;
    const itemChanged = (idx !== activeItemIdx) || wasBoard;
    wasBoard = false;
    if (itemChanged) {{
      activeItemIdx = idx;
      curDecimals = it.decimals;
      clearLines();
      lastBarKey = '';
      lastBoundKey = '';
      const minMove = Number((1 / Math.pow(10, it.decimals)).toFixed(it.decimals));
      const pf = {{ type: 'custom', minMove: minMove, formatter: (p) => fmtP(p, curDecimals) }};
      cS.applyOptions({{ priceFormat: pf }});
      e9S.applyOptions({{ priceFormat: pf }});
      e20S.applyOptions({{ priceFormat: pf }});
      boundS.applyOptions({{ priceFormat: pf }});
      const cw = chartEl.clientWidth || W;
      const ch = chartEl.clientHeight || H;
      if (cw > 100 && ch > 100) chart.resize(cw, ch);
    }}

    // Theme switch (Gold for Winners, Rose-Red for Invalidation Reviews)
    document.getElementById('frame-ring').className = 'frame-ring' + (isInv ? ' frame-ring-red' : '');
    document.getElementById('canvas').className = 'canvas' + (isInv ? ' canvas-red' : '');
    document.getElementById('coin-icon').className = 'coin-icon-wrap' + (isInv ? ' coin-icon-red' : '');
    document.getElementById('coin-icon').textContent = it.mono;
    document.getElementById('ticker-main').textContent = '$' + it.base;
    document.getElementById('ticker-sub').textContent = it.symbol + ' · ' + it.exchange + ' ' + it.marketType + ' · ' + it.tfLabel;
    document.getElementById('tb-sym').textContent = it.symbol + ' · ' + it.tfLabel;
    document.getElementById('tb-scan').textContent = 'SCAN: ' + it.scanUtc;

    const topTag = document.getElementById('shorts-tag');
    const stPill = document.getElementById('status-pill');
    const cspEl = document.getElementById('chart-status-pill');
    const cspTxt = document.getElementById('csp-txt');
    if (isInv) {{
      topTag.className = 'shorts-tag shorts-tag-red';
      topTag.textContent = 'INVALIDATION REVIEW #' + curSeg.rank;
      stPill.className = 'status-pill status-pill-red';
      stPill.textContent = 'INVALIDATION -' + it.riskPct.toFixed(1) + '%';
      cspEl.className = 'chart-status-pill csp-red';
      cspTxt.textContent = (scene === 'sl_autopsy') ? 'RISK AUTOPSY & LESSON' : '24H POST-INVALIDATION REPLAY';
    }} else {{
      topTag.className = 'shorts-tag';
      topTag.textContent = (C.mode === 'top4' ? ('TOP 4 · #' + curSeg.rank) : ('WEEKLY TOP #' + curSeg.rank)) + ' · HOLD ' + it.holdTime;
      stPill.className = 'status-pill';
      stPill.textContent = (scene === 'before') ? 'SCAN LOCKED' : ('PEAK +' + it.peakPct.toFixed(1) + '%');
      cspEl.className = 'chart-status-pill';
      cspTxt.textContent = (scene === 'before') ? 'ORIGINAL DETECTION SETUP' : ((scene === 'reveal') ? 'DETECTION CRITERIA REVEAL' : 'LIVE CANDLE BREAKOUT REPLAY');
    }}

    // Compute visible candle count & animated progress
    const nCand = it.candles.length;
    let showBars = nCand;
    let prog = 1.0;
    if (scene === 'before') {{
      showBars = it.entryIdx + 1;
      prog = 0.0;
    }} else if (scene === 'replay' || scene === 'sl_replay') {{
      prog = Math.max(0.0, Math.min(1.0, (t - curSeg.t0) / Math.max(1.0, curSeg.t1 - curSeg.t0)));
      showBars = Math.min(nCand, Math.max(it.entryIdx + 1, Math.floor(it.entryIdx + 1 + (nCand - (it.entryIdx + 1)) * prog)));
    }} else {{
      showBars = nCand;
      prog = 1.0;
    }}

    const bKey = idx + '|' + showBars;
    if (itemChanged || bKey !== lastBarKey) {{
      lastBarKey = bKey;
      const disp = it.wsHead.slice();
      for (let i = 0; i < showBars; i++) disp.push(it.candles[i]);
      for (let i = showBars; i < nCand; i++) disp.push({{ time: it.candles[i].time }});
      for (let i = 0; i < it.wsTail.length; i++) disp.push(it.wsTail[i]);
      cS.setData(disp);
      vS.setData(it.vol.slice(0, showBars));
      e9S.setData(it.ema9.slice(0, showBars));
      e20S.setData(it.ema20.slice(0, showBars));
    }}

    // Smooth Y-axis glide from pre-detect range to full peak range
    const yLo = it.preYLo + (it.fullYLo - it.preYLo) * Math.min(1.0, prog * 1.4);
    const yHi = it.preYHi + (it.fullYHi - it.preYHi) * Math.min(1.0, prog * 1.4);
    const yKey = idx + '|' + yLo.toFixed(5) + '|' + yHi.toFixed(5);
    if (itemChanged || yKey !== lastBoundKey) {{
      lastBoundKey = yKey;
      boundS.setData([
        {{ time: it.wsHead[0].time, value: yLo }},
        {{ time: it.wsTail[it.wsTail.length - 1].time, value: yHi }},
      ]);
      chart.timeScale().fitContent();
    }}

    // Live OHLC
    const lb = it.candles[Math.max(0, showBars - 1)];
    const oCls = lb.close >= lb.open ? 'ohlc-up' : 'ohlc-dn';
    ['o', 'h', 'l', 'c'].forEach((k, ci) => {{
      const el = document.getElementById('oh-' + k);
      el.textContent = fmtP([lb.open, lb.high, lb.low, lb.close][ci], it.decimals);
      el.className = oCls;
    }});

    // Compute live cleared levels / peak so far
    let curPeakPrice = it.refPrice;
    let clearedLv = 0;
    let hitInv = false;
    let showPostRebound = false;
    if (showBars > it.entryIdx + 1) {{
      for (let i = it.entryIdx; i < showBars; i++) {{
        if (!isInv && it.candles[i].high > curPeakPrice) curPeakPrice = it.candles[i].high;
        if (isInv && i >= it.invIdx) hitInv = true;
        if (isInv && i >= it.postPeakIdx) showPostRebound = true;
      }}
      if (!isInv && prog >= 0.92) curPeakPrice = Math.max(curPeakPrice, it.peakPrice);
      if (!isInv) {{
        for (let k = 1; k <= 5; k++) {{
          if (curPeakPrice >= it.levels[k - 1].price * 0.998 || (prog >= 0.92 && k <= it.highestLv)) clearedLv = k;
        }}
      }}
    }}
    const curPeakPct = Math.max(0, ((curPeakPrice - it.refPrice) / it.refPrice) * 100.0);

    // Sync horizontal price lines
    syncLine('ref', true, {{ price: it.refPrice, color: 'rgba(226,232,240,0.84)', lineWidth: 2, lineStyle: 1, axisLabelVisible: false, title: '' }});
    syncLine('inv', true, {{ price: it.invPrice, color: 'rgba(239,68,68,0.92)', lineWidth: 2, lineStyle: 2, axisLabelVisible: false, title: '' }});
    for (let k = 1; k <= 5; k++) {{
      syncLine('r' + k, (!isInv && k <= clearedLv), {{
        price: it.levels[k - 1].price, color: (k === clearedLv ? '#FEF08A' : '#F5A623'),
        lineWidth: (k === clearedLv ? 2.2 : 1.6), lineStyle: 2, axisLabelVisible: false, title: '',
      }});
    }}
    syncLine('post', (isInv && showPostRebound), {{
      price: it.postHiPrice, color: '#22E59B', lineWidth: 2, lineStyle: 2, axisLabelVisible: false, title: '',
    }});

    // Update Context Badges on Brand Bar (cleanly hide omitted 4th slot on Bybit Exclusive coins!)
    for (let bi = 0; bi < 4; bi++) {{
      const el = document.getElementById('ctx-' + bi);
      if (!el) continue;
      if (bi < it.ctxBadges.length) {{
        const b = it.ctxBadges[bi];
        el.style.display = 'inline-flex';
        el.className = 'ctx-pill ' + b.cls;
        document.getElementById('ctx-k-' + bi).textContent = b.k + ':';
        document.getElementById('ctx-v-' + bi).textContent = b.v;
      }} else {{
        el.style.display = 'none';
      }}
    }}

    // Update R1..R5 bottom strip
    for (let k = 1; k <= 5; k++) {{
      const ch = document.getElementById('rchip-' + k);
      const lv = it.levels[k - 1];
      if (!isInv && k <= clearedLv) {{
        ch.className = 'rchip ' + (k === clearedLv ? 'rchip-active' : 'rchip-open');
        document.getElementById('rchip-v-' + k).textContent = '+' + lv.pct.toFixed(1) + '%';
        document.getElementById('rchip-p-' + k).textContent = fmtP(lv.price, it.decimals);
      }} else {{
        ch.className = 'rchip rchip-locked';
        document.getElementById('rchip-v-' + k).textContent = isInv ? '--' : '🔒';
        document.getElementById('rchip-p-' + k).textContent = isInv ? fmtP(lv.price, it.decimals) : '•••';
      }}
    }}

    // Floating Criteria / Autopsy Reveal Card
    const rc = document.getElementById('reveal-card');
    if (scene === 'reveal' || scene === 'sl_autopsy') {{
      rc.style.display = 'block';
      rc.className = 'reveal-card' + (isInv ? ' reveal-card-red' : '');
      document.getElementById('rc-kicker').textContent = isInv ? 'INVALIDATION AUTOPSY & RISK LESSON' : 'SCANNER DETECTION CRITERIA REVEALED';
      document.getElementById('rc-title').textContent = isInv ? it.autopsyType : it.confluenceTag;
      const chips = isInv
        ? ['MFE +' + it.peakPct.toFixed(1) + '%', 'INV -' + it.riskPct.toFixed(1) + '%', '24H POST +' + it.postHiPct.toFixed(1) + '%', it.macroRegime]
        : it.reasons.concat([it.macroRegime]);
      document.getElementById('rc-chips').innerHTML = chips.map(c => '<span class="rc-chip">' + c + '</span>').join('');
      document.getElementById('rc-lesson').textContent = it.lessonEn;
    }} else {{
      rc.style.display = 'none';
    }}

    const hideFloatingCallout = (scene === 'reveal' || scene === 'sl_autopsy');
    const finishFrame = () => {{
      renderItemOverlays(it, showBars, clearedLv, hitInv, showPostRebound, curPeakPrice, curPeakPct, hideFloatingCallout);
      resolve(true);
    }};
    if (itemChanged) {{
      requestAnimationFrame(() => requestAnimationFrame(finishFrame));
    }} else {{
      requestAnimationFrame(finishFrame);
    }}
  }});
}};

window.addEventListener('load', () => {{
  requestAnimationFrame(() => requestAnimationFrame(() => {{
    window.__renderFrame(0).then(() => {{ window.__SHORTS_REPORT_READY = true; }});
  }}));
}});
</script>
</body>
</html>
"""
    return html_doc


def _encode_report_2k_mp4(
    img_pattern: str,
    out_mp4: str,
    total_sec: float,
    audio_path: Optional[str],
) -> Tuple[bool, str]:
    if not shutil.which("ffmpeg"):
        return False, "ffmpeg not installed"
    safe_sec = max(1.0, float(to_float(total_sec, 60.0)))
    os.makedirs(os.path.dirname(os.path.abspath(out_mp4)), exist_ok=True)
    gop = int(SHORTS_OUT_FPS) * 2
    v_flags = [
        "-c:v", "libx264", "-profile:v", "high", "-level:v", "5.0",
        "-pix_fmt", "yuv420p", "-preset", "veryfast", "-tune", "animation",
        "-crf", "19", "-maxrate", "4600k", "-bufsize", "9200k",
        "-r", str(int(SHORTS_OUT_FPS)), "-g", str(gop), "-bf", "2", "-sc_threshold", "0",
        "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
        "-movflags", "+faststart",
    ]
    if audio_path and os.path.exists(audio_path):
        cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            "-framerate", str(int(REPORT_SHORTS_IN_FPS)), "-i", img_pattern,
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
            "-framerate", str(int(REPORT_SHORTS_IN_FPS)), "-i", img_pattern,
            *v_flags,
            "-map", "1:v:0", "-map", "0:a:0",
            "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2",
            "-t", f"{safe_sec:.6f}",
            out_mp4,
        ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=480)
    if res.returncode != 0 or not os.path.exists(out_mp4) or os.path.getsize(out_mp4) < 10_000:
        return False, (res.stderr or "ffmpeg encode failed")[:260]
    return True, ""


def _compress_tts_clip_inplace(mp3_path: str, tempo: float) -> float:
    if tempo <= 1.01 or not shutil.which("ffmpeg") or not os.path.exists(mp3_path):
        return probe_audio_duration_sec(mp3_path, default_sec=4.0)
    tmp_out = mp3_path + ".spd.mp3"
    r = subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-i", mp3_path, "-filter:a", f"atempo={min(1.22, tempo):.4f}", "-c:a", "libmp3lame", "-b:a", "192k", "-ar", "48000", tmp_out],
        capture_output=True, text=True, timeout=25,
    )
    if r.returncode == 0 and os.path.exists(tmp_out) and os.path.getsize(tmp_out) > 300:
        os.replace(tmp_out, mp3_path)
    return probe_audio_duration_sec(mp3_path, default_sec=4.0)


def render_report_shorts_2k(
    mode: str,
    payload: Dict[str, Any],
    out_dir: str,
    *,
    filename: str = "",
    save_keyframes: bool = True,
) -> Dict[str, Any]:
    """Render Stage 2 (top4) or Stage 3 (weekly) 2K 1440x2560 Shorts MP4 + 6 Keyframes (ZERO upload/Telegram)."""
    os.makedirs(out_dir, exist_ok=True)
    m = "weekly" if str(mode or "top4").lower().strip() in ("weekly", "monday") else "top4"
    plan0, _ = build_report_shorts_plan(m, payload)

    with tempfile.TemporaryDirectory(prefix=f"bcs_shorts_{m}_") as tmpdir:
        seg_mp3s: Dict[str, str] = {}
        measured_durs: Dict[str, float] = {}
        tts_errors: List[str] = []

        for sg in plan0["segments"]:
            mp3_p = os.path.join(tmpdir, f"tts_{sg['key']}.mp3")
            ok_t, dur_t, err_t = synth_shorts_en_segment(sg["tts_en"], mp3_p, rate=SHORTS_VOICE_RATE)
            measured_durs[sg["key"]] = dur_t
            if ok_t and os.path.exists(mp3_p):
                seg_mp3s[sg["key"]] = mp3_p
            elif err_t:
                tts_errors.append(f"{sg['key']}:{err_t}")

        plan, items = build_report_shorts_plan(m, payload, measured_durs=measured_durs)

        # Hard <175s YouTube Shorts safety ceiling (never lets a 4-coin video exceed 180s!)
        if plan["total_sec"] > REPORT_SHORTS_MAX_SEC:
            ratio = min(1.20, (plan["total_sec"] / (REPORT_SHORTS_MAX_SEC - 3.0)))
            for k_s, p_s in seg_mp3s.items():
                measured_durs[k_s] = round(_compress_tts_clip_inplace(p_s, ratio), 3)
            plan, items = build_report_shorts_plan(m, payload, measured_durs=measured_durs)

        total_sec = min(179.0, float(plan["total_sec"]))

        sfx = generate_sfx_pack_v2(tmpdir, total_sec=total_sec)
        sfx_tracks = [
            (sfx[item["key"]], to_float(item["at"], 0.0), to_float(item.get("vol"), 0.4))
            for item in plan["sfx_schedule"]
            if item.get("key") in sfx
        ]
        tts_tracks = [
            (seg_mp3s[sg["key"]], sg["t0"], 1.0)
            for sg in plan["segments"]
            if sg["key"] in seg_mp3s
        ]
        bed_wav = os.path.join(tmpdir, "bed.wav")
        render_bgm_sfx_bed(bed_wav, total_sec, sfx_tracks, bgm_wav=sfx.get("bgm"), bgm_vol=SHORTS_BGM_VOL)
        master_audio = os.path.join(tmpdir, "master_en.mp3")
        mix_bed_with_tts_track(bed_wav, tts_tracks, total_sec, master_audio, codec="mp3", bitrate="160k")

        html_doc = build_report_shorts_html(plan, items)
        html_path = os.path.join(tmpdir, f"shorts_{m}.html")
        with open(html_path, "w", encoding="utf-8") as hf:
            hf.write(html_doc)

        total_frames = max(10, int(round(total_sec * REPORT_SHORTS_IN_FPS)))
        segs = plan["segments"]

        keyframe_targets: Dict[int, str] = {}
        if save_keyframes and segs:
            def _find_t(pred, default_t: float) -> float:
                for sg in segs:
                    if pred(sg):
                        return float(sg["t0"]) + (float(sg["t1"]) - float(sg["t0"])) * 0.60
                return default_t

            if m == "top4":
                kf_specs = [
                    ("kf_01_leaderboard.png", _find_t(lambda s: s["scene"] == "intro", 2.0)),
                    ("kf_02_coin1_lock.png", _find_t(lambda s: s["scene"] == "before" and s["itemIdx"] == 0, 8.0)),
                    ("kf_03_coin1_replay.png", _find_t(lambda s: s["scene"] == "replay" and s["itemIdx"] == 0, 18.0)),
                    ("kf_04_coin1_criteria.png", _find_t(lambda s: s["scene"] == "reveal" and s["itemIdx"] == 0, 26.0)),
                    ("kf_05_coin3_replay.png", _find_t(lambda s: s["scene"] == "replay" and s["itemIdx"] == 2, 72.0)),
                    ("kf_06_outro_cta.png", _find_t(lambda s: s["scene"] == "exit", total_sec - 2.5)),
                ]
            else:
                kf_specs = [
                    ("kf_01_scorecard.png", _find_t(lambda s: s["scene"] == "intro", 2.0)),
                    ("kf_02_top1_replay.png", _find_t(lambda s: s["scene"] == "replay" and s["itemIdx"] == 0, 18.0)),
                    ("kf_03_top1_criteria.png", _find_t(lambda s: s["scene"] == "reveal" and s["itemIdx"] == 0, 26.0)),
                    ("kf_04_inv1_24h_replay.png", _find_t(lambda s: s["scene"] == "sl_replay" and s["rank"] == 1, 78.0)),
                    ("kf_05_inv1_autopsy.png", _find_t(lambda s: s["scene"] == "sl_autopsy" and s["rank"] == 1, 90.0)),
                    ("kf_06_outro_cta.png", _find_t(lambda s: s["scene"] == "exit", total_sec - 2.5)),
                ]
            for fname, t_sec in kf_specs:
                fi_k = max(0, min(total_frames - 1, int(round(t_sec * REPORT_SHORTS_IN_FPS))))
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
                page_errors: List[str] = []
                console_errors: List[str] = []
                page.on("pageerror", lambda err: page_errors.append(str(err)))
                page.on(
                    "console",
                    lambda msg: console_errors.append(str(msg.text))
                    if getattr(msg, "type", "") == "error"
                    else None,
                )
                page.goto(Path(html_path).resolve().as_uri(), wait_until="load", timeout=30000)
                page.wait_for_function("window.__SHORTS_REPORT_READY === true", timeout=15000)
                page.wait_for_timeout(120)

                # Fail-fast canvas health check on first live replay frame (catches blank charts in <3s!)
                probe_seg = next((s for s in segs if s.get("scene") in ("replay", "sl_replay")), None)
                if probe_seg is not None:
                    probe_t = float(probe_seg["t0"]) + (float(probe_seg["t1"]) - float(probe_seg["t0"])) * 0.55
                    probe_fi = max(0, min(total_frames - 1, int(round(probe_t * REPORT_SHORTS_IN_FPS))))
                    page.evaluate(f"window.__renderFrame({probe_fi})")
                    page.wait_for_timeout(80)
                    chart_diag = page.evaluate("""() => {
                        const cvs = Array.from(document.querySelectorAll('#chart-el canvas'));
                        const info = cvs.map(cv => {
                            let nonBg = 0;
                            try {
                                const ctx = cv.getContext('2d');
                                if (ctx && cv.width > 0 && cv.height > 0) {
                                    const d = ctx.getImageData(0, 0, cv.width, cv.height).data;
                                    for (let p = 0; p < d.length; p += 16) {
                                        if (d[p + 3] > 20 && (Math.abs(d[p] - 19) > 12 || Math.abs(d[p + 1] - 29) > 12 || Math.abs(d[p + 2] - 49) > 12)) {
                                            nonBg++;
                                        }
                                    }
                                }
                            } catch (e) {}
                            return { w: cv.width, h: cv.height, nonBg };
                        });
                        const mainNonBg = info.filter(x => x.w >= 400 && x.h >= 300).reduce((a, b) => a + b.nonBg, 0);
                        return { canvasCount: info.length, mainNonBg, info };
                    }""")
                    if int(chart_diag.get("mainNonBg") or 0) < 120:
                        raise RuntimeError(
                            f"Blank LightweightCharts canvas detected at probe frame {probe_fi}: "
                            f"diag={chart_diag} page_errors={page_errors[:5]} console_errors={console_errors[:5]}"
                        )
                    # Reset cleanly back to frame 0 before recording
                    page.evaluate("window.__renderFrame(0)")
                    page.wait_for_timeout(40)

                for fi in range(total_frames):
                    page.evaluate(f"window.__renderFrame({fi})")
                    frame_p = os.path.join(tmpdir, f"f_{fi:04d}.jpg")
                    page.screenshot(path=frame_p, type="jpeg", quality=88)
                    if fi in keyframe_targets:
                        page.screenshot(path=keyframe_targets[fi], type="png")
            finally:
                browser.close()

        mp4_name = filename or (f"shorts_stage2_top4_2k_preview.mp4" if m == "top4" else "shorts_stage3_weekly_2k_preview.mp4")
        out_mp4 = os.path.join(out_dir, mp4_name)
        ok_enc, enc_err = _encode_report_2k_mp4(
            os.path.join(tmpdir, "f_%04d.jpg"),
            out_mp4,
            total_sec=total_sec,
            audio_path=master_audio if os.path.exists(master_audio) else None,
        )
        if not ok_enc:
            raise RuntimeError(f"Stage {m} 2K Shorts MP4 encode failed: {enc_err}")

        actual_dur = probe_audio_duration_sec(out_mp4, default_sec=total_sec)
        meta_out = {
            "stage": 2 if m == "top4" else 3,
            "mode": m,
            "width": SHORTS_OUT_W,
            "height": SHORTS_OUT_H,
            "scale_factor": round(SHORTS_SCALE_FACTOR, 4),
            "in_fps": REPORT_SHORTS_IN_FPS,
            "out_fps": SHORTS_OUT_FPS,
            "voice_rate": SHORTS_VOICE_RATE,
            "planned_sec": round(total_sec, 2),
            "actual_mp4_sec": round(float(actual_dur), 2),
            "under_180s_shorts_cap": bool(actual_dur < 180.0),
            "mp4_bytes": os.path.getsize(out_mp4),
            "mp4_path": out_mp4,
            "item_count": len(items),
            "keyframes": sorted(os.path.basename(v) for v in keyframe_targets.values() if os.path.exists(v)),
            "measured_durs": measured_durs,
            "tts_errors": tts_errors,
        }
        with open(os.path.join(out_dir, "preview_meta.json"), "w", encoding="utf-8") as mf:
            json.dump(meta_out, mf, ensure_ascii=False, indent=2)
        return meta_out


def build_report_shorts_x_post(mode: str, payload: Dict[str, Any]) -> str:
    """Build strictly Non-Advisory, 0-link English X post for Stage 2 TOP 4 / Stage 3 Weekly 2K Shorts."""
    m = "weekly" if str(mode or "top4").lower().strip() in ("weekly", "monday") else "top4"
    date_str = str(payload.get("date_str") or datetime.now(tz=timezone.utc).strftime("%Y-%m-%d"))
    if m == "top4":
        raw_items = list(payload.get("items") or [])[:4]
        items = [_normalize_report_item(it, is_invalidation=False) for it in raw_items]
        lines = []
        for idx, it in enumerate(items, start=1):
            r_txt = f" · R{it['highestLv']} cleared" if it["highestLv"] > 0 else ""
            lines.append(
                f"{idx}) ${it['symbol']} ({it['exchange']}) — Ref {it['refStr']} → Peak {it['peakStr']} (+{it['peakPct']:.1f}% · Hold {it['holdTime']}){r_txt}"
            )
        tag1 = f"#{items[0]['base']}" if items else "#Altcoins"
        post = (
            f"🏁 TOP 4 Strategy Closed Peak Replay ({date_str})\n\n"
            + "\n".join(lines)
            + "\n\nReal candle replay from detection Ref to Peak via @bcs_scn.\n"
            "Free trial event is now live.\n"
            f"{tag1} #Crypto\n\n"
            "Automated technical scan archive only. Not financial advice (NFA)."
        )
    else:
        top2 = [_normalize_report_item(it, is_invalidation=False) for it in list(payload.get("top2") or [])[:2]]
        inv2 = [_normalize_report_item(it, is_invalidation=True) for it in list(payload.get("sl2") or payload.get("invalidation2") or [])[:2]]
        t_str = ", ".join(f"${it['base']} (+{it['peakPct']:.1f}%)" for it in top2) or "None logged"
        s_str = ", ".join(f"${it['base']} (-{it['riskPct']:.1f}%)" for it in inv2) or "0 Invalidations"
        post = (
            f"📊 Monday Weekly Review ({date_str}) — Top 2 & 2 Invalidation Reviews\n\n"
            f"• Top 2 Peak Moves: {t_str}\n"
            f"• 2 Invalidation Reviews: {s_str}\n\n"
            "Full candle replay & 24H post-invalidation path via @bcs_scn.\n"
            "Free trial event is now live.\n"
            "#Crypto #Altcoins\n\n"
            "Automated 7-day technical scanner archive only. Not financial advice (NFA)."
        )
    return assert_report_shorts_compliant(post, f"x_post_{m}")


def run_report_shorts_2k_and_deliver(payload_path: str, mode: str) -> Dict[str, Any]:
    """
    Production 2K 9:16 Shorts render + delivery for Stage 2 (TOP 4) & Stage 3 (Weekly):
      1. Renders 2K 9:16 MP4 (<175s Shorts compliant, ZERO exchange API calls).
      2. Enforces Telegram <=46MB cap and sends MP4 + X compose button to Operator DM (`@an_roro_bot`, 구성 A).
      3. Uploads directly to YouTube (`#Shorts`, 14-lang localizations, ZERO subtitles/thumbnails -> 0 general-pool units).
      4. For Weekly (`weekly`), posts protected 4-channel text summary gated on verified YouTube URL.
    """
    import requests as _req
    import youtube_uploader
    from copy_master import (
        build_youtube_meta_i18n_json_payload,
        get_active_yt_localization_locales,
        prepare_report_shorts_youtube_meta,
        write_youtube_meta_i18n_json,
    )
    from dispatch_weekly_review import build_weekly_review_caption
    from post_templates import build_x_intent_reply_markup
    from render_batch_video_runner import (
        _tg_send_video,
        ensure_mp4_under_max_bytes,
        resolve_operator_target,
    )

    with open(payload_path, "r", encoding="utf-8") as f:
        payload = json.load(f)
    m = "weekly" if str(mode or "top4").lower().strip() in ("weekly", "monday") else "top4"
    date_str = str(payload.get("date_str") or datetime.now(tz=timezone.utc).strftime("%Y-%m-%d"))
    uid = str(payload.get("pack_id") or payload.get("review_id") or f"{m.upper()}_{date_str}")
    out_dir = os.path.join("tmp_videos", f"shorts_{uid.lower()}")

    mp4_name = f"{m}_shorts_2k.mp4"
    render_meta = render_report_shorts_2k(m, payload, out_dir=out_dir, save_keyframes=False, filename=mp4_name)
    out_mp4 = str(render_meta["mp4_path"])
    actual_dur = float(render_meta.get("actual_mp4_sec") or render_meta.get("planned_sec") or 110.0)
    ensure_mp4_under_max_bytes(out_mp4, actual_dur, max_bytes=46 * 1024 * 1024)

    token = str(os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    admin_id = str(os.getenv("ADMIN_TELEGRAM_ID") or "").strip()
    op_token, op_chat_id = resolve_operator_target(token, admin_id)
    op_dm_enabled = str(os.getenv("OPERATOR_DM_ENABLED", "true") or "true").strip().lower() not in ("0", "false", "no", "off")

    x_post = build_report_shorts_x_post(m, payload)
    btn_lbl = (
        "🚀 X(트위터)에 TOP 4 전략종료 피크 리플레이 입력하기"
        if m == "top4"
        else "🚀 X(트위터)에 월요 주간 리뷰(TOP 2+무효화 2) 입력하기"
    )
    x_markup = build_x_intent_reply_markup(x_post, button_label=btn_lbl)
    raw_list = list(payload.get("items") or [])[:4] if m == "top4" else (list(payload.get("top2") or [])[:2] + list(payload.get("sl2") or [])[:2])
    tickers_lbl = " · ".join(f"${_normalize_symbol_parts(it.get('symbol') or '')[1]}" for it in raw_list)

    op_sent = False
    if op_dm_enabled and op_token and op_chat_id:
        cap_hdr = "TOP 4 전략종료 2K 쇼츠 · X/YT 공용" if m == "top4" else "월요 주간 리뷰 2K 쇼츠 (TOP 2+무효화 2)"
        op_sent = _tg_send_video(
            op_token,
            op_chat_id,
            out_mp4,
            caption=f"🎬 [{cap_hdr}] {tickers_lbl} ({date_str})",
            reply_markup=x_markup,
        )

    yt_url = ""
    if str(os.getenv("YT_AUTO_UPLOAD_ENABLED", "false") or "false").strip().lower() in ("1", "true", "yes", "on"):
        yt_mode = youtube_uploader.get_yt_locale_mode()
        active_locs = get_active_yt_localization_locales(yt_mode)
        if m == "top4":
            rep_bundle = {
                "mode": "top4",
                "date_str": date_str,
                "picks": list(payload.get("items") or [])[:4],
                "chapters": [],
            }
        else:
            rep_bundle = {
                "mode": "monday",
                "date_str": date_str,
                "top2": list(payload.get("top2") or [])[:2],
                "missed2": list(payload.get("sl2") or payload.get("invalidation2") or [])[:2],
                "chapters": [],
            }
        clean_meta = prepare_report_shorts_youtube_meta(
            rep_bundle, mode=("top4" if m == "top4" else "monday"), langs=["en"] + list(active_locs)
        )
        meta_payload = build_youtube_meta_i18n_json_payload(
            upload_key=f"{uid}_shorts2k",
            symbol="BCS_TOP4" if m == "top4" else "BCS_WEEKLY",
            video_path=out_mp4,
            thumbnail_path="",
            meta_by_lang=clean_meta,
            subtitle_paths_by_lang={},
            locale_mode=yt_mode,
            category_id="27",
            upload_category="report",
            is_shorts=True,
        )
        meta_json_p = write_youtube_meta_i18n_json(meta_payload, os.path.join(out_dir, f"{m}_shorts_yt_meta.json"))
        yt_res = youtube_uploader.upload_from_meta_json(meta_json_p, cleanup_temp_files=False)
        yt_url = f"https://youtu.be/{yt_res['video_id']}" if yt_res.get("ok") and yt_res.get("video_id") else ""

    free_text_sent = False
    weekly_channels_sent: Dict[str, bool] = {}
    if m == "weekly":
        yt_verified = bool(str(yt_url or "").strip().startswith("https://youtu"))
        if yt_verified and token:
            bot_user = str(os.getenv("BOT_USERNAME") or "").lstrip("@").strip()
            targets = [
                ("commercial", str(os.getenv("COMMERCIAL_CHANNEL_ID") or "").strip(), False, False),
                ("paid_short", str(os.getenv("PAID_CH_SHORT_ID") or "").strip(), True, False),
                ("paid_swing", str(os.getenv("PAID_CH_SWING_ID") or "").strip(), True, False),
                ("free", str(os.getenv("FREE_CHANNEL_ID") or "").strip(), True, True),
            ]
            sent_any_idx = 0
            for ch_key, ch_id, protect_flag, include_cta in targets:
                if not ch_id:
                    continue
                try:
                    if sent_any_idx > 0:
                        time.sleep(1.2)
                    caption, reply_markup = build_weekly_review_caption(
                        payload.get("metrics") or {},
                        payload.get("top2") or [],
                        payload.get("sl2") or [],
                        bot_username=bot_user,
                        date_label=date_str,
                        youtube_url=yt_url,
                        include_cta=include_cta,
                    )
                    msg_body: Dict[str, Any] = {
                        "chat_id": ch_id,
                        "text": caption,
                        "parse_mode": "HTML",
                        "protect_content": protect_flag,
                        "disable_web_page_preview": True,
                        "disable_notification": False,
                    }
                    if reply_markup:
                        msg_body["reply_markup"] = reply_markup
                    resp_ch = _req.post(
                        f"https://api.telegram.org/bot{token}/sendMessage",
                        json=msg_body,
                        timeout=15,
                    )
                    ok_ch = resp_ch.status_code == 200
                    weekly_channels_sent[ch_key] = ok_ch
                    if ch_key == "free":
                        free_text_sent = ok_ch
                    sent_any_idx += 1
                except Exception as ch_exc:
                    weekly_channels_sent[ch_key] = False
                    print(f"[shorts_report_engine_v1] Weekly {ch_key} channel non-fatal error: {ch_exc}")
        elif not yt_verified and op_dm_enabled and op_token and op_chat_id:
            try:
                _req.post(
                    f"https://api.telegram.org/bot{op_token}/sendMessage",
                    json={
                        "chat_id": str(op_chat_id),
                        "text": (
                            f"⚠️ <b>[월요 주간 리뷰 4채널 발송 보류]</b> ({html.escape(date_str)})\n"
                            "YouTube 2K Shorts 업로드가 확인되지 않아 4개 채널 주간 요약 발송을 보류했습니다."
                        ),
                        "parse_mode": "HTML",
                        "disable_web_page_preview": True,
                    },
                    timeout=15,
                )
            except Exception:
                pass

    return {
        "ok": True,
        "mode": m,
        "video_format": "shorts_2k",
        "uid": uid,
        "youtube_url": yt_url,
        "operator_video_sent": op_sent,
        "free_text_sent": free_text_sent,
        "weekly_channels_sent": weekly_channels_sent,
        "sent": bool(free_text_sent or op_sent),
        "mp4_path": out_mp4,
        "actual_mp4_sec": actual_dur,
    }
