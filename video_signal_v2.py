import os
import re
import sys
import html
import time
import json
import shutil
import argparse
import tempfile
import subprocess
from pathlib import Path
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor
import numpy as np
import pandas as pd

import config as cfg
from config import FIXED_SL_PCT, LONGTERM_SL_PCT, KST, to_float, round_price_sig
from video_assets_3d import (
    BRAND_NAME,
    BRAND_FULL,
    WATERMARK_HANDLE,
    AI_INTRO_CSS,
    build_coin_real_agent_nodes,
    build_ai_intro_html,
    get_ai_intro_js,
    get_bull_3d_js,
    probe_audio_duration_sec,
)
from video_signal import (
    _get_lw_charts_script_tags,
    _ensure_playwright,
    _load_signal_chart_df,
    fetch_exact_bybit_klines,
)
from post_templates import fmt_price, _safe_tp_triplet, VIDEO_FOOTER_NFA_KR, VIDEO_FOOTER_NFA_EN, build_x_intent_reply_markup
from copy_master import (
    ALL_KNOWN_LOCALE_KEYS,
    SIGNAL_MLA_DUB_LANGS,
    SIGNAL_YOUTUBE_ACTIVE_LANGS,
    build_signal_v2_segment_items,
    build_signal_v2_tp_copy_bundle,
    build_v2_telegram_signal_bundle,
    build_v2_x_post_message,
)
from coin_meta_fetcher import fetch_coin_meta, download_coin_icon_b64
from voice_bull_v2 import (
    VIDEO_W_16X9,
    VIDEO_H_16X9,
    canonical_lang,
    synth_bull_voice_v2,
    generate_sfx_pack_v2,
    render_bgm_sfx_bed,
    mix_bed_with_tts_track,
    encode_16x9_mp4_with_audio,
)

V2_IN_FPS = 8
V2_OUT_FPS = 30
V2_THUMB_INTRO_SEC = 2.0  # X 자동재생 대응: 맨 앞 0.0~2.0초 하트황소 썸네일 고정 인트로
V2_TOTAL_SEC = 102.0  # 차트 본편 최소 100.0s+ 보장 (썸네일 2.0초 인트로 포함 최종 >= 104.0s)
V2_BULL_SNORT_AT_SEC = 1.05
V2_VOICE_TEMPO = 1.10  # 요청사항 #4: 생동감 있는 균일 1.1배속
V2_AI_PRE_DETECT_SEC = 3.00  # 요청사항 #6: AI 블러 퇴장 완료 = 감지 3초 전
V2_AI_WINDOW_SEC = 2.60  # 2.0s 풀표시 + 0.6s 블러 페이드아웃
V2_ARROW_DRAW_SEC = 1.25
V2_SNAPSHOT_AT_SEC = 84.0
V2_CHART_CANDLE_LIMIT = 260  # 15분봉 약 2.7일(65시간) 매크로 큰 프레임 표기
SNAPSHOTS_DIR = "snapshots"
RECIPES_DIR = "audio_recipes"

# 16:9 1920x1080 분할 규격 (우측 480px, 좌측 1440px: 상단 64 / 상단 자막바 76 / 차트 898 / 하단 면책 42)
V2_LEFT_W = 1440
V2_RIGHT_W = 480
V2_TOP_H = 64
V2_CHAP_H = 0
V2_STAGE_H = 898
V2_SUB_DOCK_H = 76
V2_FOOT_H = 42


def _fmt_usd_compact(v):
    val = to_float(v, 0.0)
    if val >= 1e9:
        return f"${val / 1e9:.2f}B"
    if val >= 1e6:
        return f"${val / 1e6:.1f}M"
    if val >= 1e3:
        return f"${val / 1e3:.0f}K"
    return "N/A"


