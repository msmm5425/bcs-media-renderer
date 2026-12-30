#!/usr/bin/env python3
"""
Public-Safe Cinema 16:9 Report Engine (`top4` Closed Strategy Peak Replay & `monday` Top 2 + Regret SL 2).

Ported directly from the legacy BCS 16:9 cinema engine (LightweightCharts 260-bar live candle replay +
MA5/9/20 + Volume + Vertical Rocket Arrow + 3D Cyber Bull + 2.0s Heart-Bull Thumbnail Intro +
`voice_bull_v2` SFX/BGM + Edge-TTS + <48MB Telegram Safe MP4 + 14-Lang YouTube Auto-Upload), with:
  - ZERO exchange API calls (100% Lightsail-bundled OHLCV candles).
  - ZERO strategy/learning files or internal track identifiers (`Track A–H`, `TTM`, `OBV`, `SFP` never exist).
  - STRICTLY ZERO `TP`, `TP1–TP5`, `Take Profit`, `Target`, `Win Rate`, `N=`, `Total Scans`, `Trailing`, `Close Ref`, `Rumble`.
  - Official watermark & handle `@bcs_scn` + Telegram-only Free Review Channel link (`https://t.me/bcs_scn_247`).
"""

from __future__ import annotations

import html
import json
import math
import os
import re
import shutil
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

import youtube_uploader
from coin_meta_fetcher import download_coin_icon_b64, fetch_coin_meta
from config import to_float
from copy_master import (
    FREE_TELEGRAM_URL,
    YT_SUBTITLE_LOCALES,
    build_report_youtube_meta_dict,
    build_youtube_meta_i18n_json_payload,
    get_active_yt_localization_locales,
    write_youtube_meta_i18n_json,
    yt_bcp47_to_internal_key,
)
from dispatch_weekly_review import (
    assert_no_forbidden_weekly_metrics,
    build_weekly_review_caption,
    compute_signal_peak_pct,
    compute_signal_sl_pct,
)
from mla_audio_builder import (
    assert_zero_tip_text,
    build_report_mla_pack,
    render_report_thumbnail_html,
    render_thumbnail_png_from_html,
)
from post_templates import VIDEO_FOOTER_NFA_EN, build_x_intent_reply_markup, fmt_price
from render_batch_video_runner import (
    _tg_send_photo,
    _tg_send_video,
    relabel_non_advisory_copy,
    resolve_operator_target,
)
from video_assets_3d import BRAND_FULL, BRAND_NAME, WATERMARK_HANDLE, get_bull_3d_js, probe_audio_duration_sec
from video_signal import _ensure_playwright, _get_lw_charts_script_tags
from video_signal_v2 import (
    V2_FOOT_H,
    V2_LEFT_W,
    V2_RIGHT_W,
    V2_STAGE_H,
    V2_SUB_DOCK_H,
    V2_TOP_H,
    V2_VOICE_TEMPO,
    build_vertical_rocket_arrow_svg_html,
    build_vertical_rocket_arrow_update_js,
)
from voice_bull_v2 import (
    VIDEO_H_16X9,
    VIDEO_W_16X9,
    encode_16x9_mp4_with_audio,
    generate_sfx_pack_v2,
    mix_bed_with_tts_track,
    render_bgm_sfx_bed,
    synth_bull_voice_v2,
)

REPORT_IN_FPS = 6
REPORT_OUT_FPS = 30
REPORT_THUMB_INTRO_SEC = 2.0
TOP4_BODY_SEC = 270.0
MONDAY_BODY_SEC = 240.0
TELEGRAM_SAFE_MAX_BYTES = 48 * 1024 * 1024
CINEMA_CHAP_H = 34
CINEMA_STAGE_H = V2_STAGE_H - CINEMA_CHAP_H  # 898 - 34 = 864px (exact 1080px vertical budget)

FORBIDDEN_CINEMA_RE = re.compile(
    r"\bTP\s*[1-5]?\b|take[\s-]*profit|\bwin[\s-]*rate\b|\btrack\s*[a-h]\b|\btrack_[a-h]\b|\btrailing\b|close\s*ref|\bN\s*=|\btotal\s+scans?\b|\brumble\b",
    re.IGNORECASE,
)


def assert_cinema_compliant(text: str) -> str:
    """Guarantee ZERO TP / Win Rate / Track A–H / Trailing / Close Ref / Rumble / N= leaks."""
    s = str(text or "")
    assert_zero_tip_text(s)
    m = FORBIDDEN_CINEMA_RE.search(s)
    if m:
        raise ValueError(f"Non-compliant term detected in cinema report output: {m.group(0)!r}")
    return s


def _ascii_clean(text: Any, fallback: str = "") -> str:
    s = re.sub(r"[^\x20-\x7E·→•▲▼★✓⚡📍🏁🔒–—]", " ", str(text or ""))
    s = re.sub(r"\s+", " ", s).strip()
    return s or fallback


def _base_coin(sym: Any) -> str:
    u = str(sym or "").upper().strip()
    return u[:-4] if u.endswith("USDT") and len(u) > 4 else (u or "ALT")


def _extract_r1_r3_levels(item: Dict[str, Any], ref_p: float) -> Tuple[float, float, float]:
    lvs = list(item.get("levels") or [])
    p1 = to_float(lvs[0].get("price"), ref_p * 1.06) if len(lvs) > 0 and isinstance(lvs[0], dict) else ref_p * 1.06
    p2 = to_float(lvs[1].get("price"), ref_p * 1.12) if len(lvs) > 1 and isinstance(lvs[1], dict) else ref_p * 1.12
    p3 = to_float(lvs[2].get("price"), ref_p * 1.20) if len(lvs) > 2 and isinstance(lvs[2], dict) else ref_p * 1.20
    if p1 <= ref_p:
        p1 = ref_p * 1.06
    if p2 <= p1:
        p2 = p1 * 1.06
    if p3 <= p2:
        p3 = p2 * 1.07
    return p1, p2, p3


def _build_bundled_candle_series(item: Dict[str, Any], is_missed: bool = False) -> Tuple[List[Dict[str, Any]], int, str, int]:
    """Convert Lightsail-bundled OHLCV compact rows into LightweightCharts bars + MA5/9/20 + exact entryBarIdx."""
    raw = list(item.get("candles_15m") or [])
    tf_name, step_sec = "15m", 900
    if len(raw) < 16:
        raw_1h = list(item.get("candles_1h") or [])
        if len(raw_1h) > len(raw):
            raw = raw_1h
            tf_name, step_sec = "1H", 3600

    ref_p = max(1e-8, to_float(item.get("ref_price"), 1.0))
    peak_p = max(ref_p * 1.02, to_float(item.get("peak_price_7d"), ref_p * (1.0 + max(0.05, to_float(item.get("peak_pct_7d"), 10.0) / 100.0))))
    sl_p = to_float(item.get("sl_price"), ref_p * 0.94)
    det_sec = int(to_float(item.get("detected_at"), 1_800_000_000))

    if len(raw) < 8:
        # Offline/unit-test safe deterministic bars (never used when Lightsail bundles real candles)
        bars_out = []
        n_tot = 96
        ent_idx = 36
        cur = ref_p * 0.96
        for i in range(n_tot):
            t_s = det_sec - (ent_idx - i) * step_sec
            if i < ent_idx:
                nxt = ref_p * (0.96 + 0.04 * (i / max(1, ent_idx)))
            elif is_missed:
                prog = (i - ent_idx) / max(1, n_tot - ent_idx - 1)
                if prog < 0.35:
                    nxt = ref_p - (ref_p - sl_p * 0.995) * (prog / 0.35)
                else:
                    post_hi = ref_p * (1.0 + max(0.04, to_float(item.get("post_high_pct"), 8.0) / 100.0))
                    nxt = sl_p + (post_hi - sl_p) * ((prog - 0.35) / 0.65)
            else:
                prog = (i - ent_idx) / max(1, n_tot - ent_idx - 1)
                nxt = ref_p + (peak_p - ref_p) * min(1.0, prog * 1.15)
            hi = max(cur, nxt) * 1.008
            lo = min(cur, nxt) * 0.992
            bars_out.append({"t": t_s, "o": cur, "h": hi, "l": lo, "c": nxt, "v": 1500.0 + i * 25.0})
            cur = nxt
        df = pd.DataFrame(bars_out)
    else:
        rows = []
        for r in raw[-260:]:
            if not isinstance(r, (list, tuple)) or len(r) < 5:
                continue
            ts_raw = int(to_float(r[0], 0))
            t_s = ts_raw // 1000 if ts_raw > 10_000_000_000 else ts_raw
            rows.append({
                "t": t_s,
                "o": to_float(r[1], ref_p),
                "h": to_float(r[2], ref_p),
                "l": to_float(r[3], ref_p),
                "c": to_float(r[4], ref_p),
                "v": to_float(r[5], 1000.0) if len(r) > 5 else 1000.0,
            })
        df = pd.DataFrame(rows).sort_values("t", ascending=True).drop_duplicates(subset=["t"], keep="last").reset_index(drop=True)

    df["ma5"] = df["c"].rolling(5, min_periods=1).mean()
    df["ma9"] = df["c"].rolling(9, min_periods=1).mean()
    df["ma20"] = df["c"].rolling(20, min_periods=1).mean()

    entry_idx = max(4, len(df) // 3)
    if det_sec > 0 and len(df) > 0:
        diffs = (df["t"].astype("int64") - det_sec).abs()
        best_i = int(diffs.idxmin())
        entry_idx = max(4, min(len(df) - 2, best_i))

    out_bars = df.to_dict(orient="records")
    return out_bars, entry_idx, tf_name, step_sec


def _normalize_cinema_item(raw: Dict[str, Any], *, is_missed: bool = False) -> Dict[str, Any]:
    sym = str(raw.get("symbol") or "ALTUSDT").upper().strip()
    base = _base_coin(sym)
    ref_p = max(1e-8, to_float(raw.get("ref_price"), 1.0))
    sl_p = to_float(raw.get("sl_price"), ref_p * 0.94)
    if sl_p <= 0 or sl_p >= ref_p:
        sl_p = ref_p * 0.94
    sl_pct = -abs(to_float(raw.get("sl_pct"), (sl_p - ref_p) / ref_p * 100.0))
    peak_pct = max(0.0, to_float(raw.get("peak_pct_7d"), compute_signal_peak_pct(raw)))
    peak_p = to_float(raw.get("peak_price_7d"), ref_p * (1.0 + peak_pct / 100.0))
    if peak_p <= ref_p and peak_pct > 0:
        peak_p = ref_p * (1.0 + peak_pct / 100.0)
    r1_p, r2_p, r3_p = _extract_r1_r3_levels(raw, ref_p)
    hi_lv = int(max(to_float(raw.get("highest_level_reached"), 0), 3 if peak_p >= r3_p else (2 if peak_p >= r2_p else (1 if peak_p >= r1_p else 0))))
    hold_time = str(raw.get("hold_time") or "--").strip()
    exch = "Bybit Excl" if str(raw.get("exchange") or "").upper() == "BYBIT_EXCLUSIVE" else "Binance"
    ch = "SWING" if str(raw.get("channel_type") or "").upper() == "SWING" else "SHORT-TERM"
    conf_tag = _ascii_clean(raw.get("confluence_tag") or "Bull Engine Confluence", "Bull Engine Confluence")
    conf_score = int(max(1, min(5, int(to_float(raw.get("confluence_score"), 4)))))
    reasons = [
        _ascii_clean(relabel_non_advisory_copy(r), "Multi-Factor Confluence")
        for r in (raw.get("reasons") or [])
        if str(r).strip()
    ][:4]
    if not reasons:
        reasons = [conf_tag, f"{exch} · {ch}", f"Hold Time: {hold_time}"]
    post_hi_pct = round(max(0.0, to_float(raw.get("post_high_pct"), 0.0)), 1)
    regime = _ascii_clean(raw.get("btc_macro_regime") or "BTC_NEUTRAL_MACRO", "BTC_NEUTRAL_MACRO")

    if is_missed:
        autopsy_lbl = "Liquidity Sweep Rebound" if post_hi_pct >= 8.0 else "Structure Invalidation"
        lesson_en = (
            "Respect hard SL discipline even when post-sweep rebounds occur."
            if post_hi_pct >= 8.0
            else "Tight invalidation caps downside when structure fails under macro chop."
        )
    else:
        autopsy_lbl = conf_tag
        lesson_en = f"Detected Ref {fmt_price(ref_p)} → Peak +{peak_pct:.1f}% (Hold {hold_time})"

    icon_b64 = str(raw.get("icon_b64") or "").strip()
    sector_val = str(raw.get("sector") or "").strip()
    if not icon_b64 and str(os.getenv("BCS_OFFLINE_TEST") or "").strip() != "1":
        try:
            cmeta = fetch_coin_meta(sym, timeout_sec=3.0) or {}
            if not sector_val and cmeta.get("sector"):
                sector_val = str(cmeta.get("sector"))
            icon_b64 = (
                download_coin_icon_b64(
                    cmeta.get("icon_url") or raw.get("icon_url") or "",
                    base_coin=base,
                    timeout_sec=3.0,
                )
                or ""
            )
        except Exception:
            icon_b64 = ""

    candles, entry_idx, tf_name, step_sec = _build_bundled_candle_series(raw, is_missed=is_missed)
    return {
        "symbol": sym,
        "base_coin": base,
        "icon_b64": icon_b64,
        "is_missed": is_missed,
        "exchange": exch,
        "channel_type": ch,
        "sector": _ascii_clean(sector_val or "Perpetual Altcoin", "Perpetual Altcoin"),
        "track_short": conf_tag,  # Strictly non-leaky tag (ZERO Track A–H!)
        "confluence_score": conf_score,
        "reasons": reasons,
        "ref_price": ref_p,
        "sl_price": sl_p,
        "sl_pct": round(sl_pct, 1),
        "peak_price": peak_p,
        "peak_pct": round(peak_pct, 1),
        "hold_time": hold_time,
        "r1": r1_p,
        "r2": r2_p,
        "r3": r3_p,
        "r1_hit": hi_lv >= 1,
        "r2_hit": hi_lv >= 2,
        "r3_hit": hi_lv >= 3,
        "r_stage": min(3, hi_lv),
        "post_high_pct": post_hi_pct,
        "autopsy_post_high_pct": post_hi_pct,
        "btc_macro_regime": regime,
        "autopsy_type": autopsy_lbl,
        "lesson_en": lesson_en,
        "candles": candles,
        "entry_idx": entry_idx,
        "tf_name": tf_name,
        "step_sec": step_sec,
    }


def _build_i18n_cinema_subs(kind: str, **kw: Any) -> Dict[str, str]:
    """Generate genuine localized Spanish, Portuguese (BR), and Japanese subtitles for cinema reports."""
    base = str(kw.get("base") or "")
    peak = to_float(kw.get("peak"), 0.0)
    hold = str(kw.get("hold") or "--")
    rank = int(to_float(kw.get("rank"), 1))
    date_str = str(kw.get("date_str") or "")
    syms = str(kw.get("syms") or "")
    sl_p = to_float(kw.get("sl_p"), -6.0)
    mfe = to_float(kw.get("mfe"), 0.0)
    post_hi = to_float(kw.get("post_hi"), 0.0)
    top_cnt = int(to_float(kw.get("top_cnt"), 2))
    sl_cnt = int(to_float(kw.get("sl_cnt"), 2))
    ref_s = str(kw.get("ref_s") or "")
    tag = str(kw.get("tag") or "")
    r_stage = int(to_float(kw.get("r_stage"), 0))
    if kind == "top4_intro":
        return {
            "sub_es": f"B.C.S TOP 4 REPLAY ({syms}) · Repetición de velas reales y zonas de resistencia",
            "sub_pt_br": f"B.C.S TOP 4 REPLAY ({syms}) · Replay real de candles e mapa de resistência",
            "sub_ja": f"B.C.S TOP 4 ピークリプレイ ({syms}) · 実チャート検証とレジスタンス分析",
        }
    if kind == "top4_before":
        return {
            "sub_es": f"#{rank} ${base} · Pico +{peak:.1f}% · Duración {hold} · Referencia de detección",
            "sub_pt_br": f"#{rank} ${base} · Pico +{peak:.1f}% · Duração {hold} · Referência inicial",
            "sub_ja": f"#{rank} ${base} · ピーク +{peak:.1f}% · 保有 {hold} · 検出時の基準チャート",
        }
    if kind == "top4_replay":
        r_es = f"superando R1–R{r_stage}" if r_stage > 0 else "expandiendo tras la detección"
        r_pt = f"rompendo R1–R{r_stage}" if r_stage > 0 else "expandindo após a detecção"
        r_ja = f"R1〜R{r_stage}レジスタンスを突破" if r_stage > 0 else "検出後に大きく上昇"
        return {
            "sub_es": f"${base} Replay en vivo · {r_es} hasta +{peak:.1f}%",
            "sub_pt_br": f"${base} Replay ao vivo · {r_pt} até +{peak:.1f}%",
            "sub_ja": f"${base} ライブ検証 · {r_ja}し最大 +{peak:.1f}% に到達",
        }
    if kind == "top4_reveal":
        return {
            "sub_es": f"${base} Estrategia cerrada · Ref {ref_s} → Pico +{peak:.1f}% · {hold} · {tag}",
            "sub_pt_br": f"${base} Estratégia encerrada · Ref {ref_s} → Pico +{peak:.1f}% · {hold} · {tag}",
            "sub_ja": f"${base} 戦略終了 · 基準 {ref_s} → ピーク +{peak:.1f}% · {hold} · {tag}",
        }
    if kind == "top4_outro":
        return {
            "sub_es": f"TOP 4 Replay completado · Sigue a {WATERMARK_HANDLE} para próximos escaneos",
            "sub_pt_br": f"TOP 4 Replay concluído · Siga {WATERMARK_HANDLE} para os próximos scans",
            "sub_ja": f"TOP 4 リプレイ完了 · 次回スキャンは {WATERMARK_HANDLE} をフォロー",
        }
    if kind == "mon_intro":
        return {
            "sub_es": f"Resumen Semanal ({date_str}) · TOP {top_cnt} Picos y {sl_cnt} Revisiones SL",
            "sub_pt_br": f"Revisão Semanal ({date_str}) · TOP {top_cnt} Picos e {sl_cnt} Revisões SL",
            "sub_ja": f"月曜週間レビュー ({date_str}) · TOP {top_cnt} ピーク＆SL {sl_cnt} 振り返り",
        }
    if kind == "mon_top_before":
        return {
            "sub_es": f"TOP #{rank} ${base} (+{peak:.1f}%) · {hold} · Referencia de detección",
            "sub_pt_br": f"TOP #{rank} ${base} (+{peak:.1f}%) · {hold} · Referência de detecção",
            "sub_ja": f"TOP #{rank} ${base} (+{peak:.1f}%) · 保有 {hold} · 検出基準価格",
        }
    if kind == "mon_top_replay":
        return {
            "sub_es": f"${base} Replay de velas · Superando resistencias hasta +{peak:.1f}%",
            "sub_pt_br": f"${base} Replay de candles · Rompendo resistências até +{peak:.1f}%",
            "sub_ja": f"${base} チャート検証 · レジスタンスを突破し +{peak:.1f}% まで伸長",
        }
    if kind == "mon_top_reveal":
        return {
            "sub_es": f"${base} Confluencia: {tag} · Pico +{peak:.1f}% · {hold}",
            "sub_pt_br": f"${base} Confluência: {tag} · Pico +{peak:.1f}% · {hold}",
            "sub_ja": f"${base} 構造要因: {tag} · ピーク +{peak:.1f}% · {hold}",
        }
    if kind == "mon_sl_replay":
        return {
            "sub_es": f"Revisión SL #{rank} ${base} · +{mfe:.1f}% Pico → {sl_p:.1f}% SL → 24H Post +{post_hi:.1f}%",
            "sub_pt_br": f"Revisão SL #{rank} ${base} · +{mfe:.1f}% Pico → {sl_p:.1f}% SL → 24H Pós +{post_hi:.1f}%",
            "sub_ja": f"SL検証 #{rank} ${base} · +{mfe:.1f}% 後 {sl_p:.1f}% SL → 24H後 +{post_hi:.1f}%",
        }
    if kind == "mon_sl_card":
        return {
            "sub_es": f"Lección de gestión de riesgo (${base}): disciplina estricta de invalidación SL",
            "sub_pt_br": f"Lição de gestão de risco (${base}): disciplina estrita de invalidação SL",
            "sub_ja": f"リスク管理の教訓 (${base}): 明確なSL無効化ルールの徹底",
        }
    return {
        "sub_es": f"Resumen semanal completado · Sigue a {WATERMARK_HANDLE}",
        "sub_pt_br": f"Revisão semanal concluída · Siga {WATERMARK_HANDLE}",
        "sub_ja": f"週間レビュー完了 · 最新スキャンは {WATERMARK_HANDLE} をフォロー",
    }


def build_cinema_script_bundle(mode: str, payload: Dict[str, Any]) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Build zero-TP, zero-Track, `@bcs_scn` dynamic-timeline cinema narration + localized ES/PT/JA captions + SFX + chapters."""
    os.environ["BCS_NO_EXCHANGE_API"] = "1"
    m = "top4" if str(mode or "top4").lower().strip() in ("top3", "top4") else "monday"
    date_str = _ascii_clean(payload.get("date_str") or datetime.now(tz=timezone.utc).strftime("%Y-%m-%d"))
    intro_s = REPORT_THUMB_INTRO_SEC
    sfx_schedule: List[Dict[str, Any]] = [{"key": "bull_snort", "at": round(0.40 + intro_s, 2), "vol": 0.78}]
    segments: List[Dict[str, Any]] = []
    chapters: List[Dict[str, Any]] = []
    timeline_slots: List[Dict[str, Any]] = []

    if m == "top4":
        raw_items = list(payload.get("items") or [])[:4]
        items = [_normalize_cinema_item(it, is_missed=False) for it in raw_items]
        intro_dur = 15.0
        slot_dur = 60.0
        outro_dur = 15.0
        outro_start = intro_dur + slot_dur * len(items)
        body_tot = outro_start + outro_dur
        syms_en = ", ".join(it["base_coin"] for it in items) or "Altcoins"
        chapters = [
            {"t": 0.0, "label_en": "Cover · TOP 4 Peak Replay"},
            {"t": round(intro_s, 1), "label_en": "Opening · TOP 4 Peak Leaderboard"},
        ]
        for i, it in enumerate(items):
            r_lbl = f"R{it['r_stage']} Cleared" if it["r_stage"] > 0 else "Strategy Closed"
            t_slot_s = intro_dur + i * slot_dur
            chapters.append({"t": round(intro_s + t_slot_s, 1), "label_en": f"#{i+1} {it['base_coin']} +{it['peak_pct']:.1f}% ({r_lbl})"})
            timeline_slots.append({
                "kind": "win", "itemIdx": i, "chapId": f"coin_{i}",
                "tStart": t_slot_s, "tEnd": t_slot_s + slot_dur, "beforeDur": 10.0, "replayDur": 28.0,
            })
        chapters.append({"t": round(intro_s + outro_start, 1), "label_en": "TOP 4 Recap & Follow @bcs_scn"})

        segments.append({
            "key": "intro",
            "t0": round(intro_s + 0.9, 2),
            "t1": round(intro_s + 14.2, 2),
            "sub_en": f"B.C.S TOP 4 PEAK REPLAY ({syms_en}) · Real Candle Replay & Confluence Review",
            "tts_en": f"Bullish Coin Scanner TOP 4 Peak Replay: {syms_en}! Watch each real dual-exchange candle replay from detection reference to peak expansion. Let's roll the tape!",
            **_build_i18n_cinema_subs("top4_intro", syms=syms_en),
        })

        for idx, it in enumerate(items):
            t_b = intro_s + intro_dur + idx * slot_dur
            base = it["base_coin"]
            peak = it["peak_pct"]
            hold = it["hold_time"]
            tag = it["track_short"]
            r_stage = it["r_stage"]
            sfx_schedule.extend([
                {"key": "whoosh", "at": round(t_b + 0.2, 2), "vol": 0.42},
                {"key": "lock", "at": round(t_b + 10.2, 2), "vol": 0.45},
            ])
            if r_stage >= 1:
                sfx_schedule.append({"key": "tp1", "at": round(t_b + 19.0, 2), "vol": 0.48})
            if r_stage >= 2:
                sfx_schedule.append({"key": "tp2", "at": round(t_b + 27.5, 2), "vol": 0.50})
            if r_stage >= 3:
                sfx_schedule.append({"key": "tp3", "at": round(t_b + 38.2, 2), "vol": 0.62})
            else:
                sfx_schedule.append({"key": "tick", "at": round(t_b + 38.2, 2), "vol": 0.48})

            segments.append({
                "key": f"top4_{idx}_before",
                "t0": round(t_b + 0.6, 2),
                "t1": round(t_b + 9.4, 2),
                "sub_en": f"#{idx+1} ${base} · Peak +{peak:.1f}% · Hold {hold} · Original Detection Ref",
                "tts_en": f"Number {idx+1}, {base}, reaching plus {peak:.1f} percent peak over {hold}. Here was the original chart structure at detection reference.",
                **_build_i18n_cinema_subs("top4_before", rank=idx + 1, base=base, peak=peak, hold=hold),
            })
            r_desc = (
                f"clearing R1, R2 and R3 up to plus {peak:.1f} percent peak"
                if r_stage >= 3
                else (
                    f"clearing R1 and R2 up to plus {peak:.1f} percent peak"
                    if r_stage == 2
                    else (
                        f"clearing R1 resistance up to plus {peak:.1f} percent peak"
                        if r_stage == 1
                        else f"expanding to plus {peak:.1f} percent peak before closing"
                    )
                )
            )
            segments.append({
                "key": f"top4_{idx}_replay",
                "t0": round(t_b + 10.6, 2),
                "t1": round(t_b + 37.2, 2),
                "sub_en": f"${base} Live Replay · {r_desc.title()}",
                "tts_en": f"Now watch the live candles for {base} unfold after detection, {r_desc}.",
                **_build_i18n_cinema_subs("top4_replay", base=base, peak=peak, r_stage=r_stage),
            })
            segments.append({
                "key": f"top4_{idx}_reveal",
                "t0": round(t_b + 38.6, 2),
                "t1": round(t_b + 59.2, 2),
                "sub_en": f"${base} Strategy Closed · Ref {fmt_price(it['ref_price'])} → Peak +{peak:.1f}% · Hold {hold} · {tag}",
                "tts_en": f"Strategy closed for {base} at plus {peak:.1f} percent peak over {hold}. Bull Engine confluence: {tag}, confirmed under {it['btc_macro_regime'].replace('_', ' ').lower()}.",
                **_build_i18n_cinema_subs("top4_reveal", base=base, peak=peak, hold=hold, ref_s=fmt_price(it["ref_price"]), tag=tag),
            })

        segments.append({
            "key": "outro",
            "t0": round(intro_s + outro_start + 0.8, 2),
            "t1": round(intro_s + body_tot - 1.0, 2),
            "sub_en": f"TOP 4 Peak Replay Complete · Follow {WATERMARK_HANDLE} for Live Scans",
            "tts_en": "That wraps our TOP 4 strategy closed peak replay. Follow B C S Bull Engine and turn on alerts for the next cycle.",
            **_build_i18n_cinema_subs("top4_outro"),
        })
        bundle = {
            "mode": "top3",  # compatible with render_report_thumbnail_html
            "date_str": date_str,
            "total_sec": float(body_tot + intro_s),
            "intro_sec": float(intro_s),
            "intro_end": float(intro_dur),
            "outro_start": float(outro_start),
            "timeline_slots": timeline_slots,
            "chapters": chapters,
            "sfx_schedule": sfx_schedule,
            "segments": segments,
            "picks": items,
        }
    else:
        top2 = [_normalize_cinema_item(it, is_missed=False) for it in list(payload.get("top2") or [])[:2]]
        sl2 = [_normalize_cinema_item(it, is_missed=True) for it in list(payload.get("sl2") or [])[:2]]
        items = top2 + sl2
        metrics = dict(payload.get("metrics") or {})
        intro_dur = 20.0
        win_dur = 50.0
        sl_dur = 45.0
        outro_dur = 30.0
        cur_t = intro_dur
        chapters = [
            {"t": 0.0, "label_en": "Cover · Monday Weekly Review"},
            {"t": round(intro_s, 1), "label_en": f"Previous Week ({date_str}) · Summary"},
        ]
        sl_summary_tts = (
            f"and {len(sl2)} invalidation lessons"
            if sl2
            else "with zero invalidations this week"
        )
        sl_summary_sub = f"{len(sl2)} Invalidation Reviews" if sl2 else "0 Invalidations"
        segments.append({
            "key": "intro",
            "t0": round(intro_s + 0.9, 2),
            "t1": round(intro_s + 19.2, 2),
            "sub_en": f"Monday Weekly Review ({date_str}) · TOP {len(top2)} Peak Moves & {sl_summary_sub}",
            "tts_en": f"Bullish Coin Scanner Monday Review for {date_str}. Let's review our TOP {len(top2)} peak moves {sl_summary_tts}.",
            **_build_i18n_cinema_subs("mon_intro", date_str=date_str, top_cnt=len(top2), sl_cnt=len(sl2)),
        })
        for idx, it in enumerate(top2):
            t_b = intro_s + cur_t
            chapters.append({"t": round(t_b, 1), "label_en": f"TOP #{idx+1} {it['base_coin']} (+{it['peak_pct']:.1f}%)"})
            timeline_slots.append({
                "kind": "win", "itemIdx": idx, "chapId": f"top_{idx}",
                "tStart": cur_t, "tEnd": cur_t + win_dur, "beforeDur": 10.0, "replayDur": 22.0,
            })
            base, peak, hold = it["base_coin"], it["peak_pct"], it["hold_time"]
            sfx_schedule.append({"key": "whoosh", "at": round(t_b + 0.2, 2), "vol": 0.42})
            if it["r_stage"] >= 1:
                sfx_schedule.append({"key": "tp1", "at": round(t_b + 14.5, 2), "vol": 0.48})
            if it["r_stage"] >= 2:
                sfx_schedule.append({"key": "tp2", "at": round(t_b + 22.0, 2), "vol": 0.50})
            if it["r_stage"] >= 3:
                sfx_schedule.append({"key": "tp3", "at": round(t_b + 32.2, 2), "vol": 0.62})
            segments.extend([
                {
                    "key": f"mon_top_{idx}_before",
                    "t0": round(t_b + 0.6, 2),
                    "t1": round(t_b + 9.4, 2),
                    "sub_en": f"TOP #{idx+1} ${base} (+{peak:.1f}%) · Hold {hold} · Detection Reference",
                    "tts_en": f"Weekly Top {idx+1}: {base}, expanding plus {peak:.1f} percent over {hold}. Here is the original detection setup.",
                    **_build_i18n_cinema_subs("mon_top_before", rank=idx + 1, base=base, peak=peak, hold=hold),
                },
                {
                    "key": f"mon_top_{idx}_replay",
                    "t0": round(t_b + 10.5, 2),
                    "t1": round(t_b + 31.4, 2),
                    "sub_en": f"${base} Live Candle Replay · Clearing Resistance to +{peak:.1f}% Peak",
                    "tts_en": f"Replaying {base} live candles as price clears resistance zones up to plus {peak:.1f} percent peak.",
                    **_build_i18n_cinema_subs("mon_top_replay", base=base, peak=peak),
                },
                {
                    "key": f"mon_top_{idx}_reveal",
                    "t0": round(t_b + 32.6, 2),
                    "t1": round(t_b + 49.4, 2),
                    "sub_en": f"${base} Confluence: {it['track_short']} · Peak +{peak:.1f}% · Hold {hold}",
                    "tts_en": f"Key structure behind {base}: {it['track_short']} with clean macro regime alignment.",
                    **_build_i18n_cinema_subs("mon_top_reveal", base=base, peak=peak, hold=hold, tag=it["track_short"]),
                },
            ])
            cur_t += win_dur

        for idx, it in enumerate(sl2):
            t_b = intro_s + cur_t
            chapters.append({"t": round(t_b, 1), "label_en": f"Regret SL #{idx+1} {it['base_coin']} ({it['sl_pct']:.1f}%)"})
            timeline_slots.append({
                "kind": "sl", "itemIdx": len(top2) + idx, "chapId": f"sl_{idx}",
                "tStart": cur_t, "tEnd": cur_t + sl_dur, "beforeDur": 0.0, "replayDur": 22.0,
            })
            base, sl_p, mfe, post_hi = it["base_coin"], it["sl_pct"], it["peak_pct"], it["post_high_pct"]
            sfx_schedule.extend([
                {"key": "whoosh", "at": round(t_b + 0.2, 2), "vol": 0.42},
                {"key": "tick", "at": round(t_b + 22.2, 2), "vol": 0.45},
            ])
            segments.extend([
                {
                    "key": f"mon_missed_{idx}_replay",
                    "t0": round(t_b + 0.6, 2),
                    "t1": round(t_b + 21.4, 2),
                    "sub_en": f"Regret SL #{idx+1} ${base} · +{mfe:.1f}% Peak → {sl_p:.1f}% SL → 24H Post +{post_hi:.1f}%",
                    "tts_en": f"Invalidation review {idx+1}: {base}, invalidated at {sl_p:.1f} percent after touching plus {mfe:.1f} percent, followed by a 24-hour post-stop path of plus {post_hi:.1f} percent.",
                    **_build_i18n_cinema_subs("mon_sl_replay", rank=idx + 1, base=base, sl_p=sl_p, mfe=mfe, post_hi=post_hi),
                },
                {
                    "key": f"mon_missed_{idx}_card",
                    "t0": round(t_b + 22.5, 2),
                    "t1": round(t_b + 44.2, 2),
                    "sub_en": f"{it['autopsy_type']} · {it['lesson_en']}",
                    "tts_en": f"Review takeaway for {base}: {it['autopsy_type']}. {it['lesson_en']}",
                    **_build_i18n_cinema_subs("mon_sl_card", base=base),
                },
            ])
            cur_t += sl_dur

        outro_start = cur_t
        body_tot = outro_start + outro_dur
        chapters.append({"t": round(intro_s + outro_start, 1), "label_en": "Weekly Scorecard & Next Week Focus"})
        segments.append({
            "key": "outro",
            "t0": round(intro_s + outro_start + 0.8, 2),
            "t1": round(intro_s + body_tot - 1.0, 2),
            "sub_en": f"Monday Weekly Review Complete · Follow {WATERMARK_HANDLE}",
            "tts_en": "That concludes our Monday weekly scorecard across Binance and Bybit Exclusive. Follow B C S Bull Engine for the week ahead.",
            **_build_i18n_cinema_subs("mon_outro"),
        })
        bundle = {
            "mode": "monday",
            "date_str": date_str,
            "total_sec": float(body_tot + intro_s),
            "intro_sec": float(intro_s),
            "intro_end": float(intro_dur),
            "outro_start": float(outro_start),
            "timeline_slots": timeline_slots,
            "chapters": chapters,
            "sfx_schedule": sfx_schedule,
            "segments": segments,
            "top2": top2,
            "missed2": sl2,
            "metrics": metrics,
        }

    for sg in segments:
        assert_cinema_compliant(sg["sub_en"])
        assert_cinema_compliant(sg["tts_en"])
        for loc_k in ("sub_es", "sub_pt_br", "sub_ja"):
            if sg.get(loc_k):
                assert_cinema_compliant(sg[loc_k])
        sg["sub_ko_jp"] = sg["sub_en"]
        sg["ko_meaning"] = sg["sub_en"]
    return bundle, items


def render_cinema_report_html(bundle: Dict[str, Any], items: List[Dict[str, Any]]) -> str:
    """Render 1920x1080 LightweightCharts + 3D Cyber Bull + Vertical Rocket Arrow cinema HTML (100% R1–R3, ZERO TP/Track)."""
    mode = bundle["mode"]
    total_sec = float(bundle["total_sec"])
    bull_js = get_bull_3d_js()
    lw_tags = _get_lw_charts_script_tags()

    js_items = []
    for idx_i, it in enumerate(items):
        entry_p = it["ref_price"]
        sl_p = it["sl_price"]
        peak_p = it["peak_price"]
        candles_raw = it["candles"]
        entry_idx = it["entry_idx"]
        step_sec = it["step_sec"]

        pre_bars = candles_raw[: max(1, entry_idx + 1)]
        pre_lo = min([to_float(b["l"], entry_p) for b in pre_bars] + [sl_p * 0.99, entry_p * 0.96])
        pre_hi = max([to_float(b["h"], entry_p) for b in pre_bars] + [entry_p * 1.12])
        if pre_hi <= pre_lo:
            pre_lo, pre_hi = entry_p * 0.94, entry_p * 1.10
        pre_span = max(pre_hi - pre_lo, entry_p * 0.05)
        post_hi_all = max([to_float(b["h"], peak_p) for b in candles_raw] + [peak_p])
        up_comp = float(np.clip((pre_span * 1.05) / max(post_hi_all - pre_hi, entry_p * 0.05), 0.16, 1.0)) if post_hi_all > pre_hi else 1.0
        down_comp = float(np.clip((pre_span * 0.25) / max(pre_lo - sl_p, entry_p * 0.01), 0.18, 1.0)) if sl_p < pre_lo else 1.0

        def _fwd(v: float) -> float:
            if v > pre_hi:
                return pre_hi + (v - pre_hi) * up_comp
            if v < pre_lo:
                return pre_lo - (pre_lo - v) * down_comp
            return v

        c_list, v_list, m5_list, m9_list, m20_list, t_strs, c_raw = [], [], [], [], [], [], []
        last_t = -1
        for b in candles_raw:
            t_s = int(to_float(b["t"], 0))
            if t_s <= last_t:
                t_s = last_t + max(60, step_sec)
            last_t = t_s
            o, h, l, c, v = to_float(b["o"]), to_float(b["h"]), to_float(b["l"]), to_float(b["c"]), to_float(b["v"], 1000.0)
            m5, m9, m20 = to_float(b["ma5"], c), to_float(b["ma9"], c), to_float(b["ma20"], c)
            c_list.append({"time": t_s, "open": _fwd(o), "high": _fwd(h), "low": _fwd(l), "close": _fwd(c)})
            c_raw.append({"o": o, "h": h, "l": l, "c": c, "m5": m5, "m9": m9, "m20": m20})
            v_list.append({"time": t_s, "value": v, "color": "rgba(16,185,129,0.40)" if c >= o else "rgba(239,68,68,0.40)"})
            m5_list.append({"time": t_s, "value": _fwd(m5)})
            m9_list.append({"time": t_s, "value": _fwd(m9)})
            m20_list.append({"time": t_s, "value": _fwd(m20)})
            t_strs.append(datetime.fromtimestamp(t_s, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC") if t_s > 0 else "UTC")

        ws_cnt = max(48, min(110, int(round(len(c_list) * 0.38)))) if c_list else 0
        ws_tail = [{"time": c_list[-1]["time"] + (i * step_sec)} for i in range(1, ws_cnt + 1)] if c_list else []

        sl_bar_idx = entry_idx
        post_bar_idx = entry_idx
        peak_bar_idx = entry_idx
        if c_raw:
            post_bars = list(enumerate(c_raw))[entry_idx:]
            if it["is_missed"]:
                sl_hits = [i for i, bb in post_bars if bb["l"] <= sl_p or bb["c"] <= sl_p]
                sl_bar_idx = sl_hits[0] if sl_hits else min(len(c_raw) - 1, entry_idx + max(4, (len(c_raw) - entry_idx) // 3))
                after_sl = c_raw[sl_bar_idx:]
                if after_sl:
                    post_bar_idx = sl_bar_idx + int(np.argmax([bb["h"] for bb in after_sl]))
            elif post_bars:
                peak_bar_idx = entry_idx + int(np.argmax([bb["h"] for _, bb in post_bars]))

        dec = 2 if entry_p >= 1000 else (3 if entry_p >= 10 else (4 if entry_p >= 1 else (5 if entry_p >= 0.01 else 6)))
        post_hi_p = entry_p * (1.0 + max(0.0, it["post_high_pct"] / 100.0))
        js_items.append({
            "key": f"{it['symbol']}_{idx_i}",
            "symbol": it["symbol"],
            "baseCoin": it["base_coin"],
            "iconB64": it.get("icon_b64") or "",
            "isMissed": it["is_missed"],
            "tfName": it["tf_name"],
            "decimals": dec,
            "highPiv": pre_hi,
            "lowPiv": pre_lo,
            "upComp": up_comp,
            "downComp": down_comp,
            "price": round(_fwd(entry_p), max(8, dec)),
            "stopPrice": round(_fwd(sl_p), max(8, dec)),
            "r1": round(_fwd(it["r1"]), max(8, dec)),
            "r2": round(_fwd(it["r2"]), max(8, dec)),
            "r3": round(_fwd(it["r3"]), max(8, dec)),
            "peakPrice": round(_fwd(peak_p), max(8, dec)),
            "postHighPrice": round(_fwd(post_hi_p), max(8, dec)),
            "r1Reached": it["r1_hit"],
            "r2Reached": it["r2_hit"],
            "r3Reached": it["r3_hit"],
            "priceStr": fmt_price(entry_p),
            "slStr": fmt_price(sl_p),
            "r1Str": fmt_price(it["r1"]),
            "r2Str": fmt_price(it["r2"]),
            "r3Str": fmt_price(it["r3"]),
            "peakStr": fmt_price(peak_p),
            "postHighStr": fmt_price(post_hi_p),
            "r1Pct": round(((it["r1"] - entry_p) / entry_p) * 100.0, 1),
            "r2Pct": round(((it["r2"] - entry_p) / entry_p) * 100.0, 1),
            "r3Pct": round(((it["r3"] - entry_p) / entry_p) * 100.0, 1),
            "peakPct": it["peak_pct"],
            "slPct": it["sl_pct"],
            "postHighPct": it["post_high_pct"],
            "holdTime": it["hold_time"],
            "stars": "★" * it["confluence_score"] + "☆" * (5 - it["confluence_score"]),
            "confTag": it["track_short"],
            "reasons": it["reasons"][:3],
            "profMeta": f"{it['exchange']} · {it['channel_type']} · {it['sector']}",
            "autopsyLabel": it["autopsy_type"],
            "lesson": it["lesson_en"],
            "regime": it["btc_macro_regime"],
            "entryBarIdx": entry_idx,
            "slBarIdx": sl_bar_idx,
            "postBarIdx": post_bar_idx,
            "peakBarIdx": peak_bar_idx,
            "candles": c_list,
            "cRaw": c_raw,
            "wsTail": ws_tail,
            "vol": v_list,
            "ma5": m5_list,
            "ma9": m9_list,
            "ma20": m20_list,
            "tAll": t_strs,
        })

    segs_ui = [{"t0": float(sg["t0"]), "t1": float(sg["t1"]), "sub": sg["sub_en"]} for sg in bundle["segments"]]
    intro_title = (
        "TOP 4 PEAK REPLAY · BULL ENGINE REVIEW"
        if mode == "top3"
        else f"MONDAY REVIEW ({bundle['date_str']}) · TOP 2 & 2 SL LESSONS"
    )
    chap_pills = [{"id": "intro", "label": "INTRO", "missed": False}]
    if mode == "top3":
        for idx_c, it_c in enumerate(items[:4], start=1):
            chap_pills.append({"id": f"coin_{idx_c - 1}", "label": f"#{idx_c} ${it_c['base_coin']}", "missed": False})
    else:
        w_cnt, m_cnt = 0, 0
        for it_c in items[:4]:
            if it_c["is_missed"]:
                m_cnt += 1
                chap_pills.append({"id": f"sl_{m_cnt - 1}", "label": f"SL #{m_cnt} ${it_c['base_coin']}", "missed": True})
            else:
                w_cnt += 1
                chap_pills.append({"id": f"top_{w_cnt - 1}", "label": f"TOP #{w_cnt} ${it_c['base_coin']}", "missed": False})
    chap_pills.append({"id": "outro", "label": "OUTRO", "missed": False})
    chap_bar_html = "".join(
        f'<span class="chap-pill{" missed" if cp["missed"] else ""}" data-chap="{html.escape(cp["id"])}">{html.escape(cp["label"])}</span>'
        for cp in chap_pills
    )

    payload_json = json.dumps({
        "mode": mode,
        "dateStr": bundle["date_str"],
        "totalSec": total_sec,
        "introSec": float(bundle["intro_sec"]),
        "introEnd": float(bundle.get("intro_end") or (15.0 if mode == "top3" else 20.0)),
        "outroStart": float(bundle.get("outro_start") or (255.0 if mode == "top3" else 210.0)),
        "slots": list(bundle.get("timeline_slots") or []),
        "fps": REPORT_IN_FPS,
        "items": js_items,
        "segments": segs_ui,
        "handle": WATERMARK_HANDLE,
        "brandFull": BRAND_FULL,
        "introTitle": intro_title,
        "defaultSub": f"{BRAND_NAME} {'TOP 4 Peak Replay' if mode == 'top3' else 'Monday Weekly Review'} · {WATERMARK_HANDLE}",
    }, ensure_ascii=False)

    wave_bars = "".join(f'<span class="wbar" style="height:{6 + (i % 5) * 2}px"></span>' for i in range(14))
    html_doc = f"""<!doctype html>
<html><head><meta charset="utf-8"/>
{lw_tags}
<style>
*{{box-sizing:border-box;margin:0;padding:0}}
body{{width:{VIDEO_W_16X9}px;height:{VIDEO_H_16X9}px;overflow:hidden;background:#050814;color:#e2e8f0;font-family:'Inter','Segoe UI',sans-serif;position:relative}}
#v2-shell{{width:{VIDEO_W_16X9}px;height:{VIDEO_H_16X9}px;display:flex;position:relative;z-index:10}}
.left-col{{width:{V2_LEFT_W}px;height:{VIDEO_H_16X9}px;display:flex;flex-direction:column;border-right:1.5px solid rgba(56,189,248,0.22);position:relative}}
.right-col{{width:{V2_RIGHT_W}px;height:{VIDEO_H_16X9}px;display:flex;flex-direction:column;padding:10px 14px;gap:7px;background:linear-gradient(180deg,#081124 0%,#050915 100%);overflow:hidden}}
.topbar{{height:{V2_TOP_H}px;padding:0 18px;display:flex;align-items:center;justify-content:space-between;background:#09142b;border-bottom:1px solid rgba(56,189,248,0.22);white-space:nowrap}}
.sym-main{{font-size:28px;font-weight:900;color:#fff}}
.tf-pill{{font-size:15px;font-weight:800;color:#38bdf8;background:rgba(56,189,248,0.12);border:1px solid rgba(56,189,248,0.38);padding:4px 13px;border-radius:999px}}
.tv-ohlc{{display:flex;gap:10px;font-size:15.5px;font-weight:800;color:#94a3b8}}
.tv-val-up{{color:#26a69a}}.tv-val-dn{{color:#ef5350}}
.chapbar{{height:{CINEMA_CHAP_H}px;padding:0 18px;display:flex;align-items:center;gap:8px;background:#071022;border-bottom:1px solid rgba(56,189,248,0.20);flex-shrink:0}}
.chap-pill{{font-size:13px;font-weight:800;color:#64748b;background:rgba(15,23,42,0.72);border:1px solid rgba(148,163,184,0.22);padding:3px 12px;border-radius:999px;white-space:nowrap}}
.chap-pill.done{{color:#34d399;border-color:rgba(16,185,129,0.45);background:rgba(16,185,129,0.12)}}
.chap-pill.active{{color:#04101f;background:#00e5ff;border-color:#00e5ff;box-shadow:0 0 12px rgba(0,229,255,0.52)}}
.chap-pill.missed.active{{color:#fff;background:#ff4d6d;border-color:#ff4d6d;box-shadow:0 0 12px rgba(255,77,109,0.52)}}
.fs-kpi-row{{display:grid;grid-template-columns:repeat(2,1fr);gap:16px}}
.fs-kpi-pill{{background:rgba(15,23,42,0.92);border:2px solid #00e676;border-radius:18px;padding:14px 22px;display:flex;align-items:center;justify-content:space-between}}
.fs-kpi-pill.sl{{border-color:#ff4d6d}}
.sub-dock{{height:{V2_SUB_DOCK_H}px;padding:4px 18px;background:#050a18;border-bottom:1px solid rgba(56,189,248,0.24);display:flex;align-items:center;justify-content:center;position:relative;z-index:75;flex-shrink:0}}
.cinema-sub-wrap{{width:100%;pointer-events:none;display:flex;justify-content:center;align-items:center}}
.cinema-sub-wrap.fs-center{{position:fixed;left:0;right:0;top:0;height:{V2_SUB_DOCK_H}px;width:{VIDEO_W_16X9}px;padding:4px 48px;background:#050a18;border-bottom:1px solid rgba(56,189,248,0.24);z-index:75}}
.cinema-sub-box{{background:rgba(4,8,20,0.92);border:1.5px solid rgba(56,189,248,0.58);border-radius:13px;padding:8px 26px;font-size:26px;font-weight:900;color:#fff;text-align:center;max-width:1380px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}}
.chart-stage{{position:relative;width:{V2_LEFT_W}px;height:{CINEMA_STAGE_H}px;background:#050814;overflow:hidden}}
#chart-el{{position:absolute;inset:4px}}
.ma-legend{{position:absolute;top:12px;left:16px;z-index:8;display:flex;gap:16px;background:rgba(6,12,28,0.90);border:1px solid #24304a;border-radius:8px;padding:6px 15px;font-size:15.5px;font-weight:800}}
#zone-overlay{{position:absolute;inset:4px;pointer-events:none;z-index:6}}
.tv-zone-green{{position:absolute;background:rgba(16,185,129,0.10);border-top:1px dashed rgba(16,185,129,0.45)}}
.tv-zone-amber{{position:absolute;background:rgba(250,204,21,0.09);border-top:1px dashed rgba(250,204,21,0.55)}}
.tv-zone-red{{position:absolute;background:rgba(239,68,68,0.14);border-bottom:1.5px dashed rgba(248,113,113,0.68)}}
#arrow-svg{{position:absolute;inset:4px;width:{V2_LEFT_W - 8}px;height:{CINEMA_STAGE_H - 8}px;pointer-events:none;z-index:10;opacity:0}}
.tv-tag{{position:absolute;padding:6px 12px;border-radius:8px;font-size:15.5px;font-weight:900;color:#04101f;box-shadow:0 4px 14px rgba(0,0,0,0.48);opacity:0;white-space:nowrap;z-index:11}}
.tv-measure-box{{position:absolute;background:rgba(16,185,129,0.95);color:#fff;font-size:17px;font-weight:900;padding:7px 15px;border-radius:9px;border:1.5px solid #34d399;opacity:0;z-index:12;white-space:nowrap}}
#reveal-float-card{{position:absolute;top:56px;left:14px;max-width:560px;background:rgba(6,14,32,0.90);border:1.8px solid #00ff9d;border-radius:14px;padding:11px 16px;z-index:28;display:none}}
#reveal-float-card.missed{{border-color:#ff4d6d;background:rgba(24,8,16,0.92)}}
.rfc-kicker{{font-size:13.5px;font-weight:900;margin-bottom:4px}}
.rfc-title{{font-size:21px;font-weight:950;color:#fff;margin-bottom:6px}}
.rfc-bullets{{list-style:none;display:flex;flex-direction:column;gap:4px;font-size:15.5px;font-weight:700;color:#e2e8f0}}
.footbar{{height:{V2_FOOT_H}px;padding:0 18px;display:flex;align-items:center;justify-content:space-between;background:#060c1d;border-top:1px solid rgba(148,163,184,0.14);font-size:14.5px;font-weight:700;color:#94a3b8}}
.kpi-card{{background:linear-gradient(135deg,#0d1b38,#091229);border:1.5px solid rgba(0,229,255,0.48);border-radius:13px;padding:9px 14px;flex-shrink:0}}
.kpi-card.missed{{background:linear-gradient(135deg,#2a0d18,#150812);border-color:rgba(255,77,109,0.58)}}
.kpi-title{{font-size:16px;font-weight:900;color:#67e8f9}}
.kpi-val{{font-size:50px;font-weight:950;color:#00ff9d;line-height:1.05;margin-top:2px}}
.kpi-sub{{font-size:16px;font-weight:800;color:#cbd5e1;margin-top:3px}}
.profile-card{{background:rgba(15,23,42,0.90);border:1px solid rgba(148,163,184,0.26);border-radius:12px;padding:8px 12px;display:flex;gap:11px;align-items:center;flex-shrink:0}}
.prof-meta{{font-size:15.5px;font-weight:900;color:#93c5fd}}
.prof-sum{{font-size:15px;color:#e2e8f0;margin-top:2px}}
.zone-list{{display:flex;flex-direction:column;gap:5px;flex:1;justify-content:center;min-height:0}}
.z-row{{background:rgba(15,23,42,0.78);border:1.2px solid rgba(148,163,184,0.20);border-radius:10px;padding:7px 11px}}
.z-row.waiting{{opacity:0.46}}
.z-row.arrived{{opacity:1.0;border-color:rgba(56,189,248,0.52)}}
.z-row.active{{opacity:1.0;border-color:#00ff9d;background:rgba(16,185,129,0.18)}}
.z-row.missed-active{{opacity:1.0;border-color:#ff4d6d;background:rgba(255,77,109,0.18)}}
.z-row-top{{display:flex;justify-content:space-between;align-items:center;font-size:20px;font-weight:950}}
.z-badge{{padding:3px 9px;border-radius:6px;font-size:15px;color:#04101f;font-weight:900}}
.z-px{{color:#f8fafc;font-size:20px;font-weight:900}}
.z-pct{{font-size:21px;font-weight:950}}
.z-exp{{font-size:15.5px;color:#cbd5e1;margin-top:3px}}
.bot-bull-panel{{display:flex;flex-direction:column;align-items:center;justify-content:center;background:rgba(9,18,38,0.94);border:1.5px solid rgba(0,229,255,0.38);border-radius:14px;padding:6px 10px 8px;flex-shrink:0;margin-top:auto}}
.bot-bull-meta{{display:flex;align-items:center;justify-content:space-between;width:100%;padding:0 10px;margin-top:-2px}}
.wave-row{{display:flex;align-items:center;gap:4px;height:20px}}
.wbar{{width:4px;background:#00ff9d;border-radius:2px}}
#fullscreen-scene{{position:absolute;left:0;right:0;top:{V2_SUB_DOCK_H}px;bottom:{V2_FOOT_H}px;z-index:55;background:radial-gradient(circle at 14% 20%, rgba(0,230,118,0.16), transparent 44%),radial-gradient(circle at 86% 24%, rgba(56,189,248,0.16), transparent 46%),#050814;display:none;flex-direction:column;padding:18px 48px 20px;gap:18px}}
.fs-hdr{{height:60px;display:flex;align-items:center;justify-content:space-between;border-bottom:1.5px solid rgba(56,189,248,0.24);padding-bottom:10px}}
.fs-grid{{flex:1;display:grid;grid-template-columns:1.35fr 0.65fr;gap:30px;align-items:center}}
.fs-card{{background:rgba(15,23,42,0.92);border:1.8px solid #334155;border-radius:20px;padding:20px 24px}}
</style></head><body>
<div id="v2-shell">
  <div class="left-col">
    <div class="topbar">
      <div style="display:flex;align-items:center;gap:12px">
        <span class="sym-main" id="sym-main">$ALTUSDT</span>
        <span class="tf-pill" id="tf-pill">15m</span>
        <div class="tv-ohlc"><span>O <span id="oh-o">-</span></span><span>H <span id="oh-h">-</span></span><span>L <span id="oh-l">-</span></span><span>C <span id="oh-c">-</span></span></div>
      </div>
      <div style="display:flex;align-items:center;gap:14px">
        <span id="bar-time-lbl" style="font-size:15px;font-weight:800;color:#93c5fd">-</span>
        <div id="hdr-leg-txt" style="font-size:14.5px;font-weight:800;color:#67e8f9">LIVE REPLAY</div>
        <span style="font-size:14.5px;font-weight:800;color:#94a3b8" id="clock-lbl">00:00 / 04:30</span>
      </div>
    </div>
    <div class="chapbar" id="chapbar">{chap_bar_html}</div>
    <div class="sub-dock"><div class="cinema-sub-wrap" id="cinema-sub-wrap"><div class="cinema-sub-box" id="sub-box">{html.escape(BRAND_NAME)}</div></div></div>
    <div class="chart-stage">
      <div id="chart-el"></div>
      <div class="ma-legend"><span style="color:#00e5ff">● MA(5) <span id="lg-m5">-</span></span><span style="color:#ffd166">● MA(9) <span id="lg-m9">-</span></span><span style="color:#2962ff">● MA(20) <span id="lg-m20">-</span></span></div>
      <div id="zone-overlay"></div>
      {build_vertical_rocket_arrow_svg_html(V2_LEFT_W - 8, CINEMA_STAGE_H - 8)}
      <div class="tv-tag" id="tag1" style="background:#4cc9f0">R1</div>
      <div class="tv-tag" id="tag2" style="background:#38bdf8">R2</div>
      <div class="tv-tag" id="tag3" style="background:#00e5ff">R3</div>
      <div class="tv-tag" id="tag4" style="background:#00ff9d">PEAK</div>
      <div class="tv-measure-box" id="measure-box">PEAK</div>
      <div id="reveal-float-card">
        <div class="rfc-kicker" id="rfc-kicker"></div>
        <div class="rfc-title" id="rfc-title"></div>
        <ul class="rfc-bullets" id="rfc-bullets"></ul>
      </div>
    </div>
    <div class="footbar">
      <span>{html.escape(BRAND_FULL)} · {html.escape(WATERMARK_HANDLE)}</span>
      <span>{html.escape(VIDEO_FOOTER_NFA_EN)}</span>
    </div>
  </div>
  <div class="right-col">
    <div class="kpi-card" id="kpi-card">
      <div class="kpi-title" id="kpi-title">REPLAY</div>
      <div class="kpi-val" id="kpi-val">+0.0%</div>
      <div class="kpi-sub" id="kpi-sub">-</div>
    </div>
    <div class="profile-card">
      <div id="prof-icon-slot"></div>
      <div style="min-width:0;flex:1">
        <div class="prof-meta" id="prof-meta">-</div>
        <div class="prof-sum" id="prof-sum">-</div>
      </div>
    </div>
    <div class="zone-list">
      <div class="z-row" id="rrow-1"><div class="z-row-top"><span class="z-badge" id="rbg-1">-</span><span class="z-px" id="rpx-1">-</span><span class="z-pct" id="rpct-1">-</span></div><div class="z-exp" id="rexp-1">-</div></div>
      <div class="z-row" id="rrow-2"><div class="z-row-top"><span class="z-badge" id="rbg-2">-</span><span class="z-px" id="rpx-2">-</span><span class="z-pct" id="rpct-2">-</span></div><div class="z-exp" id="rexp-2">-</div></div>
      <div class="z-row" id="rrow-3"><div class="z-row-top"><span class="z-badge" id="rbg-3">-</span><span class="z-px" id="rpx-3">-</span><span class="z-pct" id="rpct-3">-</span></div><div class="z-exp" id="rexp-3">-</div></div>
      <div class="z-row" id="rrow-4"><div class="z-row-top"><span class="z-badge" id="rbg-4">-</span><span class="z-px" id="rpx-4">-</span><span class="z-pct" id="rpct-4">-</span></div><div class="z-exp" id="rexp-4">-</div></div>
      <div class="z-row" id="rrow-5"><div class="z-row-top"><span class="z-badge" id="rbg-5">-</span><span class="z-px" id="rpx-5">-</span><span class="z-pct" id="rpct-5">-</span></div><div class="z-exp" id="rexp-5">-</div></div>
    </div>
    <div class="bot-bull-panel">
      <canvas id="bot-bull-cv" width="544" height="456" style="width:272px;height:228px;display:block"></canvas>
      <div class="bot-bull-meta">
        <span id="bot-mode-tag" style="font-size:15px;font-weight:900;color:#00e5ff;border:1px solid #00e5ff;padding:4px 14px;border-radius:999px">REPLAY</span>
        <div class="wave-row">{wave_bars}</div>
      </div>
    </div>
  </div>
</div>
<div id="fullscreen-scene"></div>
<script>
{bull_js}
const CFG = {payload_json};
function esc(s){{ return String(s||'').replace(/[&<>"]/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}}[c])); }}
function fmtPx(p,dec){{ if(!isFinite(p)||p<=0) return '0.0000'; return p>=1000?p.toLocaleString('en-US',{{minimumFractionDigits:2,maximumFractionDigits:2}}):p.toFixed(dec||4); }}
function fmtClock(sec){{ const s=Math.max(0,Math.floor(sec)); return String(Math.floor(s/60)).padStart(2,'0')+':'+String(s%60).padStart(2,'0'); }}
function coinBadge(it,sz){{
  if(it && it.iconB64){{
    const src=String(it.iconB64).startsWith('data:')?it.iconB64:('data:image/png;base64,'+it.iconB64);
    return `<img src="${{src}}" style="width:${{sz}}px;height:${{sz}}px;border-radius:50%;object-fit:cover;border:2px solid #00e5ff;box-shadow:0 0 14px rgba(0,229,255,0.35);background:#0f172a;flex-shrink:0"/>`;
  }}
  return `<div style="width:${{sz}}px;height:${{sz}}px;border-radius:50%;background:linear-gradient(135deg,#00e5ff,#00ff9d);color:#04101f;font-weight:900;font-size:${{Math.round(sz*0.34)}}px;display:flex;align-items:center;justify-content:center;border:2px solid #00e5ff;flex-shrink:0">${{esc((it.baseCoin||'ALT').slice(0,4))}}</div>`;
}}

let chart=null,cSeries=null,yBoundSeries=null,ma5S=null,ma9S=null,ma20S=null,vSeries=null,curDecimals=4,activeCoin=null;
function invScale(y){{ if(!activeCoin) return y; const hi=activeCoin.highPiv||y, lo=activeCoin.lowPiv||0, uc=Math.max(activeCoin.upComp||1,1e-6), dc=Math.max(activeCoin.downComp||1,1e-6); return y>hi?(hi+(y-hi)/uc):(y<lo?(lo-(lo-y)/dc):y); }}
function fmtReal(val){{ return fmtPx(invScale(val), curDecimals); }}
if(typeof LightweightCharts!=='undefined'){{
  chart = LightweightCharts.createChart(document.getElementById('chart-el'), {{
    width:{V2_LEFT_W-8}, height:{CINEMA_STAGE_H-8},
    layout:{{ background:{{color:'#050814'}}, textColor:'#cbd5e1', fontSize:15 }},
    grid:{{ vertLines:{{color:'rgba(56,189,248,0.08)'}}, horzLines:{{color:'rgba(56,189,248,0.08)'}} }},
    watermark:{{ visible:true, fontSize:54, horzAlign:'center', vertAlign:'center', color:'rgba(148,163,184,0.10)', text:'{WATERMARK_HANDLE}', fontStyle:'bold' }},
    rightPriceScale:{{ borderColor:'rgba(148,163,184,0.28)', autoScale:true, scaleMargins:{{top:0.08,bottom:0.16}}, entireTextOnly:true, ticksVisible:true, minimumWidth:96 }},
    timeScale:{{ borderColor:'rgba(148,163,184,0.34)', timeVisible:true, secondsVisible:false, rightOffset:2, barSpacing:4, minBarSpacing:1 }},
    localization:{{ locale:'en-US', priceFormatter: p => fmtReal(p) }}
  }});
  const pf0={{type:'custom',minMove:0.0001,formatter: p => fmtReal(p)}};
  cSeries = chart.addCandlestickSeries({{ upColor:'#10b981', downColor:'#ef4444', borderUpColor:'#10b981', borderDownColor:'#ef4444', wickUpColor:'#10b981', wickDownColor:'#ef4444', priceLineVisible:false, lastValueVisible:false, priceFormat:pf0 }});
  yBoundSeries = chart.addLineSeries({{ color:'rgba(0,0,0,0)', lineWidth:1, priceLineVisible:false, lastValueVisible:false, crosshairMarkerVisible:false, priceFormat:pf0 }});
  ma5S = chart.addLineSeries({{ color:'#00e5ff', lineWidth:1.8, priceLineVisible:false, lastValueVisible:false, priceFormat:pf0 }});
  ma9S = chart.addLineSeries({{ color:'#ffd166', lineWidth:1.8, priceLineVisible:false, lastValueVisible:false, priceFormat:pf0 }});
  ma20S = chart.addLineSeries({{ color:'#2962ff', lineWidth:2.2, priceLineVisible:false, lastValueVisible:false, priceFormat:pf0 }});
  vSeries = chart.addHistogramSeries({{ priceFormat:{{type:'volume'}}, priceScaleId:'vol_s', priceLineVisible:false, lastValueVisible:false }});
  chart.priceScale('vol_s').applyOptions({{ scaleMargins:{{top:0.87,bottom:0.0}} }});
}}
const plMap={{}};
function clearLines(){{ if(!cSeries) return; Object.keys(plMap).forEach(k=>{{ try{{cSeries.removePriceLine(plMap[k]);}}catch(e){{}} delete plMap[k]; }}); }}
function syncLine(k,show,opts){{ if(!cSeries) return; const ex=plMap[k]; if(show&&!ex) plMap[k]=cSeries.createPriceLine(opts); else if(!show&&ex){{ try{{cSeries.removePriceLine(ex);}}catch(e){{}} delete plMap[k]; }} }}
let loadedKey='', lastBound='', lastFs='', lastDataKey='';
function loadCoin(it){{
  if(!it||loadedKey===it.key) return;
  loadedKey=it.key; activeCoin=it; lastBound=''; lastDataKey=''; clearLines(); curDecimals=it.decimals||4;
  if(cSeries){{
    const pf={{type:'custom',minMove:Math.pow(10,-curDecimals),formatter: p => fmtReal(p)}};
    [cSeries,yBoundSeries,ma5S,ma9S,ma20S].forEach(s=>s.applyOptions({{priceFormat:pf}}));
    if(it.candles.length>0 && it.wsTail.length>0){{
      cSeries.setData(it.candles.concat(it.wsTail));
      chart.timeScale().fitContent();
    }}
  }}
  document.getElementById('sym-main').textContent='$'+it.symbol;
  document.getElementById('tf-pill').textContent=it.tfName+' CANDLES';
  document.getElementById('prof-icon-slot').innerHTML=coinBadge(it,44);
  document.getElementById('prof-meta').textContent=it.profMeta;
  document.getElementById('prof-sum').textContent=it.isMissed ? it.autopsyLabel : (it.confTag + ' · Hold ' + it.holdTime);
}}
{build_vertical_rocket_arrow_update_js()}
function drawArrows(it,prog,show,tSec){{
  const svg=document.getElementById('arrow-svg'), mb=document.getElementById('measure-box'), flameG=document.getElementById('rocket-flame'), linksG=document.getElementById('tp-links'), msG=document.getElementById('v-milestones');
  if(!cSeries||!show||it.candles.length===0){{ svg.style.opacity='0'; flameG.setAttribute('opacity','0'); linksG.innerHTML=''; msG.innerHTML=''; mb.style.opacity='0'; for(let i=1;i<=4;i++) document.getElementById('tag'+i).style.opacity='0'; return; }}
  const plotRight={V2_LEFT_W-8}-92;
  const entBar=it.candles[Math.min(it.candles.length-1,Math.max(0,it.entryBarIdx))];
  const x0=chart.timeScale().timeToCoordinate(entBar.time)||plotRight*0.5;
  const y0Raw=cSeries.priceToCoordinate(it.price);
  const yBase=Math.max(140,Math.min({CINEMA_STAGE_H-86},isFinite(y0Raw)?y0Raw:620));
  const xAxis=Math.min(plotRight-178,Math.max(x0+60,plotRight*0.78));
  const lvls=[
    {{id:'tag1',col:'#4cc9f0',price:it.r1,th:0.22,span:0.14,reached:it.r1Reached,label:'R1 +'+it.r1Pct.toFixed(1)+'%'}},
    {{id:'tag2',col:'#38bdf8',price:it.r2,th:0.48,span:0.14,reached:it.r2Reached,label:'R2 +'+it.r2Pct.toFixed(1)+'%'}},
    {{id:'tag3',col:'#00e5ff',price:it.r3,th:0.74,span:0.14,reached:it.r3Reached,label:'R3 +'+it.r3Pct.toFixed(1)+'%'}},
    {{id:'tag4',col:'#00ff9d',price:it.peakPrice,th:0.88,span:0.11,reached:true,label:'PEAK +'+it.peakPct.toFixed(1)+'%'}}
  ];
  const stops=[];
  lvls.forEach((lv,i)=>{{
    const el=document.getElementById(lv.id);
    if(!lv.reached){{ el.style.opacity='0'; return; }}
    el.textContent=lv.label;
    const ytR=cSeries.priceToCoordinate(lv.price);
    const prevLim=stops.length===0?(yBase-14):(stops[stops.length-1].yt-14);
    const ytVal=Math.max(42,Math.min(prevLim,isFinite(ytR)?ytR:(yBase-(i+1)*88)));
    stops.push({{el:el,yt:ytVal,col:lv.col,th:lv.th,span:lv.span,drawStart:lv.th-lv.span}});
  }});
  if(stops.length===0||prog<stops[0].drawStart){{ svg.style.opacity='0'; mb.style.opacity='0'; for(let i=1;i<=4;i++) document.getElementById('tag'+i).style.opacity='0'; return; }}
  let yTip=yBase, isExt=false, segP=0;
  for(let i=0;i<stops.length;i++){{
    const st=stops[i], yS=i===0?yBase:stops[i-1].yt;
    st.arrived=(prog>=st.th);
    if(prog>=st.th) yTip=st.yt;
    else if(prog>=st.drawStart){{ const r=Math.max(0,Math.min(1,(prog-st.drawStart)/st.span)); yTip=yS+(st.yt-yS)*(r<0.5?4*r*r*r:1-Math.pow(-2*r+2,3)/2); isExt=true; segP=r; break; }}
    else break;
  }}
  renderVerticalRocketVisual({{ t:tSec||prog*30, yBase:yBase, xAxis:xAxis, plotRight:plotRight, stageH:{CINEMA_STAGE_H}, yTip:yTip, isExtending:isExt, segProg:segP, tags:stops, mbEl:mb, mbShow:(prog>=0.88), mbText:'PEAK +'+it.peakPct.toFixed(1)+'% ('+it.peakStr+')', mbTargetY:stops[stops.length-1].yt, mbMinLeft:180 }});
}}
function updateCinemaZones(it,isM,phase,prog){{
  const zEl=document.getElementById('zone-overlay');
  if(!zEl||!cSeries||!it||it.candles.length===0){{ if(zEl) zEl.innerHTML=''; return; }}
  const stageH={CINEMA_STAGE_H-8}, plotRight={V2_LEFT_W-8}-96;
  const entBar=it.candles[Math.min(it.candles.length-1,Math.max(0,it.entryBarIdx))];
  const x0=Math.max(0,Math.min(plotRight-60,chart.timeScale().timeToCoordinate(entBar.time)||0));
  const w=Math.max(40,plotRight-x0);
  const yRef=cSeries.priceToCoordinate(it.price);
  const ySl=cSeries.priceToCoordinate(it.stopPrice);
  const yTop=cSeries.priceToCoordinate(isM?it.postHighPrice:it.peakPrice);
  let htm='';
  if(isFinite(yRef)&&isFinite(ySl)){{
    const rTop=Math.max(0,Math.min(stageH,Math.min(yRef,ySl)));
    const rBot=Math.max(0,Math.min(stageH,Math.max(yRef,ySl)));
    if(rBot-rTop>2) htm+=`<div class="tv-zone-red" style="left:${{x0.toFixed(1)}}px;width:${{w.toFixed(1)}}px;top:${{rTop.toFixed(1)}}px;height:${{(rBot-rTop).toFixed(1)}}px"></div>`;
  }}
  if(!isM&&phase!=='before'&&isFinite(yRef)&&isFinite(yTop)){{
    const pFrac=Math.max(0.08,Math.min(1,prog));
    const yCur=yRef-(yRef-yTop)*pFrac;
    const gTop=Math.max(0,Math.min(stageH,Math.min(yCur,yRef)));
    const gBot=Math.max(0,Math.min(stageH,Math.max(yCur,yRef)));
    if(gBot-gTop>2) htm+=`<div class="tv-zone-green" style="left:${{x0.toFixed(1)}}px;width:${{w.toFixed(1)}}px;top:${{gTop.toFixed(1)}}px;height:${{(gBot-gTop).toFixed(1)}}px"></div>`;
  }} else if(isM&&phase==='lesson'&&it.postHighPct>0&&isFinite(yRef)&&isFinite(yTop)){{
    const aTop=Math.max(0,Math.min(stageH,Math.min(yTop,yRef)));
    const aBot=Math.max(0,Math.min(stageH,Math.max(yTop,yRef)));
    if(aBot-aTop>2) htm+=`<div class="tv-zone-amber" style="left:${{x0.toFixed(1)}}px;width:${{w.toFixed(1)}}px;top:${{aTop.toFixed(1)}}px;height:${{(aBot-aTop).toFixed(1)}}px"></div>`;
  }}
  zEl.innerHTML=htm;
}}
function syncChapBar(activeId){{
  const pills=document.querySelectorAll('#chapbar .chap-pill');
  let reached=false;
  pills.forEach(el=>{{
    const id=el.getAttribute('data-chap');
    el.classList.remove('active','done');
    if(id===activeId){{ el.classList.add('active'); reached=true; }}
    else if(!reached){{ el.classList.add('done'); }}
  }});
}}
function setRow(idx,bg,bgCol,px,pct,pctCol,exp,cls){{
  const row=document.getElementById('rrow-'+idx); row.className='z-row '+(cls||'');
  const b=document.getElementById('rbg-'+idx); b.textContent=bg; b.style.background=bgCol;
  document.getElementById('rpx-'+idx).textContent=px;
  const p=document.getElementById('rpct-'+idx); p.textContent=pct; p.style.color=pctCol;
  document.getElementById('rexp-'+idx).textContent=exp;
}}
function showFullscreen(kind,t){{
  const fs=document.getElementById('fullscreen-scene'); fs.style.display='flex';
  document.getElementById('cinema-sub-wrap').classList.add('fs-center');
  syncChapBar(kind==='intro'?'intro':'outro');
  if(lastFs!==kind){{
    lastFs=kind;
    const cards=CFG.items.map(it=>`<div class="fs-card" style="display:flex;align-items:center;justify-content:space-between;border-color:${{it.isMissed?'#ff4d6d':'#00e676'}}"><div style="display:flex;align-items:center;gap:14px">${{coinBadge(it,58)}}<div><div style="font-size:28px;font-weight:950">$${{esc(it.baseCoin)}}</div><div style="font-size:17px;color:#94a3b8;font-weight:800">${{esc(it.isMissed?it.autopsyLabel:(it.confTag+' · '+it.holdTime))}}</div></div></div><div style="font-size:34px;font-weight:950;color:${{it.isMissed?'#ff4d6d':'#00ff9d'}}">${{it.isMissed?(it.slPct.toFixed(1)+'%'):('+'+it.peakPct.toFixed(1)+'%')}}</div></div>`).join('');
    fs.innerHTML=`<div class="fs-hdr"><div style="display:flex;align-items:center;gap:14px;font-size:26px;font-weight:950;color:#e0f2fe"><span>${{esc(CFG.brandFull)}}</span><span class="tf-pill">${{CFG.mode==='top3'?'TOP 4 PEAK':'MONDAY REVIEW'}}</span></div><div style="font-size:20px;font-weight:800;color:#94a3b8">${{esc(CFG.dateStr)}} · ${{esc(CFG.handle)}}</div></div><div class="fs-grid"><div style="display:flex;flex-direction:column;gap:22px"><div style="font-size:44px;font-weight:950;line-height:1.14;color:#fff">${{esc(kind==='intro'?CFG.introTitle:'FOLLOW '+CFG.handle+' FOR NEXT BREAKOUT')}}</div><div style="display:grid;grid-template-columns:repeat(2,1fr);gap:18px">${{cards}}</div></div><div class="fs-card" style="height:600px;display:flex;align-items:center;justify-content:center;border-color:#ffd166"><canvas id="fs-bull-cv" width="520" height="520" style="width:100%;height:100%"></canvas></div></div>`;
  }}
  if(typeof window.renderCyberBull3D==='function'){{ try{{ window.renderCyberBull3D('fs-bull-cv',t,t<4?'bullish':'star',{{phase:0,showRing:true,steamBoost:t<4}}); }}catch(e){{}} }}
}}
window.__renderFrame = function(frameIdx){{
  const tAbs=frameIdx/CFG.fps, t=Math.max(0,tAbs-(CFG.introSec||0));
  let sub=CFG.defaultSub; for(const sg of CFG.segments){{ if(tAbs>=sg.t0 && tAbs<=sg.t1){{ sub=sg.sub; break; }} }}
  document.getElementById('sub-box').textContent=sub;
  document.getElementById('clock-lbl').textContent=fmtClock(tAbs)+' / '+fmtClock(CFG.totalSec);
  const introEnd=Number(CFG.introEnd||15), outroStart=Number(CFG.outroStart||210);
  if(t<introEnd) return showFullscreen('intro',t);
  if(t>=outroStart || !CFG.slots || CFG.slots.length===0) return showFullscreen('outro',t);
  document.getElementById('fullscreen-scene').style.display='none';
  document.getElementById('cinema-sub-wrap').classList.remove('fs-center');

  let slot=CFG.slots[CFG.slots.length-1];
  for(const s of CFG.slots){{ if(t>=s.tStart && t<s.tEnd){{ slot=s; break; }} }}
  const it=CFG.items[Math.min(CFG.items.length-1, Math.max(0, slot.itemIdx||0))];
  const isM=(slot.kind==='sl');
  const chapId=slot.chapId||'intro';
  const localT=Math.max(0, t-slot.tStart);
  const bDur=Number(slot.beforeDur||0), rDur=Math.max(1, Number(slot.replayDur||22));
  let phase='replay', prog=1;
  if(isM){{ phase=localT<rDur?'replay':'lesson'; prog=phase==='replay'?Math.min(1,localT/rDur):1; }}
  else {{ phase=localT<bDur?'before':(localT<(bDur+rDur)?'replay':'reveal'); prog=phase==='before'?0:(phase==='replay'?Math.min(1,(localT-bDur)/rDur):1); }}
  syncChapBar(chapId);

  loadCoin(it);
  const nC=it.candles.length, ent=Math.max(6,Math.min(nC-1,it.entryBarIdx+1));
  const showCnt=phase==='before'?ent:(phase==='replay'?Math.min(nC,Math.floor(ent+(nC-ent)*prog)):nC);
  if(cSeries&&nC>0){{
    const dk=it.key+'|'+showCnt;
    if(dk!==lastDataKey){{
      lastDataKey=dk;
      const d=[]; for(let i=0;i<showCnt;i++) d.push(it.candles[i]); for(let i=showCnt;i<nC;i++) d.push({{time:it.candles[i].time}}); for(const w of it.wsTail) d.push(w);
      cSeries.setData(d); vSeries.setData(it.vol.slice(0,showCnt)); ma5S.setData(it.ma5.slice(0,showCnt)); ma9S.setData(it.ma9.slice(0,showCnt)); ma20S.setData(it.ma20.slice(0,showCnt));
      const li=Math.max(0,showCnt-1), rb=it.cRaw[li];
      if(rb){{ document.getElementById('oh-o').textContent=fmtPx(rb.o,it.decimals); document.getElementById('oh-h').textContent=fmtPx(rb.h,it.decimals); document.getElementById('oh-l').textContent=fmtPx(rb.l,it.decimals); document.getElementById('oh-c').textContent=fmtPx(rb.c,it.decimals); document.getElementById('lg-m5').textContent=fmtPx(rb.m5,it.decimals); document.getElementById('lg-m9').textContent=fmtPx(rb.m9,it.decimals); document.getElementById('lg-m20').textContent=fmtPx(rb.m20,it.decimals); }}
      document.getElementById('bar-time-lbl').textContent=it.tAll[li]||'UTC';
      const mk=[{{time:it.candles[it.entryBarIdx].time,position:'belowBar',color:'#38bdf8',shape:'arrowUp',text:'DETECT',size:2}}];
      if(isM&&showCnt>it.slBarIdx) mk.push({{time:it.candles[it.slBarIdx].time,position:'aboveBar',color:'#ff4d6d',shape:'arrowDown',text:'SL '+it.slPct.toFixed(1)+'%',size:2}});
      if(!isM&&showCnt>=nC-2) mk.push({{time:it.candles[it.peakBarIdx].time,position:'aboveBar',color:'#00ff9d',shape:'circle',text:'PEAK +'+it.peakPct.toFixed(1)+'%',size:2}});
      mk.sort((a,b)=>a.time-b.time); cSeries.setMarkers(mk);
    }}
    let lo=Math.min(it.stopPrice,it.price), hi=Math.max(it.price, isM?it.postHighPrice:it.peakPrice);
    for(let i=0;i<showCnt;i++){{ lo=Math.min(lo,it.candles[i].low); hi=Math.max(hi,it.candles[i].high); }}
    const sp=Math.max(hi-lo,it.price*0.04,1e-9), bk=(lo-sp*0.14).toPrecision(7)+'|'+(hi+sp*0.14).toPrecision(7);
    if(bk!==lastBound){{ lastBound=bk; yBoundSeries.setData([{{time:it.candles[0].time,value:lo-sp*0.14}},{{time:it.wsTail[it.wsTail.length-1].time,value:hi+sp*0.14}}]); }}
    syncLine('detect',true,{{price:it.price,color:'#38bdf8',lineWidth:2,lineStyle:0,axisLabelVisible:true,title:'REF'}});
    syncLine('sl',true,{{price:it.stopPrice,color:'#ef4444',lineWidth:2,lineStyle:2,axisLabelVisible:true,title:'SL'}});
    syncLine('r1',!isM&&phase!=='before'&&prog>=0.22&&it.r1Reached,{{price:it.r1,color:'#4cc9f0',lineWidth:1.6,lineStyle:2,axisLabelVisible:true,title:''}});
    syncLine('r2',!isM&&phase!=='before'&&prog>=0.48&&it.r2Reached,{{price:it.r2,color:'#38bdf8',lineWidth:1.6,lineStyle:2,axisLabelVisible:true,title:''}});
    syncLine('r3',!isM&&phase!=='before'&&prog>=0.74&&it.r3Reached,{{price:it.r3,color:'#00e5ff',lineWidth:2.0,lineStyle:2,axisLabelVisible:true,title:''}});
    syncLine('pk',!isM&&phase!=='before'&&prog>=0.88,{{price:it.peakPrice,color:'#00ff9d',lineWidth:2.2,lineStyle:0,axisLabelVisible:true,title:''}});
    drawArrows(it,prog,!isM&&phase!=='before',t);
    updateCinemaZones(it,isM,phase,prog);
  }}
  const kCard=document.getElementById('kpi-card'), kT=document.getElementById('kpi-title'), kV=document.getElementById('kpi-val'), kS=document.getElementById('kpi-sub'), rfc=document.getElementById('reveal-float-card'), bTag=document.getElementById('bot-mode-tag');
  if(isM){{
    kCard.className='kpi-card missed'; kT.textContent='REGRET INVALIDATION · SL'; kV.textContent=phase==='lesson'&&it.postHighPct>0?('+'+it.postHighPct.toFixed(1)+'% POST'):(it.slPct.toFixed(1)+'%'); kV.style.color=phase==='lesson'?'#ffd166':'#ff4d6d'; kS.textContent='Ref '+it.priceStr+' · SL '+it.slStr;
    setRow(1,'REF','#38bdf8',it.priceStr,'0.0%','#38bdf8','Detection Reference','arrived');
    setRow(2,'SL HIT','#ff4d6d',it.slStr,it.slPct.toFixed(1)+'%','#ff4d6d',it.autopsyLabel,'missed-active');
    setRow(3,'24H POST','#00ff9d',it.postHighStr,'+'+it.postHighPct.toFixed(1)+'%','#00ff9d','24h Post-SL High',phase==='lesson'?'active':'waiting');
    setRow(4,'REGIME','#38bdf8',it.regime,'','#93c5fd','BTC Macro Context','arrived');
    setRow(5,'LESSON','#ffd166','','★','#ffd166',it.lesson,phase==='lesson'?'active':'waiting');
    rfc.style.display=phase==='lesson'?'block':'none'; rfc.className='missed';
    document.getElementById('rfc-kicker').textContent='24H POST-SL RISK REVIEW'; document.getElementById('rfc-kicker').style.color='#ff8fa3';
    document.getElementById('rfc-title').textContent='$'+it.baseCoin+' · '+it.autopsyLabel;
    document.getElementById('rfc-bullets').innerHTML=['SL '+it.slPct.toFixed(1)+'% → 24H Post +'+it.postHighPct.toFixed(1)+'%', it.lesson].map(x=>'<li>'+esc(x)+'</li>').join('');
    bTag.textContent=phase==='lesson'?'REVIEW':'SL HIT';
    try{{ window.renderCyberBull3D('bot-bull-cv',t,phase==='lesson'?'spotted':'shock',{{phase:0,showRing:true}}); }}catch(e){{}}
  }} else {{
    kCard.className='kpi-card'; const curP=phase==='before'?0:Math.min(it.peakPct,it.peakPct*prog);
    kT.textContent=phase==='before'?'DETECTION REF LOCKED':(phase==='reveal'?'STRATEGY CLOSED · PEAK':'LIVE EXPANSION FROM REF');
    kV.textContent=phase==='before'?it.priceStr:('+'+curP.toFixed(1)+'%'); kV.style.color=phase==='before'?'#38bdf8':'#00ff9d';
    kS.textContent='Ref '+it.priceStr+' · Peak '+it.peakStr+' · Hold '+it.holdTime;
    setRow(1,'REF','#38bdf8',it.priceStr,'Hold '+it.holdTime,'#67e8f9','Detection Reference','arrived');
    setRow(2,'R1','#4cc9f0',it.r1Str,'+'+it.r1Pct.toFixed(1)+'%','#4cc9f0','1st Resistance Zone',(phase!=='before'&&prog>=0.22&&it.r1Reached)?'active':'waiting');
    setRow(3,'R2','#38bdf8',it.r2Str,'+'+it.r2Pct.toFixed(1)+'%','#38bdf8','2nd Resistance Zone',(phase!=='before'&&prog>=0.48&&it.r2Reached)?'active':'waiting');
    setRow(4,'R3','#00e5ff',it.r3Str,'+'+it.r3Pct.toFixed(1)+'%','#00e5ff','3rd Resistance Zone',(phase!=='before'&&prog>=0.74&&it.r3Reached)?'active':'waiting');
    setRow(5,'PEAK','#00ff9d',phase==='before'?'🔒 ••••':it.peakStr,phase==='before'?'🔒':('+'+it.peakPct.toFixed(1)+'%'),'#00ff9d','Peak Expansion',phase!=='before'&&prog>=0.88?'active':'waiting');
    rfc.style.display=phase==='reveal'?'block':'none'; rfc.className='';
    document.getElementById('rfc-kicker').textContent='BULL ENGINE CONFLUENCE · '+CFG.handle; document.getElementById('rfc-kicker').style.color='#00ff9d';
    document.getElementById('rfc-title').textContent='$'+it.baseCoin+' · +'+it.peakPct.toFixed(1)+'% Peak (Hold '+it.holdTime+')';
    document.getElementById('rfc-bullets').innerHTML=[it.stars+' '+it.confTag].concat(it.reasons).slice(0,4).map(r=>'<li>✓ '+esc(r)+'</li>').join('');
    bTag.textContent=phase==='reveal'?'CLOSED ✓':(phase==='before'?'BEFORE':'R1–R3 🚀');
    try{{ window.renderCyberBull3D('bot-bull-cv',t,phase==='reveal'?'star':(phase==='before'?'spotted':'bullish'),{{phase:0,showRing:true,steamBoost:phase==='reveal'}}); }}catch(e){{}}
  }}
}};
requestAnimationFrame(()=>requestAnimationFrame(()=>{{ if(typeof LightweightCharts!=='undefined'&&CFG.items.length>0){{ window.__renderFrame(0); window.__V2_READY=true; window.__REPORT_READY=true; }} }}));
</script></body></html>"""
    visible = re.sub(r"<(script|style)\b[^>]*>.*?</\1>", " ", html_doc, flags=re.IGNORECASE | re.DOTALL)
    visible = re.sub(r"<[^>]+>", " ", visible)
    assert_cinema_compliant(visible)
    return html_doc


def build_cinema_x_post(mode: str, bundle: Dict[str, Any], items: List[Dict[str, Any]]) -> str:
    """Strictly Non-Advisory, 0-link English X post (`@bcs_scn`, Ref + Peak + Hold Time, ZERO TP/Trailing/Rumble)."""
    date_str = str(bundle.get("date_str") or "")
    if mode == "top4":
        lines = []
        for idx, it in enumerate(items[:4], start=1):
            r_txt = f" · R{it['r_stage']} cleared" if it["r_stage"] > 0 else ""
            lines.append(
                f"{idx}) ${it['symbol']} ({it['exchange']}) — Ref {fmt_price(it['ref_price'])} → Peak {fmt_price(it['peak_price'])} (+{it['peak_pct']:.1f}% · Hold {it['hold_time']}){r_txt}"
            )
        tag1 = f"#{items[0]['base_coin']}" if items else "#Altcoins"
        post = (
            f"🏁 TOP 4 Strategy Closed Peak Replay ({date_str})\n\n"
            + "\n".join(lines)
            + f"\n\nReal candle replay from detection Ref to Peak via {WATERMARK_HANDLE}.\n"
            "Free trial event is now live.\n"
            f"{tag1} #Crypto\n\n"
            "Automated technical scan archive only. Not financial advice (NFA)."
        )
    else:
        t2 = [it for it in items if not it["is_missed"]][:2]
        s2 = [it for it in items if it["is_missed"]][:2]
        t_str = ", ".join(f"${it['base_coin']} (+{it['peak_pct']:.1f}%)" for it in t2) or "None logged"
        s_str = ", ".join(f"${it['base_coin']} ({it['sl_pct']:.1f}%)" for it in s2) or "0 Invalidations"
        post = (
            f"📊 Monday Weekly Review ({date_str}) — Top 2 & 2 Invalidation Reviews\n\n"
            f"• Top 2 Peak Moves: {t_str}\n"
            f"• 2 Invalidation Reviews: {s_str}\n\n"
            f"Full candle replay & 24H post-invalidation path via {WATERMARK_HANDLE}.\n"
            "Free trial event is now live.\n"
            "#Crypto #Altcoins\n\n"
            "Automated 7-day technical scanner archive only. Not financial advice (NFA)."
        )
    return assert_cinema_compliant(post)


def render_cinema_mp4_and_thumb(bundle: Dict[str, Any], items: List[Dict[str, Any]], out_dir: str, prefix: str) -> Tuple[str, str, str]:
    """Render full 1920x1080 cinema MP4 (Heart-Bull 2s intro + LightweightCharts + 3D Bull + SFX/BGM + Edge-TTS) + Thumbnail."""
    os.makedirs(out_dir, exist_ok=True)
    thumb_path = os.path.join(out_dir, f"{prefix}_thumb.png")
    intro_jpg = os.path.join(out_dir, f"{prefix}_intro.jpg")
    bed_wav = os.path.join(out_dir, f"{prefix}_bed.wav")
    out_mp4 = os.path.join(out_dir, f"{prefix}_cinema.mp4")

    thumb_html = relabel_non_advisory_copy(render_report_thumbnail_html(bundle, mode=bundle["mode"], lang="en"))
    render_thumbnail_png_from_html(thumb_html, thumb_path, also_jpg_path=intro_jpg)

    total_sec = float(bundle["total_sec"])
    if not shutil.which("ffmpeg") or not _ensure_playwright():
        raise RuntimeError("ffmpeg or playwright missing for cinema report render")

    with tempfile.TemporaryDirectory() as tmpdir:
        sfx_pack = generate_sfx_pack_v2(tmpdir, total_sec=total_sec)
        sfx_tracks = [
            (sfx_pack[s["key"]], to_float(s["at"], 0.0), to_float(s.get("vol"), 0.5))
            for s in bundle["sfx_schedule"]
            if s.get("key") in sfx_pack
        ]
        ok_bed, err_bed = render_bgm_sfx_bed(bed_wav, total_sec, sfx_tracks, bgm_wav=sfx_pack.get("bgm"), bgm_vol=0.14)
        if not ok_bed:
            raise RuntimeError(f"Cinema audio bed failed: {err_bed}")

        def _synth(idx_sg):
            idx_i, sg_i = idx_sg
            slot_s = max(1.0, float(sg_i["t1"]) - float(sg_i["t0"]))
            mp3_p = os.path.join(tmpdir, f"en_{idx_i:02d}.mp3")
            ok_v, _, _ = synth_bull_voice_v2(
                sg_i["tts_en"], mp3_p, lang="en", max_slot_sec=slot_s, fixed_atempo=V2_VOICE_TEMPO
            )
            return ok_v, mp3_p, float(sg_i["t0"])

        tts_tracks = []
        with ThreadPoolExecutor(max_workers=4) as ex:
            for ok_v, mp3_p, t0_v in ex.map(_synth, enumerate(bundle["segments"])):
                if ok_v:
                    tts_tracks.append((mp3_p, t0_v, 1.0))

        master_mp3 = os.path.join(tmpdir, "master_en.mp3")
        ok_mix, err_mix = mix_bed_with_tts_track(bed_wav, tts_tracks, total_sec, master_mp3, codec="mp3", bitrate="128k")
        if not ok_mix:
            raise RuntimeError(f"Cinema audio mix failed: {err_mix}")

        html_doc = render_cinema_report_html(bundle, items)
        html_path = os.path.join(tmpdir, f"{prefix}.html")
        Path(html_path).write_text(html_doc, encoding="utf-8")

        frame_dir = os.path.join(tmpdir, "frames")
        os.makedirs(frame_dir, exist_ok=True)
        total_frames = int(round(total_sec * REPORT_IN_FPS))
        intro_frames = max(0, min(total_frames - 1, int(round(float(bundle["intro_sec"]) * REPORT_IN_FPS))))
        if intro_frames > 0 and os.path.exists(intro_jpg) and os.path.getsize(intro_jpg) > 1024:
            for fi in range(intro_frames):
                shutil.copyfile(intro_jpg, os.path.join(frame_dir, f"rf_{fi:04d}.jpg"))
        else:
            intro_frames = 0

        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-setuid-sandbox", "--disable-dev-shm-usage"])
            try:
                page = browser.new_page(viewport={"width": VIDEO_W_16X9, "height": VIDEO_H_16X9}, device_scale_factor=1.0)
                page.goto(Path(html_path).resolve().as_uri(), wait_until="load", timeout=30000)
                page.wait_for_function("window.__REPORT_READY === true", timeout=15000)
                for fi in range(intro_frames, total_frames):
                    page.evaluate(f"window.__renderFrame({fi})")
                    page.screenshot(path=os.path.join(frame_dir, f"rf_{fi:04d}.jpg"), type="jpeg", quality=88)
            finally:
                browser.close()

        ok_enc, err_enc = encode_16x9_mp4_with_audio(
            os.path.join(frame_dir, "rf_%04d.jpg"),
            out_mp4,
            total_sec=total_sec,
            audio_path=master_mp3,
            in_fps=REPORT_IN_FPS,
            out_fps=REPORT_OUT_FPS,
            width=VIDEO_W_16X9,
            height=VIDEO_H_16X9,
            crf=22,
            maxrate="1150k",
            bufsize="2300k",
            audio_bitrate="128k",
            max_bytes=46 * 1024 * 1024,
        )
        if not ok_enc:
            raise RuntimeError(f"Cinema report encode failed: {err_enc}")

    return out_mp4, thumb_path, bed_wav


def _upload_cinema_report_to_youtube(
    mode: str,
    bundle: Dict[str, Any],
    upload_key: str,
    out_mp4: str,
    thumb_path: str,
    bed_wav: str,
    out_dir: str,
) -> str:
    if str(os.getenv("YT_AUTO_UPLOAD_ENABLED", "false") or "false").strip().lower() not in ("1", "true", "yes", "on"):
        return ""
    yt_mode = youtube_uploader.get_yt_locale_mode()
    active_locs = get_active_yt_localization_locales(yt_mode)
    raw_meta = build_report_youtube_meta_dict(bundle, mode=bundle["mode"], langs=["en"] + list(active_locs))
    clean_meta = {}
    for lc, blk in raw_meta.items():
        clean_desc = (
            relabel_non_advisory_copy(blk.get("description", ""))
            .replace("x.com/BCS_scanner", "t.me/bcs_scn_247")
            .replace("#Bybit", "#Crypto")
            .replace("Bybit", "Crypto")
        )
        clean_tags = [
            relabel_non_advisory_copy(str(t)).replace("Bybit", "Crypto")
            for t in (blk.get("tags") or [])
            if str(t).strip()
        ]
        clean_meta[lc] = {
            **blk,
            "title": relabel_non_advisory_copy(blk.get("title", "")).replace("Bybit", "Crypto"),
            "description": clean_desc,
            "tags": clean_tags,
        }
    mla_res = build_report_mla_pack(
        bundle,
        bed_wav_path=bed_wav,
        total_sec=probe_audio_duration_sec(out_mp4, default_sec=float(bundle["total_sec"])),
        out_dir=out_dir,
        mode=bundle["mode"],
        langs=tuple(yt_bcp47_to_internal_key(c) for c in YT_SUBTITLE_LOCALES),
        synth_audio=False,
        render_thumbs=False,
    )
    srt_in = (mla_res or {}).get("srt_files") or {}
    yt_srts = {}
    for bcp in YT_SUBTITLE_LOCALES:
        ik = yt_bcp47_to_internal_key(bcp)
        p_s = srt_in.get(ik)
        if p_s and os.path.exists(p_s):
            txt = relabel_non_advisory_copy(Path(p_s).read_text(encoding="utf-8"))
            Path(p_s).write_text(txt, encoding="utf-8")
            yt_srts[bcp] = p_s

    meta_payload = build_youtube_meta_i18n_json_payload(
        upload_key=upload_key,
        symbol="BCS_TOP4" if mode == "top4" else "BCS_MONDAY",
        video_path=out_mp4,
        thumbnail_path=thumb_path,
        meta_by_lang=clean_meta,
        subtitle_paths_by_lang=yt_srts,
        locale_mode=yt_mode,
        category_id="27",
        upload_category="report",
    )
    meta_json_p = write_youtube_meta_i18n_json(meta_payload, os.path.join(out_dir, f"{mode}_yt_meta.json"))
    yt_res = youtube_uploader.upload_from_meta_json(meta_json_p, cleanup_temp_files=False)
    return f"https://youtu.be/{yt_res['video_id']}" if yt_res.get("ok") and yt_res.get("video_id") else ""


def run_cinema_report(payload_path: str, mode: str) -> Dict[str, Any]:
    """Execute full cinema report render (`top4` or `monday`), YouTube upload, Operator DM, and (for monday) Free Channel protected text."""
    with open(payload_path, "r", encoding="utf-8") as f:
        payload = json.load(f)
    m = "top4" if str(mode or "top4").lower().strip() in ("top3", "top4") else "monday"
    bundle, items = build_cinema_script_bundle(m, payload)
    if not items:
        raise ValueError(f"Cinema report ({m}) payload has no items")

    uid = str(payload.get("pack_id") or payload.get("review_id") or f"{m.upper()}_{bundle['date_str']}")
    out_dir = os.path.join("tmp_videos", uid.lower())
    out_mp4, thumb_path, bed_wav = render_cinema_mp4_and_thumb(bundle, items, out_dir, prefix=m)

    token = str(os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    admin_id = str(os.getenv("ADMIN_TELEGRAM_ID") or "").strip()
    op_token, op_chat_id = resolve_operator_target(token, admin_id)
    op_dm_enabled = str(os.getenv("OPERATOR_DM_ENABLED", "true") or "true").strip().lower() not in ("0", "false", "no", "off")

    x_post = build_cinema_x_post(m, bundle, items)
    btn_lbl = (
        "🚀 X(트위터)에 TOP 4 전략종료 피크 리플레이 입력하기"
        if m == "top4"
        else "🚀 X(트위터)에 월요 주간 리뷰(TOP 2+SL 2) 입력하기"
    )
    x_markup = build_x_intent_reply_markup(x_post, button_label=btn_lbl)
    tickers_lbl = " · ".join(f"${it['base_coin']}" for it in items[:4])

    op_sent = False
    if op_dm_enabled and op_token and op_chat_id:
        if os.path.exists(thumb_path):
            _tg_send_photo(
                op_token,
                op_chat_id,
                thumb_path,
                caption=f"🖼️ [{'TOP 4 전략종료 피크' if m == 'top4' else '월요 주간 Top 2+SL 2'} 썸네일] {tickers_lbl} ({WATERMARK_HANDLE})",
            )
        op_sent = _tg_send_video(
            op_token,
            op_chat_id,
            out_mp4,
            caption=f"🎬 [{'TOP 4 전략종료 리플레이 · X/YT 공용' if m == 'top4' else '월요 주간 리뷰 Top 2+SL 2'}] {tickers_lbl} ({bundle['date_str']})",
            reply_markup=x_markup,
        )

    yt_url = _upload_cinema_report_to_youtube(m, bundle, uid, out_mp4, thumb_path, bed_wav, out_dir)

    free_text_sent = False
    weekly_channels_sent: Dict[str, bool] = {}
    if m == "monday":
        import requests as _req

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
                        date_label=str(payload.get("date_str") or ""),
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
                    print(f"[cinema_report_engine] Monday {ch_key} channel non-fatal error: {ch_exc}")
        elif not yt_verified and op_dm_enabled and op_token and op_chat_id:
            try:
                _req.post(
                    f"https://api.telegram.org/bot{op_token}/sendMessage",
                    json={
                        "chat_id": str(op_chat_id),
                        "text": (
                            f"⚠️ <b>[월요 주간 리뷰 YouTube 미확인]</b> ({bundle['date_str']})\n"
                            "YouTube 자동 업로드가 완료되지 않아 상업·유료(단기/스윙)·무료 4채널 요약 발송을 보류했습니다."
                        ),
                        "parse_mode": "HTML",
                        "disable_web_page_preview": True,
                    },
                    timeout=15,
                )
            except Exception as op_warn_exc:
                print(f"[cinema_report_engine] Monday YT warning DM error: {op_warn_exc}")

    return {
        "ok": True,
        "mode": m,
        "id": uid,
        "operator_video_sent": op_sent,
        "youtube_url": yt_url,
        "free_text_sent": free_text_sent,
        "weekly_channels_sent": weekly_channels_sent,
    }