def build_display_tp5_levels(res, df_1h=None, df_1d=None):
    """
    내부 실전 TP1~TP3은 그대로 유지하고, 영상 표시 전용 TP4(종목별 1D 스윙 매물대·볼륨 쉘프/변동성 Fib)·
    TP5(종목별 매크로 전고점·상단 매물대/확장 Fib)를 각 종목 실제 차트 구조 분석으로 개별 산출.
    """
    price = max(to_float(res.get("price"), 1.0), 1e-8)
    is_long = bool(res.get("is_long_term") or str(res.get("track_type", "")).upper() == "TRACK_D")
    sl_pct = max(2.0, to_float(res.get("sl_pct"), LONGTERM_SL_PCT if is_long else FIXED_SL_PCT))
    tps3, pcts3, _ = _safe_tp_triplet(res.get("tps"), res.get("tp_pcts"), price)
    tp1_p, tp2_p, tp3_p = float(tps3[0]), float(tps3[1]), float(tps3[2])
    p1, p2, p3 = round(float(pcts3[0]), 1), round(float(pcts3[1]), 1), round(float(pcts3[2]), 1)

    struct_pcts = []
    atr_1d_pct = 0.0

    # 1) 종목별 실제 일봉(1D) 스윙 전고점 + 상단 거래량 매물대(Volume Shelf) + ATR 변동성 추출
    if df_1d is not None and not getattr(df_1d, "empty", True) and "high" in df_1d.columns and len(df_1d) >= 5:
        h1d = df_1d["high"].astype(float).values
        l1d = df_1d["low"].astype(float).values if "low" in df_1d.columns else h1d
        c1d = df_1d["close"].astype(float).values if "close" in df_1d.columns else h1d
        v1d = df_1d["volume"].astype(float).fillna(0.0).values if "volume" in df_1d.columns else np.ones_like(h1d)

        tail_n = min(len(h1d), 20)
        c_tail = np.where(c1d[-tail_n:] > 0, c1d[-tail_n:], price)
        atr_1d_pct = float(np.mean((h1d[-tail_n:] - l1d[-tail_n:]) / c_tail) * 100.0)

        # 일봉 로컬 스윙 피크(5봉 기준 전고점 저항)
        for i in range(2, len(h1d) - 2):
            hv = float(h1d[i])
            if hv > tp3_p * 1.04 and hv >= float(np.max(h1d[i - 2 : i + 3])):
                struct_pcts.append(((hv - price) / price) * 100.0)
        # 최근 30일·60일·90일 구간 고점 저항 후보
        for w_days in (30, 60, 90):
            if len(h1d) >= max(7, w_days // 3):
                wh = float(np.max(h1d[-min(len(h1d), w_days):]))
                if wh > tp3_p * 1.04:
                    struct_pcts.append(((wh - price) / price) * 100.0)
        # 상단 거래량 집중 매물대(Volume Profile 상위 3개 빈)
        tp_1d = (h1d + l1d + c1d) / 3.0
        above_mask = (tp_1d > tp3_p * 1.05) & (v1d > 0)
        if int(np.sum(above_mask)) >= 4:
            ab_p = tp_1d[above_mask]
            ab_v = v1d[above_mask]
            lo_a, hi_a = float(np.min(ab_p)), float(np.max(ab_p))
            if hi_a > lo_a * 1.03:
                hist_v, edges = np.histogram(ab_p, bins=min(18, max(6, len(ab_p) // 2)), range=(lo_a, hi_a), weights=ab_v)
                top_bins = np.argsort(hist_v)[::-1][:3]
                for bi in top_bins:
                    if hist_v[bi] > 0:
                        mid_p = 0.5 * (float(edges[bi]) + float(edges[bi + 1]))
                        struct_pcts.append(((mid_p - price) / price) * 100.0)

    # 2) 종목별 1H 스윙 저항선 + 1H ATR 보조 (신규상장·일봉 부족 종목 보완)
    if df_1h is not None and not getattr(df_1h, "empty", True) and "high" in df_1h.columns and len(df_1h) >= 8:
        h1h = df_1h["high"].astype(float).values
        l1h = df_1h["low"].astype(float).values if "low" in df_1h.columns else h1h
        c1h = df_1h["close"].astype(float).values if "close" in df_1h.columns else h1h
        if atr_1d_pct <= 0.5:
            tn = min(len(h1h), 24)
            ch_t = np.where(c1h[-tn:] > 0, c1h[-tn:], price)
            atr_1d_pct = float(np.mean((h1h[-tn:] - l1h[-tn:]) / ch_t) * 100.0) * 3.4
        for i in range(3, len(h1h) - 2):
            hv = float(h1h[i])
            if hv > tp3_p * 1.04 and hv >= float(np.max(h1h[i - 3 : i + 3])):
                struct_pcts.append(((hv - price) / price) * 100.0)

    if atr_1d_pct <= 0.5:
        atr_1d_pct = max(3.5, min(14.0, (p3 - p1) * 0.42))
    vol_scale = float(np.clip(atr_1d_pct / 5.8, 0.72, 1.42))

    # 3) TP4: 종목별 실제 일봉 매물대·전고점 우선 매칭, 부재 시 종목 변동성·파동폭 기반 Fib 확장
    tp4_lo = max(p3 + (25.0 if is_long else 10.0), 105.0 if is_long else 32.0)
    tp4_hi = max(tp4_lo + (45.0 if is_long else 18.0), 195.0 if is_long else 72.0)
    tp4_pool = sorted(x for x in struct_pcts if tp4_lo <= x <= tp4_hi)
    if tp4_pool:
        p4_raw = tp4_pool[int(len(tp4_pool) * 0.40)]
    else:
        wave_step = max(p3 - p1, p3 * 0.45)
        fib4_mult = (1.42 if is_long else 1.48) + 0.24 * vol_scale
        p4_raw = float(np.clip(p3 * fib4_mult + wave_step * 0.35, tp4_lo, tp4_hi))
    p4 = round(float(p4_raw), 1)
    tp4_p = round_price_sig(price * (1.0 + p4 / 100.0))

    # 4) TP5: 종목별 매크로 저항대 우선 매칭, 부재 시 종목별 변동성·확장폭 기반 Fib 3.618 산출
    tp5_lo = max(p4 + (45.0 if is_long else 18.0), 195.0 if is_long else 62.0)
    tp5_hi = max(tp5_lo + (80.0 if is_long else 35.0), 380.0 if is_long else 145.0)
    tp5_pool = sorted(x for x in struct_pcts if tp5_lo <= x <= tp5_hi)
    if tp5_pool:
        p5_raw = tp5_pool[len(tp5_pool) // 2]
    else:
        fib5_mult = (1.52 if is_long else 1.56) + 0.28 * vol_scale
        p5_raw = float(np.clip(p4 * fib5_mult + max(p4 - p2, 8.0) * 0.25, tp5_lo, tp5_hi))
    p5 = round(float(p5_raw), 1)
    tp5_p = round_price_sig(price * (1.0 + p5 / 100.0))

    rr1 = max(0.5, round(p1 / sl_pct, 1))
    rr2 = max(1.0, round(p2 / sl_pct, 1))
    rr3 = max(1.5, round(p3 / sl_pct, 1))
    rr4 = max(2.5, round(p4 / sl_pct, 1))
    rr5 = max(4.0, round(p5 / sl_pct, 1))

    def _px(v):
        return fmt_price(v)

    levels = []
    for idx, px, pct, rr in (
        (1, tp1_p, p1, rr1),
        (2, tp2_p, p2, rr2),
        (3, tp3_p, p3, rr3),
        (4, tp4_p, p4, rr4),
        (5, tp5_p, p5, rr5),
    ):
        copy_blk = build_signal_v2_tp_copy_bundle(idx, _px(px), pct, rr, is_long=is_long)
        lv_dict = {
            "tier": idx,
            "code": f"R{idx}",
            "price": round_price_sig(px),
            "price_str": _px(px),
            "pct": pct,
        }
        lv_dict.update(copy_blk)
        levels.append(lv_dict)
    return levels


def _default_duration_estimate(text, lang="en"):
    s = str(text or "").strip()
    if lang == "en":
        words = max(4, len(s.split()))
        return round(max(4.2, (words / 2.45 + 0.7) / V2_VOICE_TEMPO), 2)
    return round(max(4.2, (len(s) / 5.2 + 0.8) / V2_VOICE_TEMPO), 2)


def _build_v2_signal_narration_spec(res, coin_meta, display_tps, total_sec=V2_TOTAL_SEC, measured_durs=None, intro_sec=V2_THUMB_INTRO_SEC):
    """
    스포일러 제로 + 무중첩 + 1.1배속 + 2초 하트황소 썸네일 인트로 타임라인 플래너:
    0) 0.0 ~ intro_sec (2.0s): 하트황소 썸네일 고정 커버 (X 자동재생 대응)
    1) hook / profile: 15분봉 실시간 캔들 전개 (감지선·SL·TP 가로선·우측 TP 수치 모두 미표기!)
    2) aiStart ~ aiEnd: v1 동일 10종 수치 AI 화면 + 황소 콧김 + 마지막 블러 페이드아웃 (감지 정확히 3초 전 종료!)
    3) aiEnd ~ detectAt (3.0s): 나머지 캔들 전개 후 detectAt 시점에 감지구간·SL 라인 점등 + zone 음성
    4) tp1 ~ tp5: 화살표가 목표선 도달(arrivedAt)한 즉시 해당 가로선 + 우측 TP 가격/%/이유 해금 + 1.1배속 음성
    """
    base = str(res.get("base_coin") or res.get("base") or str(res.get("symbol", "")).replace("USDT", "")).upper()
    is_long = bool(res.get("is_long_term") or str(res.get("track_type", "")).upper() == "TRACK_D")
    sector = str(coin_meta.get("sector") or "Perpetual Altcoin")
    mc_str = _fmt_usd_compact(coin_meta.get("market_cap"))
    vol_str = _fmt_usd_compact(coin_meta.get("volume_24h"))
    entry_p = to_float(res.get("price"))
    sl_p = to_float(res.get("stop_price"))
    tp1, tp2, tp3, tp4, tp5 = display_tps[0], display_tps[1], display_tps[2], display_tps[3], display_tps[4]
    hz_en = "Macro Horizon" if is_long else "Swing Horizon"
    hz_ko = "장기 추적" if is_long else "단기 스윙"

    # 참고: 초기 hook/profile 음성에서도 TP5 수치나 감지가격 스포일러 없이 실시간 스캔을 도입!
    raw_items = build_signal_v2_segment_items(
        base=base,
        hz_en=hz_en,
        hz_ko=hz_ko,
        sector=sector,
        mc_str=mc_str,
        vol_str=vol_str,
        entry_str=fmt_price(entry_p),
        sl_str=fmt_price(sl_p),
        display_tps=display_tps,
    )

    durs = measured_durs if isinstance(measured_durs, dict) else {}
    segments = []
    tp_timings = {}
    sfx_schedule = []

    intro_s = max(0.0, float(intro_sec or 0.0))
    cursor = round(intro_s + 0.65, 2)  # 썸네일 인트로 직후 15m 캔들 스캔 시작
    phase_bounds = {"introEnd": intro_s, "candleStart": intro_s}

    for item in raw_items:
        key = item["key"]
        est_dur = to_float(durs.get(key), _default_duration_estimate(item["tts_en"], "en"))

        if key == "hook":
            t0 = round(cursor, 2)
            t1 = round(t0 + max(est_dur, 5.5), 2)
            cursor = t1
        elif key == "profile":
            t0 = round(cursor + 0.45, 2)
            t1 = round(t0 + max(est_dur, 7.5), 2)
            # 요청사항 #6: 프로필 종료 직후 AI 화면 등장 -> 2.6s(마지막 0.6s 블러) -> 정확히 3.0초 후 감지(detectAt)!
            ai_start = round(t1 + 0.35, 2)
            ai_end = round(ai_start + V2_AI_WINDOW_SEC, 2)
            detect_at = round(ai_end + V2_AI_PRE_DETECT_SEC, 2)
            phase_bounds["aiStart"] = ai_start
            phase_bounds["aiEnd"] = ai_end
            phase_bounds["detectAt"] = detect_at
            sfx_schedule.append({"key": "bull_snort", "at": round(ai_start + 0.08, 2), "vol": 0.72})
            sfx_schedule.append({"key": "whoosh", "at": round(ai_end - 0.35, 2), "vol": 0.38})
            cursor = detect_at
        elif key == "zone":
            # 감지구간 · SL은 detectAt 시점 이후에만 표기 & 음성 시작!
            t0 = round(phase_bounds["detectAt"] + 0.12, 2)
            t1 = round(t0 + max(est_dur, 7.8), 2)
            sfx_schedule.append({"key": "lock", "at": round(phase_bounds["detectAt"], 2), "vol": 0.48})
            cursor = t1
        elif key.startswith("tp"):
            tier = int(item["tier"])
            draw_start = round(cursor + 0.40, 2)
            arrived_at = round(draw_start + V2_ARROW_DRAW_SEC, 2)
            # 화살표가 TPk에 도달한(arrived_at) 직후 가로선 + 우측 금액/%/이유 표출 + 음성 시작!
            t0 = round(arrived_at + 0.12, 2)
            t1 = round(t0 + max(est_dur, 7.0), 2)
            tp_timings[tier] = {
                "drawStart": draw_start,
                "arrivedAt": arrived_at,
                "voiceEnd": t1,
            }
            sfx_key = "tp1" if tier == 1 else ("tp2" if tier in (2, 4) else "tp3")
            sfx_schedule.append({"key": sfx_key, "at": round(arrived_at - 0.05, 2), "vol": 0.52})
            cursor = t1
        elif key == "summary":
            t0 = round(cursor + 0.50, 2)
            t1 = round(t0 + max(est_dur, 5.2), 2)
            phase_bounds["summaryStart"] = t0
            phase_bounds["snapshotAt"] = round(t0 + 0.35, 2)
            cursor = t1
        elif key == "teaser":
            t0 = round(cursor + 0.50, 2)
            t1 = round(t0 + max(est_dur, 5.6), 2)
            phase_bounds["teaserStart"] = t0
            sfx_schedule.append({"key": "tick", "at": round(t0, 2), "vol": 0.36})
            cursor = t1
        else:  # exit
            t0 = round(cursor + 0.45, 2)
            t1 = round(t0 + max(est_dur, 4.4), 2)
            phase_bounds["exitStart"] = t0
            cursor = t1

        seg_out = dict(item)
        seg_out["t0"] = t0
        seg_out["t1"] = t1
        segments.append(seg_out)

    final_total = max(float(total_sec or V2_TOTAL_SEC) + intro_s, round(cursor + 1.3, 1), 102.0 + intro_s)

    chapters = []
    if intro_s > 0:
        chapters.append({"t": 0.0, "label_en": f"Cover · ${base}"})
    chapters.extend([
        {"t": round(intro_s, 1), "label_en": f"15m Live Candle Scan · ${base}"},
        {"t": round(phase_bounds["aiStart"], 1), "label_en": "AI Neural Engine & 10-Node Telemetry"},
        {"t": round(phase_bounds["detectAt"], 1), "label_en": "Detection Zone & Strategy Invalidation"},
        {"t": round(tp_timings[1]["drawStart"], 1), "label_en": "R1–R5 Resistance Map & Breakdown"},
        {"t": round(phase_bounds["summaryStart"], 1), "label_en": "Full Map & Secret Reveal Teaser"},
    ])

    return {
        "total_sec": float(final_total),
        "intro_sec": float(intro_s),
        "bull_snort_at": float(round(phase_bounds["aiStart"] + 0.08, 2)),
        "snapshot_at": float(phase_bounds.get("snapshotAt", V2_SNAPSHOT_AT_SEC + intro_s)),
        "phase_bounds": phase_bounds,
        "tp_timings": tp_timings,
        "chapters": chapters,
        "sfx_schedule": sfx_schedule,
        "segments": segments,
    }


def _contains_non_english_cjk(text):
    return bool(re.search(r"[\u3040-\u30ff\u3130-\u318f\u4e00-\u9fff\uac00-\ud7af]", str(text or "")))


def build_vertical_rocket_arrow_svg_html(view_w, view_h):
    """포착 · TOP3 · Monday 3종 공용 차트 우측 세로형 고품질 녹색 로켓-불꽃 SVG 어셈블리."""
    return (
        f'<svg id="arrow-svg" viewBox="0 0 {int(view_w)} {int(view_h)}">'
        '<defs>'
        '<linearGradient id="v-shaft-grad" x1="0" y1="1" x2="0" y2="0">'
        '<stop offset="0%" stop-color="#047857" stop-opacity="0.94"/>'
        '<stop offset="32%" stop-color="#10b981" stop-opacity="0.98"/>'
        '<stop offset="72%" stop-color="#34d399" stop-opacity="1"/>'
        '<stop offset="100%" stop-color="#a7f3d0" stop-opacity="1"/>'
        '</linearGradient>'
        '<linearGradient id="v-head-l" x1="0" y1="0" x2="1" y2="1">'
        '<stop offset="0%" stop-color="#ecfdf5"/>'
        '<stop offset="55%" stop-color="#34d399"/>'
        '<stop offset="100%" stop-color="#059669"/>'
        '</linearGradient>'
        '<linearGradient id="v-head-r" x1="1" y1="0" x2="0" y2="1">'
        '<stop offset="0%" stop-color="#6ee7b7"/>'
        '<stop offset="55%" stop-color="#059669"/>'
        '<stop offset="100%" stop-color="#064e3b"/>'
        '</linearGradient>'
        '<linearGradient id="flame-outer-g" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0%" stop-color="#ff6b00" stop-opacity="0.96"/>'
        '<stop offset="48%" stop-color="#ff3d00" stop-opacity="0.78"/>'
        '<stop offset="100%" stop-color="#dc2626" stop-opacity="0"/>'
        '</linearGradient>'
        '<linearGradient id="flame-mid-g" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0%" stop-color="#fde047" stop-opacity="1"/>'
        '<stop offset="52%" stop-color="#fb923c" stop-opacity="0.92"/>'
        '<stop offset="100%" stop-color="#ea580c" stop-opacity="0"/>'
        '</linearGradient>'
        '<linearGradient id="flame-core-g" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0%" stop-color="#ffffff" stop-opacity="1"/>'
        '<stop offset="65%" stop-color="#fef08a" stop-opacity="0.92"/>'
        '<stop offset="100%" stop-color="#facc15" stop-opacity="0"/>'
        '</linearGradient>'
        '<filter id="emerald-bloom" x="-80%" y="-20%" width="260%" height="140%">'
        '<feGaussianBlur stdDeviation="4.5" result="blur"/>'
        '<feMerge><feMergeNode in="blur"/><feMergeNode in="SourceGraphic"/></feMerge>'
        '</filter>'
        '<filter id="flame-bloom" x="-120%" y="-30%" width="340%" height="220%">'
        '<feGaussianBlur stdDeviation="4.2" result="fblur"/>'
        '<feMerge><feMergeNode in="fblur"/><feMergeNode in="SourceGraphic"/></feMerge>'
        '</filter>'
        '</defs>'
        '<g id="tp-links"></g>'
        '<g id="rocket-arrow-grp">'
        '<g id="rocket-flame" opacity="0" filter="url(#flame-bloom)">'
        '<path id="flame-outer" fill="url(#flame-outer-g)"/>'
        '<path id="flame-mid" fill="url(#flame-mid-g)"/>'
        '<path id="flame-core" fill="url(#flame-core-g)"/>'
        '<g id="flame-sparks"></g>'
        '</g>'
        '<line id="v-shaft-aura" stroke="rgba(16,185,129,0.22)" stroke-width="26" stroke-linecap="round"/>'
        '<rect id="v-shaft-body" rx="4" fill="url(#v-shaft-grad)" stroke="#6ee7b7" stroke-width="1.2" filter="url(#emerald-bloom)"/>'
        '<rect id="v-shaft-core" rx="1.6" fill="rgba(236,253,245,0.82)"/>'
        '<path id="v-nozzle-wings" fill="#064e3b" stroke="#34d399" stroke-width="1.5" stroke-linejoin="round"/>'
        '<path id="v-nozzle" fill="#065f46" stroke="#6ee7b7" stroke-width="1.6" stroke-linejoin="round"/>'
        '<rect id="v-nozzle-glow" rx="1.5" fill="#10b981"/>'
        '<g id="v-milestones"></g>'
        '<ellipse id="v-tip-halo" fill="none" stroke="#a7f3d0" stroke-width="2.2" opacity="0"/>'
        '<polygon id="v-head-left" fill="url(#v-head-l)"/>'
        '<polygon id="v-head-right" fill="url(#v-head-r)"/>'
        '<polyline id="v-head-rim" fill="none" stroke="#d1fae5" stroke-width="1.8" stroke-linejoin="round"/>'
        '</g>'
        '</svg>'
    )


def build_vertical_rocket_arrow_update_js():
    """포착 · TOP3 · Monday 3종 공용 우측 세로형 녹색 로켓 화살표 + 로켓 불꽃 모션 + 비겹침 태그 JS."""
    return r"""
function renderVerticalRocketVisual(opts){
  const t = opts.t || 0;
  const svg = document.getElementById('arrow-svg');
  const grp = document.getElementById('rocket-arrow-grp');
  const linksG = document.getElementById('tp-links');
  const msG = document.getElementById('v-milestones');
  const flameG = document.getElementById('rocket-flame');
  const sparksG = document.getElementById('flame-sparks');
  const stageH = opts.stageH || 898;
  const plotRight = opts.plotRight || 1320;
  const yBase = opts.yBase || 640;
  const xAxis = opts.xAxis || (plotRight - 300);
  const yTip = opts.yTip || yBase;
  const isExtending = !!opts.isExtending;
  const segProg = opts.segProg || 0;

  svg.style.opacity = '1';
  grp.setAttribute('opacity', '1');
  const totalLen = Math.max(12, yBase - yTip);
  const headH = Math.min(36, Math.max(18, totalLen * 0.70));
  const headW = Math.min(22, Math.max(12, totalLen * 0.44));
  const notchY = yTip + headH * 0.72;
  const shaftTop = Math.min(yBase - 2, notchY + 2);
  const shaftBot = Math.max(shaftTop, yBase - 5);
  const shaftW = 14;

  const auraEl = document.getElementById('v-shaft-aura');
  auraEl.setAttribute('x1', xAxis.toFixed(1)); auraEl.setAttribute('x2', xAxis.toFixed(1));
  auraEl.setAttribute('y1', shaftBot.toFixed(1)); auraEl.setAttribute('y2', (yTip + 6).toFixed(1));

  const bodyEl = document.getElementById('v-shaft-body');
  bodyEl.setAttribute('x', (xAxis - shaftW * 0.5).toFixed(1));
  bodyEl.setAttribute('y', shaftTop.toFixed(1));
  bodyEl.setAttribute('width', shaftW.toFixed(1));
  bodyEl.setAttribute('height', Math.max(2, shaftBot - shaftTop).toFixed(1));

  const coreEl = document.getElementById('v-shaft-core');
  coreEl.setAttribute('x', (xAxis - 1.8).toFixed(1));
  coreEl.setAttribute('y', (shaftTop + 2).toFixed(1));
  coreEl.setAttribute('width', '3.6');
  coreEl.setAttribute('height', Math.max(1, shaftBot - shaftTop - 2).toFixed(1));

  const wingsD = 'M '+(xAxis-9)+' '+(yBase-12)+' L '+(xAxis-19)+' '+(yBase+2)+' L '+(xAxis-9)+' '+(yBase+2)+' Z '
               + 'M '+(xAxis+9)+' '+(yBase-12)+' L '+(xAxis+19)+' '+(yBase+2)+' L '+(xAxis+9)+' '+(yBase+2)+' Z';
  document.getElementById('v-nozzle-wings').setAttribute('d', wingsD);
  const nozD = 'M '+(xAxis-9)+' '+(yBase-9)+' L '+(xAxis+9)+' '+(yBase-9)+' L '+(xAxis+13)+' '+(yBase+3)+' L '+(xAxis-13)+' '+(yBase+3)+' Z';
  document.getElementById('v-nozzle').setAttribute('d', nozD);
  const nozGlow = document.getElementById('v-nozzle-glow');
  nozGlow.setAttribute('x', (xAxis - 10).toFixed(1));
  nozGlow.setAttribute('y', (yBase + 1).toFixed(1));
  nozGlow.setAttribute('width', '20');
  nozGlow.setAttribute('height', '3');
  nozGlow.setAttribute('fill', isExtending ? '#fde047' : '#34d399');

  const hLeft = xAxis.toFixed(1)+','+yTip.toFixed(1)+' '+(xAxis-headW).toFixed(1)+','+(yTip+headH).toFixed(1)+' '+xAxis.toFixed(1)+','+notchY.toFixed(1);
  const hRight = xAxis.toFixed(1)+','+yTip.toFixed(1)+' '+xAxis.toFixed(1)+','+notchY.toFixed(1)+' '+(xAxis+headW).toFixed(1)+','+(yTip+headH).toFixed(1);
  const hRim = (xAxis-headW).toFixed(1)+','+(yTip+headH).toFixed(1)+' '+xAxis.toFixed(1)+','+yTip.toFixed(1)+' '+(xAxis+headW).toFixed(1)+','+(yTip+headH).toFixed(1);
  document.getElementById('v-head-left').setAttribute('points', hLeft);
  document.getElementById('v-head-right').setAttribute('points', hRight);
  document.getElementById('v-head-rim').setAttribute('points', hRim);

  const haloEl = document.getElementById('v-tip-halo');
  if(isExtending){
    const pulse = 0.5 + 0.5 * Math.sin(t * 22.0);
    haloEl.setAttribute('cx', xAxis.toFixed(1));
    haloEl.setAttribute('cy', (yTip + 6).toFixed(1));
    haloEl.setAttribute('rx', (headW * (0.75 + 0.25 * pulse)).toFixed(1));
    haloEl.setAttribute('ry', (5 + 3 * pulse).toFixed(1));
    haloEl.setAttribute('opacity', (0.35 + 0.45 * pulse).toFixed(2));
  } else {
    haloEl.setAttribute('opacity', '0');
  }

  if(isExtending){
    const throttle = (segProg < 0.12) ? (segProg / 0.12) : ((segProg > 0.88) ? Math.max(0.0, (1.0 - segProg) / 0.12) : 1.0);
    const ny = yBase + 3.5;
    const maxRoom = Math.max(24, (stageH - 12) - ny);
    const fLen = Math.min(maxRoom, (46 + 17 * Math.sin(t * 29.0) + 9 * Math.cos(t * 47.0)) * (0.45 + 0.55 * throttle));
    const fW = (13.5 + 3.2 * Math.sin(t * 37.0)) * (0.65 + 0.35 * throttle);
    const sw = 4.2 * Math.sin(t * 23.0);

    const fOutD = 'M '+(xAxis-fW).toFixed(1)+' '+ny.toFixed(1)
      +' C '+(xAxis-fW*1.12).toFixed(1)+' '+(ny+fLen*0.34).toFixed(1)+', '+(xAxis-fW*0.38+sw).toFixed(1)+' '+(ny+fLen*0.76).toFixed(1)+', '+(xAxis+sw).toFixed(1)+' '+(ny+fLen).toFixed(1)
      +' C '+(xAxis+fW*0.38+sw).toFixed(1)+' '+(ny+fLen*0.76).toFixed(1)+', '+(xAxis+fW*1.12).toFixed(1)+' '+(ny+fLen*0.34).toFixed(1)+', '+(xAxis+fW).toFixed(1)+' '+ny.toFixed(1)+' Z';
    document.getElementById('flame-outer').setAttribute('d', fOutD);

    const mLen = fLen * 0.72, mW = fW * 0.66, swM = 2.8 * Math.cos(t * 34.0);
    const fMidD = 'M '+(xAxis-mW).toFixed(1)+' '+ny.toFixed(1)
      +' C '+(xAxis-mW*1.05).toFixed(1)+' '+(ny+mLen*0.35).toFixed(1)+', '+(xAxis-mW*0.34+swM).toFixed(1)+' '+(ny+mLen*0.78).toFixed(1)+', '+(xAxis+swM).toFixed(1)+' '+(ny+mLen).toFixed(1)
      +' C '+(xAxis+mW*0.34+swM).toFixed(1)+' '+(ny+mLen*0.78).toFixed(1)+', '+(xAxis+mW*1.05).toFixed(1)+' '+(ny+mLen*0.35).toFixed(1)+', '+(xAxis+mW).toFixed(1)+' '+ny.toFixed(1)+' Z';
    document.getElementById('flame-mid').setAttribute('d', fMidD);

    const cLen = fLen * 0.42, cW = fW * 0.36;
    const fCoreD = 'M '+(xAxis-cW).toFixed(1)+' '+ny.toFixed(1)
      +' Q '+(xAxis-cW*0.5).toFixed(1)+' '+(ny+cLen*0.65).toFixed(1)+' '+xAxis.toFixed(1)+' '+(ny+cLen).toFixed(1)
      +' Q '+(xAxis+cW*0.5).toFixed(1)+' '+(ny+cLen*0.65).toFixed(1)+' '+(xAxis+cW).toFixed(1)+' '+ny.toFixed(1)+' Z';
    document.getElementById('flame-core').setAttribute('d', fCoreD);

    let spHtml = '';
    for(let s=0; s<6; s++){
      const ph = ((t * 2.5 + s * 0.17) % 1.0);
      const sy = ny + 12 + ph * Math.min(maxRoom - 8, fLen + 22);
      const sx = xAxis + Math.sin(t * 17.0 + s * 2.1) * (5 + ph * 11);
      const sr = Math.max(0.8, 2.7 * (1.0 - ph * 0.65));
      const sop = Math.max(0.0, (1.0 - ph) * 0.92 * throttle);
      spHtml += '<circle cx="'+sx.toFixed(1)+'" cy="'+sy.toFixed(1)+'" r="'+sr.toFixed(1)+'" fill="#fef08a" opacity="'+sop.toFixed(2)+'"/>';
    }
    sparksG.innerHTML = spHtml;
    flameG.setAttribute('opacity', Math.min(1.0, 0.30 + 0.70 * throttle).toFixed(2));
  } else {
    flameG.setAttribute('opacity', '0');
    sparksG.innerHTML = '';
  }

  const boxRightEdge = plotRight - 2;
  const placedBoxes = [];
  let linksHtml = '';
  let msHtml = '';
  const tags = opts.tags || [];
  for(let i=0; i<tags.length; i++){
    const item = tags[i];
    const tEl = item.el;
    if(!item.arrived || !tEl){
      if(tEl) tEl.style.opacity = '0';
      continue;
    }
    const tagW = Math.max(110, tEl.offsetWidth || 122);
    const tagH = Math.max(28, tEl.offsetHeight || 30);
    const boxLeft = Math.max(xAxis + 28, boxRightEdge - tagW);
    let boxTop = Math.max(46, Math.min(stageH - 54, item.yt - tagH * 0.5));

    for(let pass=0; pass<45; pass++){
      const hit = placedBoxes.find(b =>
        boxTop < (b.bottom + 4) && (boxTop + tagH + 4) > b.top
      );
      if(!hit) break;
      const nextTop = hit.top - tagH - 5;
      if(nextTop >= 46){
        boxTop = nextTop;
      } else {
        const downTop = hit.bottom + 5;
        if(downTop + tagH <= stageH - 54){
          boxTop = downTop;
        } else {
          break;
        }
      }
    }

    tEl.style.left = boxLeft.toFixed(1) + 'px';
    tEl.style.top = boxTop.toFixed(1) + 'px';
    tEl.style.opacity = '1';
    placedBoxes.push({ left: boxLeft, right: boxLeft + tagW, top: boxTop, bottom: boxTop + tagH });

    const yTagMid = boxTop + tagH * 0.5;
    const xStartL = xAxis + 10;
    const xEndL = Math.max(xStartL + 6, boxLeft - 4);
    const xMidL = xStartL + Math.min(18, (xEndL - xStartL) * 0.35);
    linksHtml += '<path d="M '+xStartL.toFixed(1)+' '+item.yt.toFixed(1)+' L '+xMidL.toFixed(1)+' '+yTagMid.toFixed(1)+' L '+xEndL.toFixed(1)+' '+yTagMid.toFixed(1)+'" fill="none" stroke="'+item.col+'" stroke-width="2" stroke-dasharray="4 3" opacity="0.88"/>';
    msHtml += '<polygon points="'+xAxis.toFixed(1)+','+(item.yt-6).toFixed(1)+' '+(xAxis+6).toFixed(1)+','+item.yt.toFixed(1)+' '+xAxis.toFixed(1)+','+(item.yt+6).toFixed(1)+' '+(xAxis-6).toFixed(1)+','+item.yt.toFixed(1)+'" fill="'+item.col+'" stroke="#04101f" stroke-width="1.4"/>';
  }
  linksG.innerHTML = linksHtml;
  msG.innerHTML = msHtml;

  const mb = opts.mbEl || document.getElementById('measure-box');
  if(mb){
    if(opts.mbShow){
      if(opts.mbText) mb.textContent = opts.mbText;
      const mbW = Math.max(220, mb.offsetWidth || 260);
      const mbH = Math.max(36, mb.offsetHeight || 38);
      const safeMinL = opts.mbMinLeft || 180;
      let mbLeft = Math.max(safeMinL, Math.min(plotRight - mbW - 14, xAxis - mbW - 24));
      let mbTop = Math.max(18, (opts.mbTargetY || 90) - mbH * 0.5);
      for(let pass=0; pass<30; pass++){
        const hit = placedBoxes.find(b =>
          mbLeft < (b.right + 14) && (mbLeft + mbW + 14) > b.left &&
          mbTop < (b.bottom + 10) && (mbTop + mbH + 10) > b.top
        );
        if(!hit) break;
        if(hit.left - mbW - 16 >= safeMinL){
          mbLeft = hit.left - mbW - 16;
        } else if(hit.top - mbH - 12 >= 18){
          mbTop = hit.top - mbH - 12;
        } else {
          mbLeft = Math.max(180, mbLeft - 48);
          mbTop = Math.max(18, mbTop - 12);
        }
      }
      mb.style.left = mbLeft.toFixed(1) + 'px';
      mb.style.top = mbTop.toFixed(1) + 'px';
      mb.style.opacity = '1';
    } else {
      mb.style.opacity = '0';
    }
  }
}
"""


def _render_v2_html(cfg_obj, display_tps, coin_meta, icon_b64, lang="en"):
    canon = canonical_lang(lang)
    is_en = (canon == "en")
    base = html.escape(cfg_obj["base_coin"])
    sym_lbl = html.escape(f"${cfg_obj['base_coin']}USDT.P")
    hz_lbl = ("SWING" if not cfg_obj["is_long"] else "MACRO") if is_en else ("단기" if not cfg_obj["is_long"] else "장기")
    tf_lbl = html.escape(f"{cfg_obj['tf_name']} CANDLES · {hz_lbl}" if is_en else f"{cfg_obj['tf_name']} 시간봉 · {hz_lbl}")
    sector = html.escape(str(coin_meta.get("sector") or "Perpetual Altcoin"))
    mc_str = html.escape(_fmt_usd_compact(coin_meta.get("market_cap")))
    vol_str = html.escape(_fmt_usd_compact(coin_meta.get("volume_24h")))
    summary_raw = str(coin_meta.get("summary_en") if is_en else coin_meta.get("summary_ko") or coin_meta.get("summary_en") or "")
    summary_txt = html.escape(summary_raw)
    footer_txt = html.escape(VIDEO_FOOTER_NFA_EN if is_en else VIDEO_FOOTER_NFA_KR)
    tp5 = display_tps[4]

    if icon_b64:
        src_uri = str(icon_b64) if str(icon_b64).startswith("data:") else f"data:image/png;base64,{icon_b64}"
        icon_html = f'<img src="{html.escape(src_uri)}" class="coin-icon-img" alt="{base}" />'
    else:
        icon_html = f'<div class="coin-icon-fallback">{base[:4]}</div>'

    tier_rows = []
    for lv in display_tps:
        t_idx = lv["tier"]
        col_cls = f"tp-col-{t_idx}"
        exp = lv["explanation_en"] if is_en else lv["explanation_ko"]
        wait_lbl = f"🔒 Unlocks on R{t_idx} resistance arrival" if is_en else f"🔒 R{t_idx} 저항선 도달 시 공개"
        tier_rows.append(
            f'<div class="tp-row waiting" id="tp-row-{t_idx}">'
            f'<div class="tp-row-top"><span class="tp-badge {col_cls}">R{t_idx}</span>'
            f'<span class="tp-px" id="tp-px-{t_idx}" data-px="{html.escape(lv["price_str"])}">🔒 ••••</span>'
            f'<span class="tp-pct {col_cls}" id="tp-pct-{t_idx}" data-pct="+{lv["pct"]:.1f}%">🔒 WAIT</span></div>'
            f'<div class="tp-exp" id="tp-exp-{t_idx}" data-reason="{html.escape(exp)}" data-wait="{html.escape(wait_lbl)}">{html.escape(wait_lbl)}</div></div>'
        )
    tier_html = "".join(tier_rows)
    wave_bars = "".join(f'<span class="wbar" style="height:{6 + (i % 5) * 2}px"></span>' for i in range(14))

    intro_raw = build_ai_intro_html(
        f"${cfg_obj['base_coin']}USDT.P",
        f"{cfg_obj['tf_name']} SCAN LOCK · {int(to_float(cfg_obj.get('score'), 90))} PTS",
        is_profit=False,
        footer_stat=f"⚡ NEURAL TELEMETRY · {BRAND_NAME} 10 AGENTS VERIFIED",
    )
    intro_html = intro_raw.replace(
        'id="ai-intro-cv" width="960" height="820"',
        f'id="ai-intro-cv" width="{V2_LEFT_W}" height="{V2_STAGE_H}"',
    )

    zone_leg = (
        '15M SCAN · RESISTANCE ZONES'
        if is_en
        else '15분 스캔 · 순차 저항 공개'
    )
    kpi_init_title = "15M LIVE CANDLE SCAN" if is_en else "실시간 차트 스캔 중"

    if is_en:
        probe_blob = f"{sym_lbl} {tf_lbl} {sector} {mc_str} {vol_str} {summary_txt} {footer_txt} {kpi_init_title} " + " ".join(
            lv["explanation_en"] for lv in display_tps
        )
        if _contains_non_english_cjk(probe_blob):
            raise ValueError("Non-English CJK detected in lang=en v2 template")

    html_doc = f"""<!doctype html>
<html><head><meta charset="utf-8"/>
{ _get_lw_charts_script_tags() }
<style>
*{{box-sizing:border-box;margin:0;padding:0}}
body{{width:{VIDEO_W_16X9}px;height:{VIDEO_H_16X9}px;overflow:hidden;background:#050814;color:#e2e8f0;font-family:'Inter','Noto Sans CJK KR','Noto Sans CJK JP','Noto Sans KR',sans-serif;display:flex}}
.left-col{{width:{V2_LEFT_W}px;height:{VIDEO_H_16X9}px;display:flex;flex-direction:column;border-right:1.5px solid rgba(56,189,248,0.22);position:relative}}
.right-col{{width:{V2_RIGHT_W}px;height:{VIDEO_H_16X9}px;display:flex;flex-direction:column;padding:10px 14px;gap:7px;background:linear-gradient(180deg,#081124 0%,#050915 100%);overflow:hidden}}
.topbar{{height:{V2_TOP_H}px;padding:0 18px;display:flex;align-items:center;justify-content:space-between;background:#09142b;border-bottom:1px solid rgba(56,189,248,0.22);white-space:nowrap}}
.sym-main{{font-size:28px;font-weight:900;color:#fff;letter-spacing:0.4px;white-space:nowrap}}
.tf-pill{{font-size:15px;font-weight:800;color:#38bdf8;background:rgba(56,189,248,0.12);border:1px solid rgba(56,189,248,0.38);padding:4px 13px;border-radius:999px;white-space:nowrap}}
.tv-ohlc{{display:flex;gap:10px;font-size:15.5px;font-weight:800;color:#94a3b8;white-space:nowrap}}
.tv-val-up{{color:#26a69a}}.tv-val-dn{{color:#ef5350}}
.chart-stage{{position:relative;width:{V2_LEFT_W}px;height:{V2_STAGE_H}px;background:#050814;overflow:hidden}}
#chart-el{{position:absolute;inset:4px 4px 4px 4px}}
.ma-legend{{position:absolute;top:12px;left:16px;z-index:8;display:flex;gap:16px;background:rgba(6,12,28,0.90);border:1px solid #24304a;border-radius:8px;padding:6px 15px;font-size:15.5px;font-weight:800}}
.macro-frame-pill{{position:absolute;top:12px;right:114px;z-index:13;display:none;align-items:center;gap:8px;background:rgba(12,26,56,0.92);border:1.5px solid #ffd166;color:#fde68a;border-radius:999px;padding:6px 16px;font-size:15px;font-weight:900;letter-spacing:0.4px;box-shadow:0 4px 16px rgba(0,0,0,0.45)}}
#zone-overlay{{position:absolute;inset:4px;pointer-events:none;z-index:6}}
.tv-zone-green{{position:absolute;background:rgba(16,185,129,0.10);border-top:1px dashed rgba(16,185,129,0.45)}}
.tv-zone-red{{position:absolute;background:rgba(239,68,68,0.13);border-bottom:1.5px dashed rgba(248,113,113,0.65)}}
#arrow-svg{{position:absolute;inset:4px;width:{V2_LEFT_W - 8}px;height:{V2_STAGE_H - 8}px;pointer-events:none;z-index:10;opacity:0}}
.tp-tag,.tv-tag{{position:absolute;padding:6px 12px;border-radius:8px;font-size:15.5px;font-weight:900;color:#04101f;box-shadow:0 4px 14px rgba(0,0,0,0.48);opacity:0;white-space:nowrap;z-index:11}}
.tv-measure-box{{position:absolute;background:rgba(16,185,129,0.94);color:#fff;font-size:17px;font-weight:900;padding:7px 15px;border-radius:9px;border:1.5px solid #34d399;opacity:0;z-index:12;white-space:nowrap}}

/* 상단 종목명 헤더(.topbar)와 차트(.chart-stage) 사이 전용 자막 바(.sub-dock) */
.sub-dock{{height:{V2_SUB_DOCK_H}px;padding:4px 18px;background:#050a18;border-bottom:1px solid rgba(56,189,248,0.24);display:flex;align-items:center;justify-content:center;position:relative;z-index:45;flex-shrink:0}}
.cinema-sub-wrap{{width:100%;pointer-events:none;display:flex;justify-content:center;align-items:center}}
.cinema-sub-box{{background:rgba(4,8,20,0.92);border:1.5px solid rgba(56,189,248,0.56);border-radius:13px;padding:8px 26px;font-size:28px;font-weight:900;color:#ffffff;text-align:center;line-height:1.22;letter-spacing:0.2px;text-shadow:0 2px 8px rgba(0,0,0,0.95);max-width:1380px;box-shadow:0 6px 20px rgba(0,0,0,0.62);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}}

.footbar{{height:{V2_FOOT_H}px;padding:0 18px;display:flex;align-items:center;justify-content:space-between;background:#060c1d;border-top:1px solid rgba(148,163,184,0.14);font-size:14.5px;font-weight:700;color:#94a3b8;white-space:nowrap}}

/* 우측 슬림 정보 패널 (480px) — 전체 문구 확대 + 오버플로우 방지 레이아웃 */
.kpi-card{{background:linear-gradient(135deg,#0d1b38,#091229);border:1.5px solid rgba(0,229,255,0.48);border-radius:13px;padding:9px 14px;flex-shrink:0}}
.kpi-title{{font-size:16px;font-weight:900;color:#67e8f9;letter-spacing:0.4px;line-height:1.2}}
.kpi-val{{font-size:50px;font-weight:950;color:#00ff9d;line-height:1.05;margin-top:2px}}
.kpi-sub{{font-size:16px;font-weight:800;color:#cbd5e1;margin-top:3px;line-height:1.25}}
.profile-card{{background:rgba(15,23,42,0.90);border:1px solid rgba(148,163,184,0.26);border-radius:12px;padding:8px 12px;display:flex;gap:11px;align-items:center;flex-shrink:0}}
.coin-icon-img,.coin-icon-fallback{{width:44px;height:44px;border-radius:50%;object-fit:cover;flex-shrink:0;border:2px solid #00e5ff}}
.coin-icon-fallback{{display:flex;align-items:center;justify-content:center;font-weight:900;font-size:14px;color:#04101f;background:linear-gradient(135deg,#00e5ff,#00ff9d)}}
.prof-meta{{font-size:15.5px;font-weight:900;color:#93c5fd;line-height:1.22}}
.prof-sum{{font-size:15px;color:#e2e8f0;line-height:1.28;margin-top:2px;display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden}}

.tp-list{{display:flex;flex-direction:column;gap:5px;flex:1;justify-content:center;min-height:0}}
.tp-row{{background:rgba(15,23,42,0.78);border:1.2px solid rgba(148,163,184,0.20);border-radius:10px;padding:7px 11px;transition:all 0.15s}}
.tp-row.waiting{{opacity:0.46}}
.tp-row.arrived{{opacity:1.0;border-color:rgba(56,189,248,0.52)}}
.tp-row.active{{opacity:1.0;border-color:#00ff9d;background:rgba(16,185,129,0.18);box-shadow:0 0 16px rgba(0,255,157,0.26)}}
.tp-row-top{{display:flex;justify-content:space-between;align-items:center;font-size:20px;font-weight:950}}
.tp-badge{{padding:3px 9px;border-radius:6px;font-size:15px;color:#04101f}}
.tp-col-1{{background:#4cc9f0;color:#4cc9f0}}.tp-col-2{{background:#38bdf8;color:#38bdf8}}.tp-col-3{{background:#00e5ff;color:#00e5ff}}.tp-col-4{{background:#ffd166;color:#ffd166}}.tp-col-5{{background:#00ff9d;color:#00ff9d}}
.tp-badge.tp-col-1,.tp-badge.tp-col-2,.tp-badge.tp-col-3,.tp-badge.tp-col-4,.tp-badge.tp-col-5{{color:#04101f}}
.tp-row-top .tp-pct{{background:transparent;font-size:21.5px}}
.tp-px{{color:#f8fafc;font-size:20px}}
.tp-exp{{font-size:16px;color:#cbd5e1;margin-top:3px;line-height:1.26;word-break:keep-all}}
.tp-row.active .tp-exp{{color:#ecfdf5;font-weight:800}}

.bot-bull-panel{{display:flex;flex-direction:column;align-items:center;justify-content:center;background:rgba(9,18,38,0.94);border:1.5px solid rgba(0,229,255,0.38);border-radius:14px;padding:6px 10px 8px 10px;flex-shrink:0;margin-top:auto}}
.bot-bull-meta{{display:flex;align-items:center;justify-content:space-between;width:100%;padding:0 10px;margin-top:-2px}}
.wave-row{{display:flex;align-items:center;gap:4px;height:20px}}
.wbar{{width:4px;background:#00ff9d;border-radius:2px}}

{AI_INTRO_CSS}
#ai-intro,#ai-intro-cv{{width:{V2_LEFT_W}px;height:{V2_STAGE_H}px}}
.ai-sys-kicker{{font-size:15px;letter-spacing:2.4px}}
.ai-target-sym{{font-size:38px}}
.ai-target-badge{{font-size:17px;padding:6px 16px}}
.ai-hub-pill{{font-size:16px;padding:6px 16px}}
.ai-bot-status{{font-size:16px}}
</style></head><body>
<div class="left-col">
  <div class="topbar">
    <div style="display:flex;align-items:center;gap:12px">
      <span class="sym-main">{sym_lbl}</span>
      <span class="tf-pill" id="tf-pill">{tf_lbl}</span>
      <div class="tv-ohlc"><span>O <span id="oh-o">-</span></span><span>H <span id="oh-h">-</span></span><span>L <span id="oh-l">-</span></span><span>C <span id="oh-c">-</span></span></div>
    </div>
    <div style="display:flex;align-items:center;gap:14px">
      <span id="bar-time-lbl" style="font-size:15px;font-weight:800;color:#93c5fd;white-space:nowrap">-</span>
      <div id="hdr-leg-txt" style="font-size:14.5px;font-weight:800;color:#67e8f9;white-space:nowrap">{zone_leg}</div>
      <span style="font-size:14.5px;font-weight:800;color:#94a3b8;white-space:nowrap" id="clock-lbl">00:00 / 01:42</span>
    </div>
  </div>
  <div class="sub-dock">
    <div class="cinema-sub-wrap"><div class="cinema-sub-box" id="sub-box">{html.escape(cfg_obj['defaultSub'])}</div></div>
  </div>
  <div class="chart-stage">
    <div id="chart-el"></div>
    <div class="ma-legend"><span style="color:#00e5ff">● MA(5) <span id="lg-m5">-</span></span><span style="color:#ffd166">● MA(9) <span id="lg-m9">-</span></span><span style="color:#2962ff">● MA(20) <span id="lg-m20">-</span></span></div>
    <div class="macro-frame-pill" id="macro-pill">🔭 MACRO FRAME · 4H</div>
    <div id="zone-overlay"></div>
    {build_vertical_rocket_arrow_svg_html(V2_LEFT_W - 8, V2_STAGE_H - 8)}
    <div class="tv-tag" id="tag1" style="background:#4cc9f0">R1 +{display_tps[0]['pct']:.1f}%</div>
    <div class="tv-tag" id="tag2" style="background:#38bdf8">R2 +{display_tps[1]['pct']:.1f}%</div>
    <div class="tv-tag" id="tag3" style="background:#00e5ff">R3 +{display_tps[2]['pct']:.1f}%</div>
    <div class="tv-tag" id="tag4" style="background:#ffd166">R4 +{display_tps[3]['pct']:.1f}%</div>
    <div class="tv-tag" id="tag5" style="background:#00ff9d">R5 +{display_tps[4]['pct']:.1f}%</div>
    <div class="tv-measure-box" id="measure-box">R5 RESISTANCE +{tp5['pct']:.1f}% ({html.escape(tp5['price_str'])})</div>
    {intro_html}
  </div>
  <div class="footbar">
    <span>{html.escape(BRAND_FULL)} · {html.escape(WATERMARK_HANDLE)}</span>
    <span>{footer_txt}</span>
  </div>
</div>
<div class="right-col">
  <div class="kpi-card">
    <div class="kpi-title" id="kpi-title">{html.escape(kpi_init_title)}</div>
    <div class="kpi-val" id="kpi-val">SCANNING</div>
    <div class="kpi-sub" id="kpi-sub">{html.escape('Analyzing live 15m momentum...' if is_en else '실시간 15분봉 파동 탐색 중...')}</div>
  </div>
  <div class="profile-card">
    {icon_html}
    <div>
      <div class="prof-meta">{sector} · MC {mc_str} · 24H {vol_str}</div>
      <div class="prof-sum">{summary_txt}</div>
    </div>
  </div>
  <div class="tp-list">{tier_html}</div>
  <div class="bot-bull-panel">
    <canvas id="bot-bull-cv" width="544" height="456" style="width:272px;height:228px;display:block"></canvas>
    <div class="bot-bull-meta">
      <span id="bot-mode-tag" style="font-size:15px;font-weight:900;color:#00e5ff;border:1px solid #00e5ff;padding:4px 14px;border-radius:999px">SCANNING</span>
      <div class="wave-row">{wave_bars}</div>
    </div>
  </div>
</div>
<script>
const C = {json.dumps(cfg_obj, ensure_ascii=False)};
const DEFAULT_FRAME = {{
  key: '15m',
  tfName: C.tf_name || '15m',
  highPiv: C.highPiv || 1.05,
  lowPiv: C.lowPiv || 0.9,
  upComp: C.upComp || 1.0,
  downComp: C.downComp || 1.0,
  entryY: C.entryY || C.entryPrice || 1.0,
  slY: C.slY || C.slPrice || 0.94,
  tpsY: (C.tps || []).map(x => x.yScaled),
  candLowBound: C.candLowBound || 0.88,
  candHighBound: C.candHighBound || 1.08,
  slBound: C.slBound || 0.90,
  topPad: C.topPad || 0.05,
  candles: C.candles || [],
  wsTail: C.wsTail || [],
  vol: C.vol || [],
  ma5: C.ma5 || [],
  ma9: C.ma9 || [],
  ma20: C.ma20 || [],
  tAll: C.tAll || [],
}};
let activeFrameKey = (C.frames && C.frames['15m']) ? '15m' : 'default';
let F = (C.frames && C.frames[activeFrameKey]) ? C.frames[activeFrameKey] : DEFAULT_FRAME;

function invScale(y){{return y>F.highPiv?F.highPiv+(y-F.highPiv)/Math.max(F.upComp,1e-6):(y<F.lowPiv?F.lowPiv-(F.lowPiv-y)/Math.max(F.downComp,1e-6):y);}}
function fmtReal(val){{const p=invScale(val);if(p<=0)return '0.0000';return p>=1000?p.toLocaleString('en-US',{{minimumFractionDigits:2,maximumFractionDigits:2}}):p.toFixed(C.decimals);}}
const pf={{type:'custom',minMove:Math.pow(10,-C.decimals),formatter:fmtReal}};

const chart = LightweightCharts.createChart(document.getElementById('chart-el'), {{
  width: {V2_LEFT_W - 8}, height: {V2_STAGE_H - 8},
  layout: {{ background: {{ color: '#050814' }}, textColor: '#cbd5e1', fontSize: 15 }},
  grid: {{ vertLines: {{ color: 'rgba(56,189,248,0.08)' }}, horzLines: {{ color: 'rgba(56,189,248,0.08)' }} }},
  watermark: {{ visible: true, fontSize: 54, horzAlign: 'center', vertAlign: 'center', color: 'rgba(148,163,184,0.10)', text: '{WATERMARK_HANDLE}', fontStyle: 'bold' }},
  rightPriceScale: {{ borderColor: 'rgba(148,163,184,0.28)', autoScale: true, scaleMargins: {{ top: 0.08, bottom: 0.16 }}, entireTextOnly: true, ticksVisible: true, minimumWidth: 96 }},
  timeScale: {{ borderColor: 'rgba(148,163,184,0.34)', timeVisible: true, secondsVisible: false, rightOffset: 2, barSpacing: 4, minBarSpacing: 1 }},
  localization: {{ locale: 'en-US', priceFormatter: fmtReal }}
}});
const cSeries = chart.addCandlestickSeries({{ upColor:'#10b981', downColor:'#ef5350', borderUpColor:'#10b981', borderDownColor:'#ef5350', wickUpColor:'#10b981', wickDownColor:'#ef5350', priceLineVisible:false, lastValueVisible:false, priceFormat:pf }});
const yBoundSeries = chart.addLineSeries({{ color:'rgba(0,0,0,0)', lineWidth:1, priceLineVisible:false, lastValueVisible:false, crosshairMarkerVisible:false, priceFormat:pf }});
const ma5S = chart.addLineSeries({{ color:'#00e5ff', lineWidth:1.8, priceLineVisible:false, lastValueVisible:false, priceFormat:pf }});
const ma9S = chart.addLineSeries({{ color:'#ffd166', lineWidth:1.8, priceLineVisible:false, lastValueVisible:false, priceFormat:pf }});
const ma20S = chart.addLineSeries({{ color:'#2962ff', lineWidth:2.2, priceLineVisible:false, lastValueVisible:false, priceFormat:pf }});
const vSeries = chart.addHistogramSeries({{ priceFormat:{{type:'volume'}}, priceScaleId:'vol_s', priceLineVisible:false, lastValueVisible:false }});
chart.priceScale('vol_s').applyOptions({{ scaleMargins:{{top:0.87,bottom:0.0}} }});

if(F.candles.length > 0 && F.wsTail.length > 0){{
  cSeries.setData(F.candles.concat(F.wsTail));
  yBoundSeries.setData([{{time:F.candles[0].time,value:F.candLowBound}},{{time:F.wsTail[F.wsTail.length-1].time,value:F.candHighBound}}]);
  chart.timeScale().fitContent();
}}
{get_bull_3d_js()}
{get_ai_intro_js()}

const elOhO=document.getElementById('oh-o'), elOhH=document.getElementById('oh-h'), elOhL=document.getElementById('oh-l'), elOhC=document.getElementById('oh-c');
const elBarTime=document.getElementById('bar-time-lbl'), elM5=document.getElementById('lg-m5'), elM9=document.getElementById('lg-m9'), elM20=document.getElementById('lg-m20');
const elTfPill=document.getElementById('tf-pill'), elMacroPill=document.getElementById('macro-pill');

// 동적 가로선 관리 (도달 전에는 표기 안 하다가 감지/도달 시점에 순서대로 생성, 프레임 전환 시 전부 재동기화)
const priceLineMap = {{}};
function clearAllPriceLines(){{
  Object.keys(priceLineMap).forEach(k => {{
    try {{ cSeries.removePriceLine(priceLineMap[k]); }} catch(e){{}}
    delete priceLineMap[k];
  }});
}}
function syncPriceLine(key, shouldShow, opts){{
  const ex = priceLineMap[key];
  if(shouldShow && !ex){{
    priceLineMap[key] = cSeries.createPriceLine(opts);
  }} else if(!shouldShow && ex){{
    try {{ cSeries.removePriceLine(ex); }} catch(e){{}}
    delete priceLineMap[key];
  }}
}}

let lastBoundKey = '';
let lastChartDataKey = '';
let lastMarkerKey = '';
let lastZoneKey = '';
let lastSubTxt = '';
function syncFrameIfNeeded(targetKey, highestTpIdx){{
  if(!C.frames || !C.frames[targetKey]) return false;
  if(targetKey === activeFrameKey) return false;
  activeFrameKey = targetKey;
  F = C.frames[targetKey];
  clearAllPriceLines();
  lastBoundKey = '';
  lastChartDataKey = '';
  lastMarkerKey = '';
  lastZoneKey = '';
  if(F.candles.length > 0 && F.wsTail.length > 0){{
    cSeries.setData(F.candles.concat(F.wsTail));
    vSeries.setData(F.vol);
    ma5S.setData(F.ma5.filter(Boolean));
    ma9S.setData(F.ma9.filter(Boolean));
    ma20S.setData(F.ma20.filter(Boolean));
    lastChartDataKey = activeFrameKey + '|' + F.candles.length;
    const maxY = (highestTpIdx >= 1 && F.tpsY[highestTpIdx - 1] !== undefined)
      ? Math.max(F.candHighBound, F.tpsY[highestTpIdx - 1] + F.topPad)
      : F.candHighBound;
    const minY = Math.min(F.candLowBound, F.slBound);
    yBoundSeries.setData([{{time:F.candles[0].time,value:minY}},{{time:F.wsTail[F.wsTail.length-1].time,value:maxY}}]);
    lastBoundKey = minY.toFixed(6) + '|' + maxY.toFixed(6);
    chart.timeScale().fitContent();
  }}
  const hzLbl = C.isEn ? (C.is_long ? 'MACRO' : 'SWING') : (C.is_long ? '장기' : '단기');
  if(targetKey === '4h'){{
    elTfPill.textContent = C.isEn ? ('4H MACRO · R4 ZONE') : ('4H 상위봉 · R4 확장');
    elMacroPill.textContent = C.isEn ? '🔭 4H MACRO FRAME · R4 RESISTANCE VIEW' : '🔭 4시간봉(4H) 매크로 전환 · R4';
    elMacroPill.style.display = 'inline-flex';
  }} else if(targetKey === '1d'){{
    elTfPill.textContent = C.isEn ? ('1D MACRO · R5 FULL MAP') : ('1D 일봉 · R5 전체 지도');
    elMacroPill.textContent = C.isEn ? '🔭 1D MACRO FRAME · R5 FULL STRUCTURE' : '🔭 일봉(1D) 매크로 전환 · R5';
    elMacroPill.style.display = 'inline-flex';
  }} else {{
    elTfPill.textContent = C.isEn ? ((F.tfName || '15m') + ' CANDLES · ' + hzLbl) : ((F.tfName || '15m') + ' 시간봉 · ' + hzLbl);
    elMacroPill.style.display = 'none';
  }}
  return true;
}}

function syncYBounds(showSl, highestTpIdx){{
  if(F.candles.length === 0 || F.wsTail.length === 0) return;
  let minY = F.candLowBound;
  let maxY = F.candHighBound;
  if(showSl) minY = Math.min(minY, F.slBound);
  if(highestTpIdx >= 1 && F.tpsY[highestTpIdx - 1] !== undefined){{
    maxY = Math.max(maxY, F.tpsY[highestTpIdx - 1] + F.topPad);
  }}
  const key = minY.toFixed(6) + '|' + maxY.toFixed(6);
  if(key !== lastBoundKey){{
    lastBoundKey = key;
    yBoundSeries.setData([{{time:F.candles[0].time,value:minY}},{{time:F.wsTail[F.wsTail.length-1].time,value:maxY}}]);
  }}
}}

function updateZones(showDetect, topTpIdx){{
  const zOv = document.getElementById('zone-overlay');
  if(!zOv) return;
  const zKey = activeFrameKey + '|' + (showDetect ? '1' : '0') + '|' + topTpIdx + '|' + lastBoundKey;
  if(zKey === lastZoneKey) return;
  lastZoneKey = zKey;
  zOv.innerHTML = '';
  if(!showDetect) return;
  const y0 = cSeries.priceToCoordinate(F.entryY);
  const ySl = cSeries.priceToCoordinate(F.slY);
  if(y0 !== null && ySl !== null && ySl > y0 + 4){{
    const r = document.createElement('div'); r.className = 'tv-zone-red';
    r.style.left = '16px'; r.style.right = '92px'; r.style.top = y0.toFixed(1) + 'px'; r.style.height = (ySl - y0).toFixed(1) + 'px';
    zOv.appendChild(r);
  }}
  if(topTpIdx >= 1 && F.tpsY[topTpIdx - 1] !== undefined){{
    const yTop = cSeries.priceToCoordinate(F.tpsY[topTpIdx - 1]);
    if(y0 !== null && yTop !== null && y0 > yTop + 4){{
      const d = document.createElement('div'); d.className = 'tv-zone-green';
      d.style.left = '16px'; d.style.right = '92px'; d.style.top = yTop.toFixed(1) + 'px'; d.style.height = (y0 - yTop).toFixed(1) + 'px';
      zOv.appendChild(d);
    }}
  }}
}}

{build_vertical_rocket_arrow_update_js()}
function drawArrows(t){{
  const svg = document.getElementById('arrow-svg');
  const flameG = document.getElementById('rocket-flame');
  const linksG = document.getElementById('tp-links');
  const msG = document.getElementById('v-milestones');
  const timings = C.tpTimings;
  const firstStart = timings['1'] ? timings['1'].drawStart : 36.0;
  if(t < firstStart){{
    svg.style.opacity = '0';
    flameG.setAttribute('opacity', '0');
    linksG.innerHTML = '';
    msG.innerHTML = '';
    for(let i=1; i<=5; i++) document.getElementById('tag'+i).style.opacity = '0';
    document.getElementById('measure-box').style.opacity = '0';
    return {{ drawingOrArrivedMax: 0, arrivedMax: 0 }};
  }}

  const y0Raw = cSeries.priceToCoordinate(F.entryY);
  const yBase = Math.max(140, Math.min({V2_STAGE_H - 86}, (y0Raw !== null && isFinite(y0Raw)) ? y0Raw : 640));
  const psW = (chart.priceScale('right') && chart.priceScale('right').width) ? chart.priceScale('right').width() : 82;
  const plotRight = Math.max(740, {V2_LEFT_W - 8} - (psW || 82) - 4);
  let x0 = (F.candles.length > 0) ? chart.timeScale().timeToCoordinate(F.candles[F.candles.length-1].time) : null;
  if(x0 === null || !isFinite(x0)) x0 = plotRight * 0.56;
  const xAxis = Math.min(plotRight - 178, Math.max(x0 + 54, plotRight * 0.80));

  const ytArr = [];
  for(let i=1; i<=5; i++){{
    const ytRaw = cSeries.priceToCoordinate(F.tpsY[i-1]);
    const prevLim = (i === 1) ? (yBase - 14) : (ytArr[i-2] - 12);
    let ytVal = (ytRaw !== null && isFinite(ytRaw)) ? ytRaw : (yBase - i * 86);
    ytVal = Math.max(42, Math.min(prevLim, ytVal));
    ytArr.push(ytVal);
  }}

  let drawingOrArrivedMax = 0;
  let arrivedMax = 0;
  let yTip = yBase;
  let isExtending = false;
  let segProg = 0.0;
  for(let i=1; i<=5; i++){{
    const tm = timings[String(i)];
    if(!tm) continue;
    const yStart = (i === 1) ? yBase : ytArr[i-2];
    const yEnd = ytArr[i-1];
    if(t >= tm.arrivedAt){{
      arrivedMax = i;
      drawingOrArrivedMax = i;
      yTip = yEnd;
    }} else if(t >= tm.drawStart){{
      drawingOrArrivedMax = i;
      const dur = Math.max(0.35, tm.arrivedAt - tm.drawStart);
      const raw = Math.max(0.0, Math.min(1.0, (t - tm.drawStart) / dur));
      const ease = raw < 0.5 ? 4 * raw * raw * raw : 1 - Math.pow(-2 * raw + 2, 3) / 2;
      yTip = yStart + (yEnd - yStart) * ease;
      isExtending = true;
      segProg = raw;
      break;
    }} else {{
      break;
    }}
  }}

  const tpCols = ['#4cc9f0', '#38bdf8', '#00e5ff', '#ffd166', '#00ff9d'];
  const tags = [1, 2, 3, 4, 5].map(k => {{
    const tm = timings[String(k)];
    return {{
      el: document.getElementById('tag' + k),
      yt: ytArr[k - 1],
      col: tpCols[k - 1],
      arrived: !!(tm && t >= tm.arrivedAt),
    }};
  }});

  renderVerticalRocketVisual({{
    t: t,
    yBase: yBase,
    xAxis: xAxis,
    plotRight: plotRight,
    stageH: {V2_STAGE_H},
    yTip: yTip,
    isExtending: isExtending,
    segProg: segProg,
    tags: tags,
    mbEl: document.getElementById('measure-box'),
    mbShow: !!(timings['5'] && t >= timings['5'].arrivedAt),
    mbTargetY: ytArr[4],
    mbMinLeft: 180,
  }});
  return {{ drawingOrArrivedMax, arrivedMax }};
}}

function fmtClock(sec){{
  const s = Math.max(0, Math.floor(sec));
  return String(Math.floor(s/60)).padStart(2,'0') + ':' + String(s%60).padStart(2,'0');
}}

window.__renderFrame = function(fi){{
  const t = fi / C.inFps;
  document.getElementById('clock-lbl').textContent = fmtClock(t) + ' / ' + fmtClock(C.totalSec);

  const pb = C.phaseBounds;
  const candleStart = pb.candleStart || 0.0;
  const aiStart = pb.aiStart || 18.0;
  const aiEnd = pb.aiEnd || 20.6;
  const detectAt = pb.detectAt || 23.6;

  // 도달 단계에 맞춰 15m -> 4H (TP4부터) -> 1D (TP5) 상위 타임프레임 전환
  let drawMax = 0, arrMax = 0;
  for(let k=1; k<=5; k++){{
    const tm = C.tpTimings[String(k)];
    if(tm && t >= tm.drawStart) drawMax = k;
    if(tm && t >= tm.arrivedAt) arrMax = k;
  }}
  const targetFrameKey = (drawMax >= 5) ? '1d' : (drawMax >= 4 ? '4h' : '15m');
  const frameSwitched = syncFrameIfNeeded(targetFrameKey, drawMax);

  const nCand = F.candles.length;
  const freezeCount = Math.max(12, nCand - 5);
  let showBarCount = nCand;
  if(nCand > 0){{
    if(activeFrameKey === '4h' || activeFrameKey === '1d'){{
      showBarCount = nCand;
    }} else if(t < aiStart){{
      const u = Math.max(0.0, Math.min(1.0, (t - candleStart) / Math.max(1.0, aiStart - candleStart)));
      showBarCount = Math.max(24, Math.floor(nCand * 0.62 + (freezeCount - nCand * 0.62) * u));
    }} else if(t < aiEnd){{
      showBarCount = freezeCount;
    }} else if(t < detectAt){{
      const u = Math.max(0.0, Math.min(1.0, (t - aiEnd) / Math.max(0.5, detectAt - aiEnd)));
      showBarCount = Math.min(nCand, Math.floor(freezeCount + (nCand - freezeCount) * u));
    }} else {{
      showBarCount = nCand;
    }}
    const chartDataKey = activeFrameKey + '|' + showBarCount;
    if(!frameSwitched && (activeFrameKey === '15m' || activeFrameKey === 'default') && chartDataKey !== lastChartDataKey){{
      const dispC = [];
      for(let i=0; i<showBarCount; i++) dispC.push(F.candles[i]);
      for(let i=showBarCount; i<nCand; i++) dispC.push({{ time: F.candles[i].time }});
      for(let i=0; i<F.wsTail.length; i++) dispC.push(F.wsTail[i]);
      cSeries.setData(dispC);
      vSeries.setData(F.vol.slice(0, showBarCount));
      ma5S.setData(F.ma5.slice(0, showBarCount).filter(Boolean));
      ma9S.setData(F.ma9.slice(0, showBarCount).filter(Boolean));
      ma20S.setData(F.ma20.slice(0, showBarCount).filter(Boolean));
    }}
    if(frameSwitched || chartDataKey !== lastChartDataKey){{
      lastChartDataKey = chartDataKey;
      const lastIdx = Math.max(0, showBarCount - 1);
      const lb = F.candles[lastIdx];
      const cls = lb.close >= lb.open ? 'tv-val-up' : 'tv-val-dn';
      elOhO.textContent = fmtReal(lb.open); elOhO.className = cls;
      elOhH.textContent = fmtReal(lb.high); elOhH.className = cls;
      elOhL.textContent = fmtReal(lb.low); elOhL.className = cls;
      elOhC.textContent = fmtReal(lb.close); elOhC.className = cls;
      elBarTime.textContent = F.tAll[lastIdx] || '-';
      elM5.textContent = F.ma5[lastIdx] ? fmtReal(F.ma5[lastIdx].value) : '-';
      elM9.textContent = F.ma9[lastIdx] ? fmtReal(F.ma9[lastIdx].value) : '-';
      elM20.textContent = F.ma20[lastIdx] ? fmtReal(F.ma20[lastIdx].value) : '-';
    }}
  }}

  const isDetected = (t >= detectAt);
  if(nCand > 0){{
    const mKey = activeFrameKey + '|' + (isDetected ? '1' : '0');
    if(mKey !== lastMarkerKey){{
      lastMarkerKey = mKey;
      cSeries.setMarkers(isDetected ? [{{ time: F.candles[nCand-1].time, position:'belowBar', color:'#00e676', shape:'arrowUp', text:'DETECT', size:2 }}] : []);
    }}
  }}

  syncYBounds(isDetected, drawMax);

  syncPriceLine('detect', isDetected, {{ price: F.entryY, color:'#38bdf8', lineWidth:2, lineStyle:0, axisLabelVisible:true, title:'DETECT' }});
  syncPriceLine('sl', isDetected, {{ price: F.slY, color:'#ef4444', lineWidth:2, lineStyle:2, axisLabelVisible:true, title:'SL' }});
  const tpCols = ['#4cc9f0','#38bdf8','#00e5ff','#ffd166','#00ff9d'];
  for(let k=1; k<=5; k++){{
    const tm = C.tpTimings[String(k)];
    syncPriceLine('tp'+k, (tm && F.tpsY[k-1] !== undefined) ? (t >= tm.arrivedAt) : false, {{
      price: F.tpsY[k-1], color: tpCols[k-1], lineWidth: k>=4?2:1.6, lineStyle:2, axisLabelVisible:true, title:''
    }});
  }}

  drawArrows(t);
  updateZones(isDetected, arrMax);

  for(let k=1; k<=5; k++){{
    const row = document.getElementById('tp-row-'+k);
    const pxEl = document.getElementById('tp-px-'+k);
    const pctEl = document.getElementById('tp-pct-'+k);
    const expEl = document.getElementById('tp-exp-'+k);
    const tm = C.tpTimings[String(k)];
    const isArr = tm ? (t >= tm.arrivedAt) : false;
    const isCurrent = (arrMax === k) || (t >= (pb.summaryStart || 84.0) && t < (pb.teaserStart || 92.0) && isArr);
    if(row){{
      row.classList.toggle('active', isCurrent);
      row.classList.toggle('arrived', isArr && !isCurrent);
      row.classList.toggle('waiting', !isArr);
    }}
    if(pxEl) pxEl.textContent = isArr ? pxEl.dataset.px : '🔒 ••••';
    if(pctEl) pctEl.textContent = isArr ? pctEl.dataset.pct : '🔒';
    if(expEl) expEl.textContent = isArr ? expEl.dataset.reason : expEl.dataset.wait;
  }}

  const legEl = document.getElementById('hdr-leg-txt');
  if(legEl){{
    if(t < aiStart) legEl.textContent = C.isEn ? '15M LIVE SCAN' : '15분 실시간 스캔';
    else if(t < detectAt) legEl.textContent = C.isEn ? 'AI TELEMETRY LOCK' : 'AI 지표 검증';
    else if(drawMax <= 3) legEl.textContent = C.isEn ? '15M · R1–R3 RESISTANCE' : '15분 · R1~R3 저항선';
    else if(drawMax === 4) legEl.textContent = C.isEn ? '4H MACRO · R4 ZONE' : '4H 매크로 · R4 저항선';
    else if(t < (pb.summaryStart || 84.0)) legEl.textContent = C.isEn ? '1D MACRO · R5 FULL MAP' : '1D 일봉 · R5 저항선';
    else legEl.textContent = C.isEn ? 'FULL RESISTANCE MAP' : '전체 저항 지도';
  }}

  const kpiT = document.getElementById('kpi-title'), kpiV = document.getElementById('kpi-val'), kpiS = document.getElementById('kpi-sub');
  if(arrMax >= 1){{
    const lv = C.tps[arrMax - 1];
    kpiT.textContent = C.isEn ? ('DISTANCE FROM DETECTION · R' + arrMax) : ('감지 후 저항 거리 · R' + arrMax);
    kpiV.textContent = '+' + lv.pct.toFixed(1) + '%';
    kpiS.textContent = (C.isEn ? 'Detected ' : '감지가 ') + C.entryStr + ' → ' + lv.price_str;
  }} else if(isDetected){{
    kpiT.textContent = C.isEn ? 'DETECTION & INVALIDATION LOCKED' : '감지구간 · 전략무효화 확정';
    kpiV.textContent = C.entryStr;
    kpiS.textContent = 'SL ' + C.slStr;
  }} else {{
    kpiT.textContent = C.isEn ? '15M LIVE CANDLE SCAN' : '실시간 차트 스캔 중';
    kpiV.textContent = 'SCANNING';
    kpiS.textContent = C.isEn ? 'Awaiting strategy detection lock...' : '실시간 15분봉 포착 탐색 중...';
  }}

  let subTxt = C.defaultSub;
  for(const sg of C.segs){{
    if(t >= sg.t0 && t <= sg.t1){{ subTxt = sg.sub; break; }}
  }}
  if(subTxt !== lastSubTxt){{
    lastSubTxt = subTxt;
    document.getElementById('sub-box').textContent = subTxt;
  }}

  let bMode = 'scan', bTag = 'SCANNING', bCol = '#00e5ff';
  if(t >= aiStart && t < detectAt){{ bMode = isDetected ? 'spotted' : 'bullish'; bTag = isDetected ? 'LOCKED!' : 'AI TELEMETRY'; bCol = '#00ff9d'; }}
  else if(isDetected && arrMax === 0){{ bMode = 'spotted'; bTag = 'DETECTED!'; bCol = '#38bdf8'; }}
  else if(arrMax >= 1 && t < (pb.summaryStart || 84.0)){{
    bMode = arrMax >= 3 ? 'dollar' : 'bullish';
    bTag = 'R' + arrMax + ' REACHED ✓';
    bCol = arrMax >= 4 ? '#ffd166' : '#00ff9d';
  }}
  else if(arrMax >= 1 && t < (pb.teaserStart || 90.0)){{
    bMode = 'star';
    bTag = 'R' + arrMax + ' FULL MAP ✓';
    bCol = '#00ff9d';
  }}
  else if(t >= (pb.teaserStart || 90.0) && t < (pb.exitStart || 96.0)){{ bMode = 'star'; bTag = 'SECRET KEY ★'; bCol = '#ffd166'; }}
  else if(t >= (pb.exitStart || 96.0)){{ bMode = 'wink'; bTag = 'B.C.S ;)'; bCol = '#38bdf8'; }}

  renderAIIntroOverlay(t, aiStart, aiEnd);
  window.renderCyberBull3D('bot-bull-cv', t, bMode, {{ phase: 0.0, showRing: true, steamBoost: (t>=aiStart && t<detectAt) }});
  const tagEl = document.getElementById('bot-mode-tag');
  tagEl.textContent = bTag; tagEl.style.color = bCol; tagEl.style.borderColor = bCol;
  const speaking = C.segs.some(sg => t >= sg.t0 && t <= sg.t1);
  document.querySelectorAll('.wbar').forEach((bar, i)=>{{
    bar.style.height = (speaking ? (6 + Math.abs(Math.sin(t*14+i))*13) : (4 + Math.abs(Math.sin(t*2.5+i))*3)).toFixed(1) + 'px';
  }});
}};

requestAnimationFrame(()=>requestAnimationFrame(()=>{{
  window.__renderFrame(0);
  window.__V2_READY = true;
}}));
</script></body></html>"""
    return html_doc


def _load_v2_15m_chart_df(symbol, is_long, allow_synthetic_candles=False, ts_tag=None, orig_price=1.0):
    """요청사항 #4 + 큰 프레임: 15분봉(15m) 최대 V2_CHART_CANDLE_LIMIT(260)봉 우선 로드 + MA5/9/20 계산, 미수신 시 폴백"""
    df = fetch_exact_bybit_klines(symbol, "15", limit=V2_CHART_CANDLE_LIMIT, min_rows=20)
    tf_str = "15"
    if df is None or getattr(df, "empty", True) or len(df) < 20:
        df_fb, tf_fb = _load_signal_chart_df(symbol, is_long)
        if df_fb is not None and not getattr(df_fb, "empty", True) and len(df_fb) >= 20:
            df, tf_str = df_fb, str(tf_fb)
    if (df is None or getattr(df, "empty", True) or len(df) < 20) and allow_synthetic_candles:
        rows = []
        n_syn = V2_CHART_CANDLE_LIMIT
        base_t = (int(ts_tag or time.time()) - n_syn * 900) * 1000
        px_cur = orig_price * 0.91
        for i in range(n_syn):
            wave = 0.0018 * float(np.sin(i / 14.0))
            nxt = px_cur * (1.0 + 0.00035 + wave + (0.0011 if i % 3 == 0 else -0.0005))
            rows.append({"timestamp": base_t + i * 900000, "open": px_cur, "high": max(px_cur, nxt) * 1.0045, "low": min(px_cur, nxt) * 0.9955, "close": nxt, "volume": 1000.0 + i * 18})
            px_cur = nxt
        df = pd.DataFrame(rows)
        tf_str = "15"
    if df is not None and not getattr(df, "empty", True):
        df = df.iloc[-V2_CHART_CANDLE_LIMIT:].copy().reset_index(drop=True)
        df["ma5"] = df["close"].rolling(5, min_periods=1).mean()
        df["ma9"] = df["close"].rolling(9, min_periods=1).mean()
        df["ma20"] = df["close"].rolling(20, min_periods=1).mean()
    return df, tf_str


def generate_signal_chart_video_bytes_v2(
    res,
    lang="en",
    out_root=".",
    allow_synthetic_candles=False,
    save_flame_preview=False,
    include_mla_zip=None,
    yt_direct_upload=False,
):
    """
    1920x1080 16:9 (15분봉 · 1.1배속 무중첩 · 감지 3초전 AI 블러 · 순차 TP 해금 · 영화식 거래량 상단 자막).
    - 반환: {"video", "width", "height", "duration", "snapshot_path", "recipe_path", "display_tps"}
    """
    symbol = str(res.get("symbol", "")).upper().strip()
    orig_price = to_float(res.get("price"), 0.0)
    if not symbol or orig_price <= 0:
        return None

    canon = canonical_lang(lang)
    is_en = (canon == "en")
    base = str(res.get("base_coin") or res.get("base") or symbol.replace("USDT", "")).upper()
    is_long = bool(res.get("is_long_term") or str(res.get("track_type", "")).upper() == "TRACK_D")
    ts_tag = int(to_float(res.get("created_at"), time.time()))

    preset_meta = res.get("coin_meta") if isinstance(res.get("coin_meta"), dict) else None
    # 병렬 데이터 수집: 코인 메타 + 15m/1H/4H/1D 캔들 5종 동시 조회로 초기 대기 시간 단축
    with ThreadPoolExecutor(max_workers=5) as fetch_ex:
        fut_meta = None if preset_meta is not None else fetch_ex.submit(fetch_coin_meta, symbol, bybit_fallback=res)
        fut_15m = fetch_ex.submit(
            _load_v2_15m_chart_df,
            symbol,
            is_long,
            allow_synthetic_candles=allow_synthetic_candles,
            ts_tag=ts_tag,
            orig_price=orig_price,
        )
        fut_1h = fetch_ex.submit(fetch_exact_bybit_klines, symbol, "60", limit=120, min_rows=10)
        fut_4h = fetch_ex.submit(fetch_exact_bybit_klines, symbol, "240", limit=180, min_rows=10)
        fut_1d = fetch_ex.submit(fetch_exact_bybit_klines, symbol, "D", limit=150, min_rows=10)

        coin_meta = preset_meta if preset_meta is not None else (fut_meta.result() or {})
        fut_icon = fetch_ex.submit(download_coin_icon_b64, coin_meta.get("icon_url")) if coin_meta.get("icon_url") else None
        df, tf_str = fut_15m.result()
        df_1h = fut_1h.result()
        df_4h = fut_4h.result()
        df_1d = fut_1d.result()
        icon_b64 = fut_icon.result() if fut_icon is not None else None

    if df is None or df.empty or len(df) < 20:
        return None

    last_df_close = to_float(df["close"].iloc[-1], orig_price)
    if bool(res.get("preserve_ref_price")) and orig_price > 0:
        live_price = orig_price
    else:
        live_price = last_df_close if last_df_close > 0 else orig_price
    res_eff = dict(res, price=live_price, base_coin=base, symbol=symbol)
    if to_float(res_eff.get("turnover_m"), 0.0) <= 0 and to_float(coin_meta.get("volume_24h_m"), 0.0) > 0:
        res_eff["turnover_m"] = to_float(coin_meta.get("volume_24h_m"))
    if to_float(res_eff.get("oi_m"), 0.0) <= 0 and to_float(coin_meta.get("oi_usd"), 0.0) > 0:
        res_eff["oi_m"] = round(to_float(coin_meta.get("oi_usd")) / 1e6, 2)
    if to_float(res_eff.get("funding_pct"), 0.0) == 0.0 and to_float(coin_meta.get("funding_pct"), 0.0) != 0.0:
        res_eff["funding_pct"] = to_float(coin_meta.get("funding_pct"))

    display_tps = build_display_tp5_levels(res_eff, df_1h=df_1h, df_1d=df_1d)

    sl_pct = int(round(to_float(res_eff.get("sl_pct"), LONGTERM_SL_PCT if is_long else FIXED_SL_PCT)))
    sl_price = to_float(res_eff.get("stop_price"), live_price * (1.0 - sl_pct / 100.0))
    if sl_price <= 0 or sl_price >= live_price:
        sl_price = cfg.round_price_sig(live_price * (1.0 - sl_pct / 100.0))
    res_eff["stop_price"] = sl_price

    # 1) 균일 1.1배속(fixed_atempo=1.10, max_slot_sec=None) 발화 실측 후 무중첩 순차 배치
    prelim_spec = _build_v2_signal_narration_spec(res_eff, coin_meta, display_tps, total_sec=V2_TOTAL_SEC)
    tts_key = "tts_en" if is_en else f"tts_{canon}"
    voice_lang = "en" if is_en else canon

    snap_dir = os.path.join(out_root, SNAPSHOTS_DIR)
    rec_dir = os.path.join(out_root, RECIPES_DIR)
    os.makedirs(snap_dir, exist_ok=True)
    os.makedirs(rec_dir, exist_ok=True)
    snap_path = os.path.join(snap_dir, f"{symbol}_{ts_tag}.png")
    recipe_path = os.path.join(rec_dir, f"{symbol}_{ts_tag}_signal.json")

    if not shutil.which("ffmpeg") or not _ensure_playwright():
        return None

    meta_slim = {
        k: coin_meta.get(k)
        for k in ("symbol", "base_coin", "name", "market_cap", "market_cap_m", "volume_24h", "volume_24h_m", "sector", "summary_en", "summary_ko", "icon_url")
    }
    with tempfile.TemporaryDirectory() as tmpdir:
        measured_durs = {}
        raw_seg_mp3s = {}

        def _synth_one_seg(idx_sg):
            idx_i, sg_i = idx_sg
            txt_i = sg_i.get(tts_key) or sg_i["tts_en"]
            mp3_i = os.path.join(tmpdir, f"tts_{idx_i:02d}.mp3")
            ok_v, dur_v, _ = synth_bull_voice_v2(
                txt_i, mp3_i, lang=voice_lang, max_slot_sec=None, fixed_atempo=V2_VOICE_TEMPO
            )
            return sg_i["key"], ok_v, dur_v, mp3_i

        # 11개 세그먼트 TTS 병렬 합성 (4워커, 세그먼트 순서·품질 100% 동일 유지)
        with ThreadPoolExecutor(max_workers=4) as tts_ex:
            for seg_key, ok_v, dur_v, mp3_p in tts_ex.map(_synth_one_seg, enumerate(prelim_spec["segments"])):
                if ok_v and dur_v > 0:
                    measured_durs[seg_key] = dur_v
                    raw_seg_mp3s[seg_key] = mp3_p

        narration_spec = _build_v2_signal_narration_spec(
            res_eff, coin_meta, display_tps, total_sec=V2_TOTAL_SEC, measured_durs=measured_durs
        )
        # 입력 프레임(V2_IN_FPS=8) 정수 경계 정렬 -> 영상 스트림과 마스터/더빙 오디오 길이 0ms 오차 보장
        total_sec = round(float(narration_spec["total_sec"]) * V2_IN_FPS) / float(V2_IN_FPS)
        narration_spec["total_sec"] = total_sec
        assert total_sec >= 100.0

        def _resample_real_macro(df_src, step_ms_val):
            if df_src is None or getattr(df_src, "empty", True) or "timestamp" not in df_src.columns:
                return None
            work = df_src.sort_values("timestamp", ascending=True).copy()
            work["_b"] = (work["timestamp"].astype("int64") // int(step_ms_val)) * int(step_ms_val)
            agg = (
                work.groupby("_b", sort=True)
                .agg(
                    timestamp=("_b", "first"),
                    open=("open", "first"),
                    high=("high", "max"),
                    low=("low", "min"),
                    close=("close", "last"),
                    volume=("volume", "sum"),
                )
                .reset_index(drop=True)
            )
            agg["timestamp"] = agg["timestamp"].astype("int64")
            return agg if len(agg) >= 6 else None

        def _ensure_macro_df(df_cand, tf_key, step_ms_val, n_bars_target, anchor_px):
            """상위 타임프레임(4H/1D) 실데이터 최우선 -> 1H/15m 실데이터 리샘플 -> 최후 수단 폴백."""
            if df_cand is not None and not getattr(df_cand, "empty", True) and len(df_cand) >= 8:
                d = df_cand.copy().sort_values("timestamp", ascending=True).reset_index(drop=True)
                if len(d) > n_bars_target:
                    d = d.iloc[-n_bars_target:].reset_index(drop=True)
                d["ma5"] = d["close"].rolling(5, min_periods=1).mean()
                d["ma9"] = d["close"].rolling(9, min_periods=1).mean()
                d["ma20"] = d["close"].rolling(20, min_periods=1).mean()
                return d
            # 실데이터 리샘플 우선 (인위적 np.sin 캔들 왜곡 방지!)
            for src_df in (df_1h, df):
                res_d = _resample_real_macro(src_df, step_ms_val)
                if res_d is not None and len(res_d) >= 6:
                    if len(res_d) > n_bars_target:
                        res_d = res_d.iloc[-n_bars_target:].reset_index(drop=True)
                    res_d["ma5"] = res_d["close"].rolling(5, min_periods=1).mean()
                    res_d["ma9"] = res_d["close"].rolling(9, min_periods=1).mean()
                    res_d["ma20"] = res_d["close"].rolling(20, min_periods=1).mean()
                    return res_d
            # 오프라인 더미 테스트 전용 최후 안전 폴백
            last_ts = int(to_float(df["timestamp"].iloc[-1], ts_tag * 1000))
            base_rows = []
            start_px = live_price * (0.76 if tf_key == "1d" else 0.86)
            peak_hist = max(anchor_px * 0.72, live_price * (1.28 if tf_key == "1d" else 1.14))
            px_cur = start_px
            total_b = max(48, n_bars_target)
            for idx_b in range(total_b):
                t_b = last_ts - (total_b - 1 - idx_b) * step_ms_val
                prog = idx_b / max(1, total_b - 1)
                if prog < 0.35:
                    target_mid = start_px + (peak_hist - start_px) * (prog / 0.35)
                elif prog < 0.75:
                    target_mid = peak_hist - (peak_hist - live_price * 0.90) * ((prog - 0.35) / 0.40)
                else:
                    target_mid = live_price * 0.90 + (live_price - live_price * 0.90) * ((prog - 0.75) / 0.25)
                wick = abs(float(np.sin(idx_b * 1.3))) * 0.028 + 0.008
                close_b = live_price if idx_b == total_b - 1 else target_mid * (1.0 + 0.015 * float(np.sin(idx_b / 3.2)))
                high_b = max(px_cur, close_b) * (1.0 + wick)
                low_b = min(px_cur, close_b) * (1.0 - wick * 0.85)
                base_rows.append({"timestamp": t_b, "open": px_cur, "high": high_b, "low": low_b, "close": close_b, "volume": 4000.0 + idx_b * 120})
                px_cur = close_b
            d_syn = pd.DataFrame(base_rows)
            d_syn["ma5"] = d_syn["close"].rolling(5, min_periods=1).mean()
            d_syn["ma9"] = d_syn["close"].rolling(9, min_periods=1).mean()
            d_syn["ma20"] = d_syn["close"].rolling(20, min_periods=1).mean()
            return d_syn

        def _build_tf_frame_bundle(df_src, frame_key, tf_code_lbl, step_s_val, cap_tp_idx):
            """타임프레임별 비선형 스케일·캔들·TP yScaled 패키지 생성."""
            cap_px = to_float(display_tps[min(4, cap_tp_idx - 1)]["price"], live_price * 1.4)
            c_min = to_float(df_src["low"].min(), live_price * 0.94)
            c_max = to_float(df_src["high"].max(), live_price * 1.04)
            lo_p = min(c_min, live_price * 0.985)
            hi_p = max(c_max, live_price * 1.015)
            if hi_p <= lo_p:
                lo_p, hi_p = live_price * 0.98, live_price * 1.02
            c_span = max(hi_p - lo_p, live_price * 0.025)
            headroom_mul = 0.88 if cap_tp_idx <= 3 else (0.78 if cap_tp_idx == 4 else 0.72)
            min_comp = 0.14 if cap_tp_idx <= 3 else (0.08 if cap_tp_idx == 4 else 0.05)
            up_c = float(np.clip((c_span * headroom_mul) / max(cap_px - hi_p, live_price * 0.02), min_comp, 1.0)) if cap_px > hi_p else 1.0
            dn_c = float(np.clip((c_span * 0.18) / max(lo_p - sl_price, live_price * 0.01), 0.06, 1.0)) if sl_price < lo_p else 1.0

            def _fwd_tf(val):
                v = to_float(val, live_price)
                if v > hi_p:
                    return hi_p + (v - hi_p) * up_c
                if v < lo_p:
                    return lo_p - (lo_p - v) * dn_c
                return v

            tz_u = timezone.utc if is_en else KST
            tz_off = 0 if is_en else (9 * 3600)
            tz_suf = "UTC" if is_en else "KST"
            c_js, v_js, m5_js, m9_js, m20_js, t_strs = [], [], [], [], [], []
            prev_t = -1
            for _, row_f in df_src.iterrows():
                ms_v = to_float(row_f["timestamp"], 0)
                t_v = int(ms_v // 1000) + tz_off
                if t_v <= prev_t:
                    t_v = prev_t + step_s_val
                prev_t = t_v
                oo, hh, ll, cc, vv = to_float(row_f["open"]), to_float(row_f["high"]), to_float(row_f["low"]), to_float(row_f["close"]), to_float(row_f["volume"])
                c_js.append({"time": t_v, "open": _fwd_tf(oo), "high": _fwd_tf(hh), "low": _fwd_tf(ll), "close": _fwd_tf(cc)})
                v_js.append({"time": t_v, "value": vv, "color": "rgba(16,185,129,0.38)" if cc >= oo else "rgba(239,68,68,0.38)"})
                m5v = row_f.get("ma5") if "ma5" in df_src.columns else None
                m9v = row_f.get("ma9") if "ma9" in df_src.columns else None
                m20v = row_f.get("ma20") if "ma20" in df_src.columns else None
                m5_js.append({"time": t_v, "value": _fwd_tf(m5v)} if pd.notna(m5v) else None)
                m9_js.append({"time": t_v, "value": _fwd_tf(m9v)} if pd.notna(m9v) else None)
                m20_js.append({"time": t_v, "value": _fwd_tf(m20v)} if pd.notna(m20v) else None)
                t_strs.append(datetime.fromtimestamp(ms_v / 1000.0, tz=tz_u).strftime(f"%Y-%m-%d %H:%M {tz_suf}"))

            ws_cnt = max(56, min(115, int(round(len(c_js) * 0.42))))
            ws_t = [{"time": c_js[-1]["time"] + (idx_w * step_s_val)} for idx_w in range(1, ws_cnt + 1)]
            return {
                "key": frame_key,
                "tfName": tf_code_lbl,
                "highPiv": hi_p,
                "lowPiv": lo_p,
                "upComp": up_c,
                "downComp": dn_c,
                "entryY": round(_fwd_tf(live_price), 6),
                "slY": round(_fwd_tf(sl_price), 6),
                "tpsY": [round(_fwd_tf(lv["price"]), 6) for lv in display_tps],
                "candLowBound": _fwd_tf(c_min) - c_span * 0.12,
                "candHighBound": _fwd_tf(c_max) + c_span * 0.12,
                "slBound": _fwd_tf(sl_price) - c_span * 0.06,
                "topPad": c_span * 0.09,
                "candles": c_js,
                "wsTail": ws_t,
                "vol": v_js,
                "ma5": m5_js,
                "ma9": m9_js,
                "ma20": m20_js,
                "tAll": t_strs,
            }

        step_sec_base = {"720": 43200, "240": 14400, "60": 3600, "15": 900}.get(str(tf_str), 900)
        tf_name = {"720": "12H", "240": "4H", "60": "1H", "15": "15m"}.get(str(tf_str), "15m")
        df_4h_macro = _ensure_macro_df(df_4h, "4h", 14400 * 1000, 120, display_tps[3]["price"])
        df_1d_macro = _ensure_macro_df(df_1d, "1d", 86400 * 1000, 90, display_tps[4]["price"])

        frame_15m = _build_tf_frame_bundle(df, "15m", tf_name, step_sec_base, 3)
        frame_4h = _build_tf_frame_bundle(df_4h_macro, "4h", "4H", 14400, 4)
        frame_1d = _build_tf_frame_bundle(df_1d_macro, "1d", "1D", 86400, 5)

        for idx_t, lv in enumerate(display_tps):
            lv["yScaled"] = frame_15m["tpsY"][idx_t]

        decimals = 6 if live_price < 0.01 else (5 if live_price < 1 else (4 if live_price < 10 else (3 if live_price < 1000 else 2)))

        segs_ui = [
            {"t0": sg["t0"], "t1": sg["t1"], "sub": sg["sub_en"] if is_en else sg["sub_ko_jp"]}
            for sg in narration_spec["segments"]
        ]

        raw_nodes = build_coin_real_agent_nodes(res_eff, is_profit=False, tp3_pct=display_tps[2]["pct"], sl_pct=sl_pct)
        sx_n, sy_n = V2_LEFT_W / 960.0, V2_STAGE_H / 820.0
        for nd in raw_nodes:
            nd["x"] = int(round(nd["x"] * sx_n))
            nd["y"] = int(round(nd["y"] * sy_n))

        cfg_obj = {
            "symbol": symbol,
            "base_coin": base,
            "is_long": is_long,
            "isEn": is_en,
            "score": int(round(to_float(res_eff.get("score"), 90))),
            "tf_name": tf_name,
            "decimals": decimals,
            "inFps": V2_IN_FPS,
            "totalSec": total_sec,
            "entryPrice": live_price,
            "entryStr": fmt_price(live_price),
            "slPrice": sl_price,
            "slStr": fmt_price(sl_price),
            "entryY": frame_15m["entryY"],
            "slY": frame_15m["slY"],
            "lowPiv": frame_15m["lowPiv"],
            "highPiv": frame_15m["highPiv"],
            "upComp": frame_15m["upComp"],
            "downComp": frame_15m["downComp"],
            "candLowBound": frame_15m["candLowBound"],
            "candHighBound": frame_15m["candHighBound"],
            "slBound": frame_15m["slBound"],
            "topPad": frame_15m["topPad"],
            "tps": display_tps,
            "tpTimings": {str(k): v for k, v in narration_spec["tp_timings"].items()},
            "phaseBounds": narration_spec["phase_bounds"],
            "aiNodes": raw_nodes,
            "candles": frame_15m["candles"],
            "wsTail": frame_15m["wsTail"],
            "vol": frame_15m["vol"],
            "ma5": frame_15m["ma5"],
            "ma9": frame_15m["ma9"],
            "ma20": frame_15m["ma20"],
            "tAll": frame_15m["tAll"],
            "frames": {"15m": frame_15m, "4h": frame_4h, "1d": frame_1d},
            "segs": segs_ui,
            "defaultSub": f"${base} · {tf_name} LIVE SCAN",
        }

        if is_en or not os.path.exists(recipe_path):
            recipe_doc = {
                "symbol": symbol,
                "base_coin": base,
                "is_long_term": is_long,
                "created_at": ts_tag,
                "master_lang": canon,
                "unified_platforms": ["x", "rumble", "youtube"],
                "active_locales": list(SIGNAL_YOUTUBE_ACTIVE_LANGS),
                "available_tts_locales": list(ALL_KNOWN_LOCALE_KEYS),
                "price": live_price,
                "stop_price": sl_price,
                "sl_pct": sl_pct,
                "total_sec": total_sec,
                "bull_snort_at": narration_spec["bull_snort_at"],
                "chapters": narration_spec["chapters"],
                "sfx_schedule": narration_spec["sfx_schedule"],
                "display_tps": [{k: v for k, v in lv.items() if k != "yScaled"} for lv in display_tps],
                "coin_meta": meta_slim,
                "segments": narration_spec["segments"],
            }
            with open(recipe_path, "w", encoding="utf-8") as rf:
                json.dump(recipe_doc, rf, ensure_ascii=False, separators=(",", ":"))

        html_doc = _render_v2_html(cfg_obj, display_tps, coin_meta, icon_b64, lang=lang)
        sfx = generate_sfx_pack_v2(tmpdir, total_sec=total_sec)
        tts_tracks = [(raw_seg_mp3s[sg["key"]], sg["t0"], 1.0) for sg in narration_spec["segments"] if sg["key"] in raw_seg_mp3s]
        sfx_tracks = [(sfx[item["key"]], to_float(item["at"], 0.0), to_float(item.get("vol"), 0.5)) for item in narration_spec["sfx_schedule"] if item.get("key") in sfx]

        bed_wav = os.path.join(tmpdir, "sfx_bgm_bed.wav")
        ok_bed, err_bed = render_bgm_sfx_bed(bed_wav, total_sec, sfx_tracks, bgm_wav=sfx["bgm"], bgm_vol=0.14)
        if not ok_bed:
            print(f"[V2 오디오 베드 경고] {symbol}: {err_bed}")
        master_audio = os.path.join(tmpdir, f"master_{canon}.mp3")
        ok_mix, err_mix = mix_bed_with_tts_track(bed_wav, tts_tracks, total_sec, master_audio, codec="mp3", bitrate="128k")
        if not ok_mix:
            print(f"[V2 마스터 오디오 믹스 경고] {symbol}: {err_mix}")

        mla_zip_bytes = b""
        mla_zip_filename = ""
        mla_counts = {}
        mla_audio_langs = []
        yt_upload_result = {}
        want_mla_zip = (
            bool(getattr(cfg, "AUTO_SEND_SIGNAL_MLA_ZIP", True))
            if include_mla_zip is None
            else bool(include_mla_zip)
        )

        html_path = os.path.join(tmpdir, f"v2_{canon}.html")
        with open(html_path, "w", encoding="utf-8") as hf:
            hf.write(html_doc)

        total_frames = int(round(total_sec * V2_IN_FPS))
        intro_sec_eff = float(narration_spec.get("intro_sec", V2_THUMB_INTRO_SEC))
        intro_frames = max(0, min(total_frames - 1, int(round(intro_sec_eff * V2_IN_FPS))))
        snap_fi = min(total_frames - 1, int(round(narration_spec["snapshot_at"] * V2_IN_FPS)))
        flame_fi = -1
        flame_snap_path = ""
        if save_flame_preview and 3 in narration_spec.get("tp_timings", {}):
            tp3_tm = narration_spec["tp_timings"][3]
            flame_t = float(tp3_tm["drawStart"]) + (float(tp3_tm["arrivedAt"]) - float(tp3_tm["drawStart"])) * 0.55
            flame_fi = min(total_frames - 1, max(0, int(round(flame_t * V2_IN_FPS))))
            flame_snap_path = os.path.join(snap_dir, f"{symbol}_{ts_tag}_flame_preview.png")

        thumb_bytes = b""
        intro_thumb_jpg = ""
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-setuid-sandbox", "--disable-dev-shm-usage"])
            try:
                # 0.0~2.0초 X 자동재생용 하트황소 썸네일 인트로 + 텔레그램 공용 PNG를 동일 브라우저에서 1회 캡처
                if intro_frames > 0:
                    try:
                        from mla_audio_builder import render_signal_thumbnail_html

                        thumb_html_doc = render_signal_thumbnail_html(
                            symbol, base, display_tps, coin_meta, icon_b64=icon_b64, lang="en"
                        )
                        thumb_html_p = os.path.join(tmpdir, "intro_thumb.html")
                        with open(thumb_html_p, "w", encoding="utf-8") as thf:
                            thf.write(thumb_html_doc)
                        t_png = os.path.join(tmpdir, "intro_thumb.png")
                        t_jpg = os.path.join(tmpdir, "intro_thumb.jpg")
                        tpage = browser.new_page(viewport={"width": VIDEO_W_16X9, "height": VIDEO_H_16X9}, device_scale_factor=1.0)
                        try:
                            tpage.goto(Path(thumb_html_p).resolve().as_uri(), wait_until="load", timeout=25000)
                            tpage.wait_for_function("window.__THUMB_READY === true", timeout=10000)
                            tpage.wait_for_timeout(120)
                            tpage.screenshot(path=t_png, type="png")
                            tpage.screenshot(path=t_jpg, type="jpeg", quality=92)
                        finally:
                            if hasattr(tpage, "close"):
                                tpage.close()
                        if os.path.exists(t_png) and os.path.getsize(t_png) > 0:
                            with open(t_png, "rb") as tf_in:
                                thumb_bytes = tf_in.read()
                        if os.path.exists(t_jpg) and os.path.getsize(t_jpg) > 0:
                            intro_thumb_jpg = t_jpg
                    except Exception as intro_ex:
                        print(f"[V2 2초 썸네일 인트로 경고] {symbol}: {intro_ex}")

                chart_start_fi = 0
                if intro_frames > 0 and intro_thumb_jpg and os.path.exists(intro_thumb_jpg):
                    for fi_i in range(intro_frames):
                        shutil.copyfile(intro_thumb_jpg, os.path.join(tmpdir, f"vf_{fi_i:04d}.jpg"))
                    chart_start_fi = intro_frames

                page = browser.new_page(viewport={"width": VIDEO_W_16X9, "height": VIDEO_H_16X9}, device_scale_factor=1.0)
                page.goto(Path(html_path).resolve().as_uri(), wait_until="load", timeout=30000)
                page.wait_for_function("window.__V2_READY === true", timeout=15000)
                page.wait_for_timeout(120)
                for fi in range(chart_start_fi, total_frames):
                    page.evaluate(f"window.__renderFrame({fi})")
                    frame_p = os.path.join(tmpdir, f"vf_{fi:04d}.jpg")
                    page.screenshot(path=frame_p, type="jpeg", quality=90)
                    if fi == snap_fi:
                        page.screenshot(path=snap_path, type="png")
                    if flame_fi >= 0 and fi == flame_fi and flame_snap_path:
                        page.screenshot(path=flame_snap_path, type="png")
            finally:
                browser.close()

        out_mp4 = os.path.join(tmpdir, f"signal_v2_{canon}.mp4")
        video_bytes, enc_err = encode_16x9_mp4_with_audio(
            os.path.join(tmpdir, "vf_%04d.jpg"),
            out_mp4,
            total_sec=total_sec,
            audio_path=master_audio,
            in_fps=V2_IN_FPS,
            out_fps=V2_OUT_FPS,
            width=VIDEO_W_16X9,
            height=VIDEO_H_16X9,
        )
        if not video_bytes:
            print(f"[video_signal_v2 실패] {symbol} ({lang}): {enc_err}")
            return None

        # 완성된 MP4의 실제 컨테이너 재생 길이를 ffprobe로 측정하여 다국어 더빙 길이를 100% 일치시킴
        probed_mp4_dur = probe_audio_duration_sec(out_mp4, default_sec=total_sec)
        actual_mp4_dur = (
            float(probed_mp4_dur)
            if (probed_mp4_dur > 0.0 and abs(float(probed_mp4_dur) - float(total_sec)) <= 5.0)
            else float(total_sec)
        )
        if os.path.exists(recipe_path):
            try:
                with open(recipe_path, "r", encoding="utf-8") as rrf:
                    rec_upd = json.load(rrf)
                rec_upd["total_sec"] = round(actual_mp4_dur, 3)
                with open(recipe_path, "w", encoding="utf-8") as rwf:
                    json.dump(rec_upd, rwf, ensure_ascii=False, separators=(",", ":"))
            except Exception:
                pass

        if want_mla_zip and is_en and os.path.exists(recipe_path):
            try:
                from mla_audio_builder import (
                    _synthesize_lang_mixed_audio,
                    build_signal_youtube_meta_i18n,
                    write_youtube_meta_files,
                    write_multilang_srt_files,
                    build_mla_pack_zip_bytes,
                    format_audio_filename,
                    format_lang_sort_key,
                )
                from copy_master import (
                    YT_SUBTITLE_LOCALES,
                    build_signal_youtube_meta_dict,
                    build_youtube_meta_i18n_json_payload,
                    get_active_yt_localization_locales,
                    write_youtube_meta_i18n_json,
                    yt_bcp47_to_internal_key,
                )
                import youtube_uploader

                with open(recipe_path, "r", encoding="utf-8") as rjf:
                    rec_for_mla = json.load(rjf)
                mla_tmp = os.path.join(tmpdir, "mla_pack")
                os.makedirs(mla_tmp, exist_ok=True)
                mla_audio_files = {}
                gen_dub_audio = youtube_uploader.is_multilang_dub_audio_enabled()
                if gen_dub_audio and os.path.exists(bed_wav):
                    def _dub_v2_lang(canon_l):
                        out_mp3_l = os.path.join(mla_tmp, format_audio_filename(canon_l))
                        ok_m, _ = _synthesize_lang_mixed_audio(
                            narration_spec["segments"], bed_wav, actual_mp4_dur, out_mp3_l, canon_l
                        )
                        return canon_l, out_mp3_l, ok_m

                    with ThreadPoolExecutor(max_workers=2) as mla_ex:
                        for c_l, p_l, ok_m in mla_ex.map(_dub_v2_lang, SIGNAL_MLA_DUB_LANGS):
                            if ok_m and os.path.exists(p_l):
                                mla_audio_files[c_l] = p_l

                srt_langs = (
                    tuple(["en"] + [c for c in SIGNAL_MLA_DUB_LANGS if c != "en"])
                    if gen_dub_audio
                    else tuple(["en"] + [yt_bcp47_to_internal_key(c) for c in YT_SUBTITLE_LOCALES])
                )
                meta_langs = tuple(["en"] + [c for c in SIGNAL_MLA_DUB_LANGS if c != "en"])
                meta_dict = build_signal_youtube_meta_i18n(rec_for_mla, langs=meta_langs)
                meta_txt_p, _ = write_youtube_meta_files(meta_dict, mla_tmp)
                srt_files = write_multilang_srt_files(narration_spec["segments"], mla_tmp, langs=srt_langs)
                pack_obj = {
                    "symbol": symbol,
                    "base_coin": base,
                    "audio_files": mla_audio_files,
                    "srt_files": srt_files,
                    "meta_txt_path": meta_txt_p,
                }
                mla_zip_bytes, mla_zip_filename, mla_counts = build_mla_pack_zip_bytes(
                    pack_obj, zip_name=f"{base.lower()}_signal_mla_dub_srt_pack.zip"
                )
                mla_audio_langs = sorted(mla_audio_files.keys(), key=format_lang_sort_key)

                # 실시간 단편 포착 영상은 X·럼블·텔레그램 전용이며, YouTube 자동 업로드는 6시간 합본 배치에서만 수행한다.
                # (단, test_v2_media.yml의 격리 테스트 yt_direct_upload=True 시에만 단편 1편 직접 검증 허용)
                if yt_direct_upload and youtube_uploader.is_yt_auto_upload_enabled():
                    yt_mode = youtube_uploader.get_yt_locale_mode()
                    yt_active = get_active_yt_localization_locales(yt_mode)
                    yt_meta_all = build_signal_youtube_meta_dict(rec_for_mla, langs=["en"] + list(yt_active))
                    yt_thumb_p = os.path.join(mla_tmp, "thumb.png")
                    if thumb_bytes:
                        with open(yt_thumb_p, "wb") as ytf:
                            ytf.write(thumb_bytes)
                    else:
                        yt_thumb_p = ""
                    yt_srt_map = {}
                    for bcp_s in YT_SUBTITLE_LOCALES:
                        ik_s = yt_bcp47_to_internal_key(bcp_s)
                        if srt_files.get(ik_s) and os.path.exists(srt_files[ik_s]):
                            yt_srt_map[bcp_s] = srt_files[ik_s]
                    from datetime import timezone as _dt_tz
                    ts_utc_str = datetime.fromtimestamp(ts_tag, tz=_dt_tz.utc).strftime("%Y%m%dT%H%MZ")
                    yt_payload = build_youtube_meta_i18n_json_payload(
                        upload_key=f"{symbol}_{ts_utc_str}_signal",
                        symbol=symbol,
                        video_path=out_mp4,
                        thumbnail_path=yt_thumb_p,
                        meta_by_lang=yt_meta_all,
                        subtitle_paths_by_lang=yt_srt_map,
                        locale_mode=yt_mode,
                        category_id="27",
                    )
                    yt_json_p = write_youtube_meta_i18n_json(yt_payload, os.path.join(mla_tmp, "youtube_meta_i18n.json"))
                    yt_upload_result = youtube_uploader.upload_from_meta_json(yt_json_p, cleanup_temp_files=True)
            except Exception as mla_ex:
                print(f"[V2 다국어 자막·더빙/YT 경고] {symbol}: {cfg.sanitize_public_log(mla_ex)}")

    return {
        "video": video_bytes,
        "thumb_bytes": thumb_bytes,
        "intro_sec": intro_sec_eff,
        "lang": canon,
        "unified_platforms": ["x", "rumble", "youtube"] if is_en else [canon],
        "width": VIDEO_W_16X9,
        "height": VIDEO_H_16X9,
        "duration": round(actual_mp4_dur, 3),
        "measured_durs": {k: round(float(v), 3) for k, v in measured_durs.items()},
        "snapshot_path": snap_path,
        "recipe_path": recipe_path,
        "display_tps": display_tps,
        "res_effective": res_eff,
        "coin_meta": meta_slim,
        "icon_b64": icon_b64,
        "mla_zip_bytes": mla_zip_bytes,
        "mla_zip_filename": mla_zip_filename,
        "mla_counts": mla_counts,
        "mla_audio_langs": mla_audio_langs,
        "yt_upload_result": yt_upload_result,
    }


def _pick_latest_signal_item(symbol_arg=None):
    import state_manager

    state = state_manager.load_state()
    eps = list((state.get("signal_episodes") or {}).values()) + list((state.get("tracked") or {}).values())
    if symbol_arg:
        want = str(symbol_arg).upper().strip()
        if not want.endswith("USDT"):
            want += "USDT"
        matched = [e for e in eps if isinstance(e, dict) and str(e.get("symbol", "")).upper() == want]
        if matched:
            matched.sort(key=lambda x: int(to_float(x.get("created_at"), 0)), reverse=True)
            item = dict(matched[0])
            item["price"] = to_float(item.get("entry_price") or item.get("price"))
            return item
    valid = [e for e in eps if isinstance(e, dict) and to_float(e.get("entry_price") or e.get("price")) > 0]
    if valid:
        valid.sort(key=lambda x: int(to_float(x.get("created_at"), 0)), reverse=True)
        item = dict(valid[0])
        item["price"] = to_float(item.get("entry_price") or item.get("price"))
        return item
    return {
        "symbol": "BTCUSDT", "base_coin": "BTC", "track_type": "TRACK_A",
        "is_long_term": False, "price": 90000.0, "stop_price": 84600.0, "sl_pct": 6,
        "created_at": int(time.time()),
    }


def render_v2_signal_thumbnail_png(eff_res, out_res, out_png_path, rec_meta=None):
    """공용 영문 포착 썸네일(하트 황소봇) PNG 렌더링 — 이미 확보한 coin_meta·icon_b64 재사용."""
    try:
        from mla_audio_builder import (
            render_signal_thumbnail_html,
            render_thumbnail_png_from_html,
        )
        sym = str((eff_res or {}).get("symbol") or "").upper()
        base_lbl = str((eff_res or {}).get("base_coin") or sym.replace("USDT", "") or "SIG").upper()
        coin_meta = dict((out_res or {}).get("coin_meta") or (rec_meta or {}).get("coin_meta") or {})
        icon_b64 = (out_res or {}).get("icon_b64")
        if not icon_b64 and coin_meta.get("icon_url"):
            icon_b64 = download_coin_icon_b64(coin_meta.get("icon_url"))
        display_tps = (out_res or {}).get("display_tps") or (rec_meta or {}).get("display_tps") or []
        thumb_html = render_signal_thumbnail_html(
            sym,
            base_lbl,
            display_tps,
            coin_meta,
            icon_b64=icon_b64,
            lang="en",
        )
        os.makedirs(os.path.dirname(os.path.abspath(out_png_path)), exist_ok=True)
        return bool(render_thumbnail_png_from_html(thumb_html, out_png_path))
    except Exception as te:
        print(f"[V2 썸네일 경고] {te}")
        return False


def _dispatch_v2_signal_to_telegram(out, eff_res, base_lbl, lg="en", thumb_png="", rec_meta=None, notif_mod=None, is_test=False):
    """V2 포착영상 텔레그램 발송: 갤러리 저장용 썸네일 + X 버튼 영상 + Rumble·YouTube 통합 영문 복사(하단 8개국 버튼) + 다국어 ZIP."""
    import notifier as _notif_default

    ntf = notif_mod or _notif_default
    test_tag = "🧪 [테스트] " if is_test else ""
    thumb_bytes_send = b""
    if thumb_png and os.path.exists(thumb_png):
        with open(thumb_png, "rb") as tf:
            thumb_bytes_send = tf.read()
    elif out.get("thumb_bytes"):
        thumb_bytes_send = out["thumb_bytes"]
    if thumb_bytes_send:
        ntf.send_telegram_photo_with_caption(
            thumb_bytes_send,
            caption_text=f"{test_tag}🖼️ [${base_lbl} 공용 영문 포착 썸네일] X·럼블·유튜브 전 국가 공용 (하트 황소봇)",
        )
    tg_bundle = build_v2_telegram_signal_bundle(
        eff_res,
        duration_sec=out["duration"],
        snapshot_path=out["snapshot_path"],
        recipe_path=out["recipe_path"],
        display_tps=out.get("display_tps"),
        recipe_doc=rec_meta,
    )
    fn = f"{eff_res.get('symbol', 'SIG').lower()}_v2_{out.get('lang', lg)}.mp4"
    x_markup = build_x_intent_reply_markup(tg_bundle["x_post_en"], button_label="🚀 X(트위터)에 영문 원문 입력하기 (해시태그 ≤2)")
    vid_cap = f"{test_tag}{tg_bundle['video_caption_ko']}" if is_test else tg_bundle["video_caption_ko"]
    vid_res = ntf.send_telegram_video_with_caption(
        out["video"],
        caption_text=vid_cap,
        filename=fn,
        width=out["width"],
        height=out["height"],
        duration=int(round(out["duration"])),
        reply_markup=x_markup,
    )
    vid_ok = True if vid_res is None else bool(vid_res)
    # X는 영상 하단 인라인 버튼으로만 제공, Rumble·YouTube 공용 영문 복사 문구는 유지하되
    # YouTube API 자동 업로드 전환에 따라 텔레그램 하단 8개국·스튜디오 버튼과 .zip 발송은 제거(지메일 백업만 유지).
    ntf.send_telegram_single(
        tg_bundle["unified_guide_ko_html"],
        parse_mode="HTML",
    )
    mla_zip = out.get("mla_zip_bytes")
    if mla_zip:
        counts = out.get("mla_counts") or {}
        langs_list = out.get("mla_audio_langs") or []
        zname = out.get("mla_zip_filename") or f"{str(base_lbl).lower()}_signal_mla_dub_srt_pack.zip"
        send_mail = getattr(ntf, "send_email_mla_pack", None) or getattr(_notif_default, "send_email_mla_pack", None)
        ext_url = getattr(_notif_default, "extract_copy_page_url", None)
        if callable(send_mail):
            copy_url = ext_url(tg_bundle.get("multilang_reply_markup")) if callable(ext_url) else ""
            send_mail(
                label=f"${base_lbl} 포착영상",
                copy_page_url=copy_url,
                zip_bytes=mla_zip,
                zip_filename=zname,
                counts=counts,
                audio_langs=langs_list,
                is_test=is_test,
            )
    tg_bundle["_video_sent"] = vid_ok
    return tg_bundle


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="B.C.S 16:9 Signal Video v2 Unified Master Generator")
    parser.add_argument("--test", action="store_true", help="Latest state signal test render & Korean Telegram admin send")
    parser.add_argument("--lang", default="en", choices=["en", "ko_jp", "kr_jp", "ko", "ja", "de", "zh_tw", "es", "ar", "fr", "ru", "pt_br", "both"])
    parser.add_argument("--symbol", default="", help="Optional target symbol")
    args = parser.parse_args()

    target_res = _pick_latest_signal_item(args.symbol or None)
    # X·Rumble·YouTube 공용 영문차트 1개만 기본 제작 (--lang en), 특수 확인 시에만 다중 선택
    langs = ["en", "ko_jp"] if args.lang == "both" else [args.lang]

    direct_yt_test = str(os.getenv("YT_DIRECT_TEST_UPLOAD", "false") or "").strip().lower() == "true"
    for lg in langs:
        out = generate_signal_chart_video_bytes_v2(
            target_res,
            lang=lg,
            allow_synthetic_candles=True,
            save_flame_preview=True,
            yt_direct_upload=direct_yt_test,
        )
        if not out:
            print(f"[CLI V2] failed for {lg}")
            sys.exit(1)
        eff_res = out.get("res_effective") or target_res
        base_lbl = str(eff_res.get("base_coin") or eff_res.get("symbol") or "SIG").upper().replace("USDT", "")
        rec_meta = {}
        if out.get("recipe_path") and os.path.exists(out["recipe_path"]):
            with open(out["recipe_path"], "r", encoding="utf-8") as rf:
                rec_meta = json.load(rf)
        os.makedirs(SNAPSHOTS_DIR, exist_ok=True)
        cand_thumb = os.path.join(SNAPSHOTS_DIR, f"{eff_res.get('symbol', 'SIG').lower()}_thumb_en.png")
        if out.get("thumb_bytes"):
            with open(cand_thumb, "wb") as tf_out:
                tf_out.write(out["thumb_bytes"])
            thumb_png = cand_thumb
        else:
            thumb_png = cand_thumb if render_v2_signal_thumbnail_png(eff_res, out, cand_thumb, rec_meta=rec_meta) else ""
        tg_bundle = _dispatch_v2_signal_to_telegram(
            out, eff_res, base_lbl, lg=lg, thumb_png=thumb_png, rec_meta=rec_meta, is_test=bool(args.test)
        )
        print(tg_bundle["video_caption_ko"])
