import os
import sys
import html
import time
import json
import shutil
import tempfile
import threading
import subprocess
from pathlib import Path
from datetime import datetime, timezone
import numpy as np
import pandas as pd

from config import (
    FIXED_SL_PCT,
    LONGTERM_SL_PCT,
    KST,
    to_float,
)
from video_assets_3d import (
    WATERMARK_HANDLE,
    JP_TTS_VOICE,
    JP_TTS_RATE,
    EN_TTS_VOICE,
    EN_TTS_RATE,
    CHART_CSS_W,
    CHART_CSS_H,
    TOPBAR_H,
    CHART_BOX_H,
    BOTTOM_PANEL_H,
    FOOTER_H,
    VIDEO_W,
    VIDEO_H,
    IN_FPS,
    OUT_FPS,
    MAX_VIDEO_SEC,
    generate_sfx_pack,
    probe_audio_duration_sec,
    synth_voice_segment,
    encode_hd_mp4_with_sfx,
    build_coin_real_agent_nodes,
    build_bull_bot_html,
    get_bull_3d_js,
    AI_INTRO_CSS,
    build_ai_intro_html,
    get_ai_intro_js,
)
from post_templates import (
    SCHEME,
    VIDEO_FOOTER_NFA_KR,
    VIDEO_FOOTER_NFA_EN,
    clean_url,
    fmt_price,
    _safe_tp_triplet,
    build_x_hook_triplet,
    _unified_opening_spec,
    _unified_hook_spec,
    _unified_follow_spec,
    _rumble_en_channel_cta_spec,
)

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
    """로컬 LightweightCharts JS 번들 우선 로드 + unpkg/jsdelivr 이중 CDN 폴백"""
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
    """Playwright Chromium 런타임 준비 확인 (멀티스레드 직렬 가드)"""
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


# =============================================================================
# 1. 공용 캔들 데이터 수집 및 리샘플링 유틸리티 (포착 영상 · 리플레이 · 정적 PNG 공용)
# =============================================================================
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
    """포착 차트(정적 PNG / 포착 영상 공용) 120봉 + MA5/9/20 로더"""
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


# =============================================================================
# 2. 포착 차트 영상 나레이션 (X 한/일 · Rumble 영문 · '포착된 전략사유' 통일)
# =============================================================================
def _build_signal_video_narration(res, tp1_p, tp2_p, tp3_p, p1, p2, p3, tmpdir, lang="kr_jp"):
    base = str(res.get("base_coin") or res.get("base") or str(res.get("symbol", "")).replace("USDT", "")).upper()
    hook_ko = str(res.get("x_hook_ko") or "").strip()
    hook_jp = str(res.get("x_hook_jp") or "").strip()
    hook_en = str(res.get("x_hook_en") or "").strip()
    if not hook_ko or not hook_jp or not hook_en:
        t_ko, t_jp, t_en = build_x_hook_triplet(res)
        hook_ko = hook_ko or t_ko
        hook_jp = hook_jp or t_jp
        hook_en = hook_en or t_en

    t1_s, t2_s, t3_s = fmt_price(tp1_p), fmt_price(tp2_p), fmt_price(tp3_p)
    t1_num, t2_num, t3_num = t1_s.replace(",", ""), t2_s.replace(",", ""), t3_s.replace(",", "")

    if lang == "en":
        voice, rate, gtts_lang = EN_TTS_VOICE, EN_TTS_RATE, "en"
        raw_specs = [
            _unified_opening_spec("en", step_str="1 / 6"),
            _unified_hook_spec(base, is_profit=False, lang="en", step_str="2 / 6"),
            {
                "step": "3 / 6", "tag": "TARGETS",
                "l1": f'1st Res "${t1_s}" · 2nd Res "${t2_s}"',
                "l2": f'3rd Resistance "${t3_s}" Reference',
                "sub": "",
                "tts_text": f"Reference resistance levels are {t1_num} dollars, {t2_num} dollars, and {t3_num} dollars.",
            },
            _unified_follow_spec("en", step_str="4 / 6"),
            _rumble_en_channel_cta_spec(step_str="5 / 6"),
            {
                "step": "6 / 6", "tag": "REASON",
                "l1": f'${base} detected on "{hook_en}"',
                "l2": "Detected on the scanner for the strategy reason above 🎯",
                "sub": "",
                "tts_text": f"Here is the strategy reason above. {base} was detected on the scanner based on {hook_en}.",
            },
        ]
    else:
        voice, rate, gtts_lang = JP_TTS_VOICE, JP_TTS_RATE, "ja"
        raw_specs = [
            _unified_opening_spec("kr_jp", step_str="1 / 5"),
            _unified_hook_spec(base, is_profit=False, lang="kr_jp", step_str="2 / 5"),
            {
                "step": "3 / 5", "tag": "TARGETS",
                "l1": f'1차 저항 "${t1_s}" · 2차 저항 "${t2_s}"',
                "l2": f'3차 저항 "${t3_s}" 기준선',
                "sub": f"参考抵抗帯：1次 ${t1_s} · 2次 ${t2_s} · 3次 ${t3_s}",
                "tts_text": f"参考抵抗ラインは、1次、{t1_num}ドル。2次、{t2_num}ドル。3次、{t3_num}ドルです。",
            },
            _unified_follow_spec("kr_jp", step_str="4 / 5"),
            {
                "step": "5 / 5", "tag": "REASON",
                "l1": f'${base} 종목은 "{hook_ko}"',
                "l2": "위 전략사유로 검색기에 감지되었습니다 🎯",
                "sub": f"【検出戦略理由】{base}：{hook_jp}",
                "tts_text": f"上記の戦略理由により、{base}がスキャナーに検出されました。",
            },
        ]

    durs, paths = [], []
    tts_ok, tts_err = True, ""
    for idx, sp in enumerate(raw_specs):
        mp3_p = os.path.join(tmpdir, f"sig_tts_{lang}_{idx}.mp3")
        ok, err = synth_voice_segment(sp["tts_text"], mp3_p, voice=voice, rate=rate, gtts_lang=gtts_lang)
        if not ok:
            tts_ok, tts_err = False, err
            break
        durs.append(probe_audio_duration_sec(mp3_p, default_sec=3.5))
        paths.append(mp3_p)

    if not tts_ok or len(durs) != len(raw_specs):
        durs = [2.0, 3.8, 5.4, 2.6, 2.8, 4.8] if lang == "en" else [2.0, 3.8, 5.4, 2.6, 4.8]
        paths = [""] * len(raw_specs)

    candle_start_sec = 2.0
    s0 = 0.35
    e0 = s0 + durs[0]

    s1 = max(e0 + 0.35, 2.25)
    e1 = s1 + durs[1]

    arrow_start_sec = max(e1 + 0.45, 9.20)
    post_ai_resume_sec = 1.05
    s2 = arrow_start_sec
    e2 = s2 + durs[2]
    arrow_end_sec = max(e2 + 0.25, arrow_start_sec + 5.20)

    s3 = max(e2 + 0.45, arrow_end_sec - 0.10)
    e3 = s3 + durs[3]

    starts = [s0, s1, s2, s3]
    ends = [e0, e1, e2, e3]
    cursor = e3
    for i in range(4, len(raw_specs)):
        si = cursor + 0.45
        ei = si + durs[i]
        starts.append(si)
        ends.append(ei)
        cursor = ei

    final_total_sec = max(22.0, cursor + 0.85)
    if final_total_sec > MAX_VIDEO_SEC:
        gap = 0.25
        s1 = max(e0 + gap, 2.15)
        e1 = s1 + durs[1]
        arrow_start_sec = max(e1 + gap, 7.60)
        post_ai_resume_sec = 0.85
        s2 = arrow_start_sec
        e2 = s2 + durs[2]
        arrow_end_sec = max(e2 + 0.20, arrow_start_sec + 4.40)
        s3 = max(e2 + gap, arrow_end_sec - 0.10)
        e3 = s3 + durs[3]
        starts, ends, cursor = [s0, s1, s2, s3], [e0, e1, e2, e3], e3
        for i in range(4, len(raw_specs)):
            si = cursor + gap
            ei = si + durs[i]
            starts.append(si)
            ends.append(ei)
            cursor = ei
        final_total_sec = max(cursor + 0.70, min(MAX_VIDEO_SEC, cursor + 0.85))

    # 감지 포착(DETECT) 직전: AI 2초 동안 차트 일시정지 → 블러 퇴장 직후 차트 재개 → 포착 완료(arrowStart)
    ai_end_sec = max(candle_start_sec + 2.0, arrow_start_sec - post_ai_resume_sec)
    ai_start_sec = max(candle_start_sec + 0.5, ai_end_sec - 2.0)

    segments = []
    for i, sp in enumerate(raw_specs):
        segments.append({
            "step": sp["step"], "tag": sp["tag"],
            "l1": sp["l1"], "l2": sp["l2"], "sub": sp["sub"],
            "audio_path": paths[i], "audio_start": round(starts[i], 3),
            "audio_dur": round(durs[i], 3), "audio_end": round(ends[i], 3),
            "sub_start": round(0.0 if i == 0 else starts[i] - 0.12, 3),
            "sub_end": round(final_total_sec if i == len(raw_specs) - 1 else starts[i + 1] - 0.12, 3),
        })

    return {
        "segments": segments,
        "candle_start_sec": round(candle_start_sec, 3),
        "ai_start_sec": round(ai_start_sec, 3),
        "ai_end_sec": round(ai_end_sec, 3),
        "arrow_start_sec": round(arrow_start_sec, 3),
        "arrow_end_sec": round(arrow_end_sec, 3),
        "reason_start_sec": round(starts[-1], 3),
        "total_sec": round(final_total_sec, 3),
        "tts_ok": tts_ok,
        "tts_err": tts_err,
    }


# =============================================================================
# 3. 실전 <포착알림차트영상> 렌더러
#    - 저항선 금액은 우측 금액칸에만 1회 표기 (차트 배지는 '1차/2차/3차 저항'만 표기)
#    - 상단 안내박스(.phase-pill) 좌측(MA 범례 바로 아래) 배치
#    - 3차 저항선 노란색(#ffd166) 복원 · 로열 블루 측정 박스 3차 저항 우측 나란히 배치
# =============================================================================
def generate_signal_chart_video_bytes(res, lang="kr_jp"):
    _set_signal_video_error("")
    is_en = (str(lang).lower() == "en")

    if not shutil.which("ffmpeg"):
        _set_signal_video_error("ffmpeg 미설치")
        return None
    if not _ensure_playwright():
        _set_signal_video_error("Playwright 준비 실패")
        return None

    symbol = str(res.get("symbol", "")).upper().strip()
    base = str(res.get("base_coin") or res.get("base") or symbol.replace("USDT", "")).upper()
    orig_entry = to_float(res.get("price"))
    if not symbol or orig_entry <= 0:
        _set_signal_video_error(f"유효하지 않은 포착 심볼/가격({symbol}, {orig_entry})")
        return None

    track_type = str(res.get("track_type", "TRACK_A"))
    is_long = bool(res.get("is_long_term") or track_type == "TRACK_D")
    sub_s = str(res.get("sub_strategy", "")).upper()
    score = int(to_float(res.get("score"), 88))

    df, chart_tf = _load_signal_chart_df(symbol, is_long)
    if df.empty or len(df) < 20:
        _set_signal_video_error(f"{symbol} 포착 차트 캔들 데이터 부족")
        return None

    latest_row = df.iloc[-1]
    price = to_float(latest_row["close"], orig_entry)
    if price <= 0:
        price = orig_entry
    ratio_adj = price / orig_entry if orig_entry > 0 else 1.0
    sl_pct = int(round(to_float(res.get("sl_pct"), LONGTERM_SL_PCT if is_long else FIXED_SL_PCT)))
    sl_p = to_float(res.get("stop_price"), orig_entry * (1.0 - sl_pct / 100.0)) * ratio_adj
    tps_safe, tp_pcts_safe, _ = _safe_tp_triplet(res.get("tps"), res.get("tp_pcts"), orig_entry)
    tp1_p, tp2_p, tp3_p = tps_safe[0] * ratio_adj, tps_safe[1] * ratio_adj, tps_safe[2] * ratio_adj
    p1, p2, p3 = tp_pcts_safe[0], tp_pcts_safe[1], tp_pcts_safe[2]

    candle_min_low, candle_max_high = to_float(df["low"].min(), price * 0.97), to_float(df["high"].max(), price * 1.02)
    low_piv, high_piv = min(candle_min_low, price * 0.988), max(candle_max_high, price * 1.010)
    if high_piv <= low_piv:
        low_piv, high_piv = price * 0.985, price * 1.015

    core_span = max(high_piv - low_piv, price * 0.018)
    up_comp = float(np.clip((core_span * 0.44) / max(tp3_p - high_piv, price * 0.02), 0.05, 1.0)) if tp3_p > high_piv else 1.0
    down_comp = float(np.clip((core_span * 0.14) / max(low_piv - sl_p, price * 0.008), 0.06, 1.0)) if sl_p < low_piv else 1.0

    def _fwd(val):
        v = to_float(val, price)
        return (high_piv + (v - high_piv) * up_comp) if v > high_piv else ((low_piv - (low_piv - v) * down_comp) if v < low_piv else v)

    tz_use = timezone.utc if is_en else KST
    tz_offset_sec = 0 if is_en else (9 * 3600)
    tz_suffix = "UTC" if is_en else "KST"

    candles_js, vol_js, ma5_js, ma9_js, ma20_js, time_strs = [], [], [], [], [], []
    tf_str = str(chart_tf).upper().strip()
    step_sec = {"720": 43200, "240": 14400, "60": 3600, "15": 900}.get(tf_str, 43200 if is_long else 3600)

    last_ts_sec = -1
    for _, row in df.iterrows():
        ts_ms = to_float(row["timestamp"])
        ts_sec = int(ts_ms // 1000) + tz_offset_sec
        if ts_sec <= last_ts_sec:
            ts_sec = last_ts_sec + step_sec
        last_ts_sec = ts_sec
        o_v, h_v, l_v, c_v, v_v = to_float(row["open"]), to_float(row["high"]), to_float(row["low"]), to_float(row["close"]), to_float(row["volume"])
        candles_js.append({"time": ts_sec, "open": _fwd(o_v), "high": _fwd(h_v), "low": _fwd(l_v), "close": _fwd(c_v)})
        vol_js.append({"time": ts_sec, "value": v_v, "color": "rgba(38,166,154,0.38)" if c_v >= o_v else "rgba(239,83,80,0.38)"})
        ma5_js.append({"time": ts_sec, "value": _fwd(row["ma5"])} if pd.notna(row.get("ma5")) else None)
        ma9_js.append({"time": ts_sec, "value": _fwd(row["ma9"])} if pd.notna(row.get("ma9")) else None)
        ma20_js.append({"time": ts_sec, "value": _fwd(row["ma20"])} if pd.notna(row.get("ma20")) else None)
        time_strs.append(datetime.fromtimestamp(ts_ms / 1000.0, tz=tz_use).strftime(f"%Y-%m-%d %H:%M {tz_suffix}"))

    ws_tail = [{"time": candles_js[-1]["time"] + (i * step_sec)} for i in range(1, 31)]
    entry_idx = len(candles_js) - 1
    replay_start_idx = min(max(0, entry_idx - 2), max(12, int(len(candles_js) * 0.28)))

    y_bot_bound = min(_fwd(sl_p), _fwd(candle_min_low)) - core_span * 0.06
    y_top_bound = max(_fwd(tp3_p), _fwd(candle_max_high)) + core_span * 0.14
    tf_name = {"720": "12H", "240": "4H", "60": "1H", "15": "15m"}.get(tf_str, "12H" if is_long else "1H")
    tf_label = f"{tf_name} · LONG-TERM" if is_long else f"{tf_name} · BYBIT"
    track_badge = {
        "TRACK_A": "TRACK A · TTM Squeeze", "TRACK_B": "TRACK B · 24H Breakout",
        "TRACK_C": "TRACK C · Deep Pullback",
        "TRACK_D": "LONG-TERM · Track D6 Spring" if ("D6" in sub_s or "스프링" in sub_s) else "LONG-TERM · Track D Macro",
        "TRACK_E": "TRACK E · SFP Reversal", "TRACK_F": "TRACK F · BTC RS Leader",
        "TRACK_G": "TRACK G · Short Squeeze", "TRACK_H": "TRACK H · Top5 DNA",
    }.get(track_type, track_type)

    decimals = 6 if price < 0.01 else (5 if price < 1 else (4 if price < 10 else (3 if price < 1000 else 2)))
    ai_nodes = build_coin_real_agent_nodes(res, is_profit=False, tp3_pct=p3, sl_pct=sl_pct)

    diff_tp3 = max(0.0, tp3_p - price)
    measure_text = f"{fmt_price(diff_tp3)} (+{p3:g}%)"

    # 저항선 금액은 우측 금액칸에만 1회 표기 → 차트 배지는 단계명만 간결 표시
    tag1_txt = "1st Res" if is_en else "1차 저항"
    tag2_txt = "2nd Res" if is_en else "2차 저항"
    tag3_txt = "3rd Res" if is_en else "3차 저항"

    ui_footer = VIDEO_FOOTER_NFA_EN if is_en else VIDEO_FOOTER_NFA_KR
    ui_init_step = "1 / 6" if is_en else "1 / 5"
    ui_phases = {
        "thumb": "📊 Detected → 1st · 2nd · 3rd Resistance" if is_en else "📊 감지가격 → 1차 · 2차 · 3차 저항구간",
        "scan": "📈 Scanning in real time..." if is_en else "📈 실시간 스캔중...",
        "entry": "🟢 Strategy Condition Detected & Captured!" if is_en else "🟢 전략 조건 감지 포착 완료!",
        "tp1": "📊 1st Resistance Level (Output)" if is_en else "📊 1차 저항선 구간(결과값)",
        "tp2": "📊 2nd Resistance Level (Output)" if is_en else "📊 2차 저항선 구간(결과값)",
        "tp3": "📊 3rd Resistance Level (Output)" if is_en else "📊 3차 저항선 구간(결과값)",
        "reason": f"🔍 Detected Strategy Reason! · {WATERMARK_HANDLE}" if is_en else f"🔍 포착된 전략사유 공개! · {WATERMARK_HANDLE}",
        "outro": f"🔔 Follow + Notifications · {WATERMARK_HANDLE}" if is_en else f"🔔 팔로우 + 알림설정 · {WATERMARK_HANDLE}",
    }
    line_titles = {
        "tp3": "",
        "tp2": "",
        "tp1": "",
        "sl": "Invalidation" if is_en else "전략무효화",
    }

    js_errors = []
    try:
        from playwright.sync_api import sync_playwright
        with tempfile.TemporaryDirectory() as tmpdir:
            sfx = generate_sfx_pack(tmpdir)
            plan = _build_signal_video_narration(res, tp1_p, tp2_p, tp3_p, p1, p2, p3, tmpdir, lang=lang)
            segments = plan["segments"]
            total_sec = plan["total_sec"]
            candle_start_sec = plan["candle_start_sec"]
            ai_start_sec = plan["ai_start_sec"]
            ai_end_sec = plan["ai_end_sec"]
            arrow_start_sec = plan["arrow_start_sec"]
            arrow_end_sec = plan["arrow_end_sec"]
            reason_start_sec = plan["reason_start_sec"]
            tts_ok = plan["tts_ok"]

            total_frames = max(240, int(round(total_sec * IN_FPS)))
            tts_tracks = [(seg["audio_path"], seg["audio_start"], 1.22) for seg in segments if seg.get("audio_path")] if tts_ok else []
            tp_span = max(0.5, arrow_end_sec - arrow_start_sec)
            sfx_tracks = [
                (sfx["whoosh"], ai_start_sec, 0.28),
                (sfx["tick"], ai_start_sec + 0.35, 0.22),
                (sfx["tick"], ai_start_sec + 0.85, 0.20),
                (sfx["lock"], ai_start_sec + 1.15, 0.32),
                (sfx["tp1"], arrow_start_sec + tp_span * 0.28, 0.28),
                (sfx["tp2"], arrow_start_sec + tp_span * 0.62, 0.28),
                (sfx["tp3"], arrow_start_sec + tp_span * 0.94, 0.34),
                (sfx["lock"], reason_start_sec, 0.24),
            ]

            sub_meta_js = [
                {
                    "step": s["step"], "tag": s["tag"], "l1": s["l1"], "l2": s["l2"], "sub": s["sub"],
                    "a0": s["audio_start"], "a1": s["audio_end"], "s0": s["sub_start"], "s1": s["sub_end"],
                }
                for s in segments
            ]

            cfg_obj = {
                "candles": candles_js, "vols": vol_js, "ma5": ma5_js, "ma9": ma9_js, "ma20": ma20_js,
                "tAll": time_strs, "wsTail": ws_tail,
                "entryIdx": entry_idx, "startIdx": replay_start_idx,
                "lowPiv": low_piv, "highPiv": high_piv, "upComp": up_comp, "downComp": down_comp, "decimals": decimals,
                "yBot": y_bot_bound, "yTop": y_top_bound,
                "entryY": _fwd(price), "tp1Y": _fwd(tp1_p), "tp2Y": _fwd(tp2_p), "tp3Y": _fwd(tp3_p), "slY": _fwd(sl_p),
                "p1": p1, "p2": p2, "p3": p3, "slPct": sl_pct,
                "inFps": IN_FPS, "totalFrames": total_frames,
                "candleStart": candle_start_sec, "aiStart": ai_start_sec, "aiEnd": ai_end_sec,
                "arrowStart": arrow_start_sec, "arrowEnd": arrow_end_sec,
                "segs": sub_meta_js, "uiP": ui_phases, "lineT": line_titles, "aiNodes": ai_nodes,
            }

            intro_html = build_ai_intro_html(
                f"${base}USDT.P",
                f"SIGNAL LOCK-ON · {score} PTS",
                is_profit=False,
                footer_stat=f"⚡ DETECTED ${fmt_price(price)} · INVALIDATION · 3RD RES · 10 AGENTS VERIFIED",
            )
            wave_bars = "".join('<div class="wbar"></div>' for _ in range(14))
            sub_jp_display = "none" if is_en else "block"
            zone_legend_lbl = "■ RES / INVALIDATION" if is_en else "■ 저항 · 전략무효화 구간"

            html_tpl = """<!DOCTYPE html><html><head><meta charset="utf-8">__LW_JS__
<style>
*{box-sizing:border-box;margin:0;padding:0;-webkit-font-smoothing:antialiased}
body{background:#0b101d;font-family:'Noto Sans CJK KR','Noto Sans KR','Noto Sans CJK JP','Segoe UI',-apple-system,Roboto,sans-serif;color:#d1d4dc;width:960px;height:1280px;overflow:hidden}
.tv-wrap{width:960px;height:1280px;background:#0b101d;display:flex;flex-direction:column}
/* 상단 종목명 헤더 (84px) */
.tv-topbar{height:__TOP_H__px;background:#141b2c;border-bottom:1px solid #24304a;display:flex;flex-direction:column;justify-content:center;gap:4px;padding:6px 18px}
.tb-row{display:flex;align-items:center;justify-content:space-between}
.tv-left,.tv-right{display:flex;align-items:center;gap:8px}
.tv-symbol{font-size:23px;font-weight:900;color:#fff;letter-spacing:0.2px}
.tv-tf-badge{background:#233150;color:#e0e7f1;font-size:12px;font-weight:800;padding:3px 8px;border-radius:5px}
.tv-score-pill{background:linear-gradient(90deg,#2563eb,#00b4d8);color:#fff;font-size:12px;font-weight:800;padding:3px 10px;border-radius:6px}
.tv-handle-pill{background:rgba(255,255,255,0.08);border:1px solid #3d4862;color:#f0f6ff;font-size:12px;font-weight:800;padding:3px 9px;border-radius:6px}
.tv-ohlc{display:flex;gap:10px;font-size:12.5px;font-weight:700;color:#94a3b8}
.tv-val-up{color:#26a69a}.tv-val-dn{color:#ef5350}
/* 메인 차트 박스 (820px) */
#chart-box{position:relative;width:960px;height:__CHART_H__px;overflow:hidden;border:4px solid transparent}
.tv-ma-legend{position:absolute;top:10px;left:14px;z-index:20;display:flex;flex-wrap:wrap;gap:12px;font-size:12px;font-weight:700;background:rgba(11,16,29,0.88);padding:5px 11px;border-radius:6px;border:1px solid #24304a}
/* 반투명 그린/레드 존 (상단 노란 3차 저항선 시인성 확보 위해 border-top 제거) */
#zone-overlay{position:absolute;inset:0;pointer-events:none;z-index:12;overflow:hidden}
.tv-zone-green{position:absolute;background:linear-gradient(180deg,rgba(16,185,129,0.22) 0%,rgba(16,185,129,0.10) 100%);border-bottom:1px solid rgba(52,211,153,0.45)}
.tv-zone-red{position:absolute;background:linear-gradient(180deg,rgba(239,68,68,0.12) 0%,rgba(239,68,68,0.24) 100%);border-bottom:1.5px solid rgba(248,113,113,0.65)}
#arrow-overlay{position:absolute;inset:0;pointer-events:none;z-index:26;opacity:0}
#tp-svg{position:absolute;inset:0;width:960px;height:__CHART_H__px;overflow:visible}
.tp-tag{position:absolute;border-radius:8px;padding:6px 12px;font-size:14px;font-weight:900;color:#0b111e;white-space:nowrap;box-shadow:0 6px 18px rgba(0,0,0,0.55);opacity:0;transform:translate(-50%,-100%)}
.tp-tag-1{background:#4cc9f0;border:1.5px solid #fff}.tp-tag-2{background:#06d6a0;border:1.5px solid #fff}.tp-tag-3{background:#ffd166;border:1.5px solid #fff;font-size:14.5px;transform:translate(0,-100%)}
/* 3차 저항 좌측 나란히 배치되는 상승범위 동일 그린(#10b981) 가격폭 측정 박스 */
.tv-measure-box{position:absolute;background:rgba(16,185,129,0.92);border:1.5px solid #34d399;color:#ffffff;border-radius:8px;padding:6px 12px;font-size:14px;font-weight:900;white-space:nowrap;text-shadow:0 1px 2px rgba(0,0,0,0.45);box-shadow:0 6px 18px rgba(16,185,129,0.42);transform:translate(0,-100%);opacity:0}
/* 상단 안내박스: 좌측 MA 범례 바로 아래 배치 (우측 저항·블루박스 충돌 원천 차단) */
.phase-pill{position:absolute;top:48px;left:14px;z-index:28;background:rgba(12,18,32,0.90);border:1.8px solid #00e5ff;color:#eef6ff;font-size:14.5px;font-weight:900;padding:6px 15px;border-radius:999px;box-shadow:0 8px 22px rgba(0,0,0,0.50);white-space:nowrap}
/* 하단 대형 황소 + 우측 자막 (344px) */
#bottom-panel{height:__BOT_H__px;width:960px;background:linear-gradient(180deg,#101728 0%,#080c16 100%);border-top:2px solid #24324f;padding:10px 18px 10px 10px;display:flex;align-items:center;gap:14px}
.bot-wrap{display:flex;flex-direction:column;align-items:center;justify-content:center;width:278px;height:100%;flex-shrink:0}
.bot-tag{margin-top:-10px;font-size:12.5px;font-weight:900;color:#00e5ff;background:rgba(6,12,24,0.92);border:1.4px solid rgba(0,229,255,0.60);padding:3px 14px;border-radius:999px;letter-spacing:0.6px;position:relative;z-index:2}
.sub-col{flex:1;height:100%;display:flex;flex-direction:column;justify-content:center;gap:8px;padding-left:6px}
.sub-top-bar{display:flex;align-items:center;justify-content:space-between;padding:0 4px}
.sub-step{background:rgba(255,255,255,0.08);border:1px solid #3a4664;color:#cbd5e1;font-size:13px;font-weight:800;padding:4px 12px;border-radius:999px}
.wave-wrap{display:flex;align-items:center;gap:4px;height:26px;padding:4px 12px;background:rgba(0,229,255,0.08);border:1px solid rgba(0,229,255,0.38);border-radius:999px}
.wbar{width:4px;height:6px;border-radius:3px;background:linear-gradient(180deg,#00e5ff,#00e676)}
.sub-box{flex:1;background:rgba(20,28,46,0.96);border:2px solid rgba(76,201,240,0.48);border-radius:18px;padding:18px 20px;text-align:center;box-shadow:0 10px 26px rgba(0,0,0,0.45);display:flex;flex-direction:column;gap:10px;justify-content:center}
.sub-l1{font-size:23px;font-weight:900;color:#fff;line-height:1.35;word-break:keep-all;text-shadow:0 2px 6px rgba(0,0,0,0.55)}
.sub-l2{font-size:21px;font-weight:900;color:#ffd166;line-height:1.32;word-break:keep-all;text-shadow:0 2px 6px rgba(0,0,0,0.55)}
.sub-jp{display:__SUB_JP_DISP__;font-size:15px;font-weight:700;color:#93c5fd;line-height:1.34;border-top:1px solid rgba(255,255,255,0.10);padding-top:8px;word-break:keep-all}
.tv-footer{height:__FOOT_H__px;background:#070a12;border-top:1px solid #1c2436;display:flex;align-items:center;justify-content:space-between;padding:0 18px;font-size:11.5px;color:#8e94a4;font-weight:600}
.prog-wrap{width:150px;height:5px;background:#1e2638;border-radius:3px;overflow:hidden}.prog-fill{height:100%;width:0%;background:linear-gradient(90deg,#2563eb,#00e676)}
__AI_INTRO_CSS__
</style></head><body><div class="tv-wrap">
  <div class="tv-topbar">
    <div class="tb-row"><div class="tv-left"><span class="tv-symbol">__SYM__</span><span class="tv-tf-badge">__TFLBL__</span></div><div class="tv-right"><span class="tv-score-pill">__TRK_BADGE__</span><span class="tv-handle-pill">__HANDLE__</span></div></div>
    <div class="tb-row"><div class="tv-ohlc"><span>O <span id="oh-o" class="tv-val-up">-</span></span><span>H <span id="oh-h" class="tv-val-up">-</span></span><span>L <span id="oh-l" class="tv-val-up">-</span></span><span>C <span id="oh-c" class="tv-val-up">-</span></span></div><span id="top-time" style="font-size:12px;font-weight:700;color:#b2b5be">-</span></div>
  </div>
  <div id="chart-box">
    <div class="tv-ma-legend" id="ma-legend"><span style="color:#00e5ff">● MA(5) <span id="lg-m5">-</span></span><span style="color:#ffd166">● MA(9) <span id="lg-m9">-</span></span><span style="color:#2962ff">● MA(20) <span id="lg-m20">-</span></span><span style="color:#ef5350">__ZONE_LBL__</span></div>
    <div id="zone-overlay"></div>
    <div class="phase-pill" id="phase-pill">__INIT_PHASE__</div>
    <div id="arrow-overlay">
      <svg id="tp-svg" viewBox="0 0 960 __CHART_H__">
        <defs>
          <linearGradient id="tp-grad" x1="0%" y1="100%" x2="100%" y2="0%"><stop offset="0%" stop-color="#00e676"/><stop offset="45%" stop-color="#4cc9f0"/><stop offset="100%" stop-color="#ffd166"/></linearGradient>
          <filter id="tp-glow" x="-25%" y="-25%" width="150%" height="150%"><feDropShadow dx="0" dy="0" stdDeviation="4.5" flood-color="#4cc9f0" flood-opacity="0.75"/></filter>
        </defs>
        <path id="tp-path-1" d="" fill="none" stroke="url(#tp-grad)" stroke-width="5.2" stroke-linecap="round" filter="url(#tp-glow)"/>
        <path id="tp-path-2" d="" fill="none" stroke="url(#tp-grad)" stroke-width="5.2" stroke-linecap="round" filter="url(#tp-glow)"/>
        <path id="tp-path-3" d="" fill="none" stroke="url(#tp-grad)" stroke-width="5.4" stroke-linecap="round" filter="url(#tp-glow)"/>
        <circle id="pt-entry" cx="0" cy="0" r="7" fill="#00e676" stroke="#fff" stroke-width="2.4"/>
        <circle id="pt-tp1" cx="0" cy="0" r="6.5" fill="#4cc9f0" stroke="#fff" stroke-width="2.2" opacity="0"/>
        <circle id="pt-tp2" cx="0" cy="0" r="6.5" fill="#06d6a0" stroke="#fff" stroke-width="2.2" opacity="0"/>
        <circle id="pt-tp3" cx="0" cy="0" r="7.5" fill="#ffd166" stroke="#fff" stroke-width="2.4" opacity="0"/>
        <polygon id="tp-head" points="0,0 -20,-10 -14,0 -20,10" fill="#ffd166" stroke="#fff" stroke-width="1.2"/>
      </svg>
      <div id="tag-tp1" class="tp-tag tp-tag-1">__TAG1_TXT__</div>
      <div id="tag-tp2" class="tp-tag tp-tag-2">__TAG2_TXT__</div>
      <div id="tag-tp3" class="tp-tag tp-tag-3">__TAG3_TXT__</div>
      <div id="measure-box" class="tv-measure-box">__MEASURE_TXT__</div>
    </div>
    __AI_INTRO_HTML__
  </div>
  <div id="bottom-panel">
    __BULL_BOT_HTML__
    <div class="sub-col">
      <div class="sub-top-bar">
        <span class="sub-step" id="sub-step">__INIT_STEP__</span>
        <div class="wave-wrap">__WAVE_BARS__</div>
      </div>
      <div class="sub-box" id="sub-box"><div class="sub-l1" id="sub-l1"></div><div class="sub-l2" id="sub-l2"></div><div class="sub-jp" id="sub-jp"></div></div>
    </div>
  </div>
  <div class="tv-footer"><span>__UI_FOOTER__</span><div class="prog-wrap"><div class="prog-fill" id="prog-fill"></div></div></div>
</div>
<script>
const C = __CFG_JSON__;
__BULL_3D_JS__
function invScale(y){return y>C.highPiv?C.highPiv+(y-C.highPiv)/Math.max(C.upComp,1e-6):(y<C.lowPiv?C.lowPiv-(C.lowPiv-y)/Math.max(C.downComp,1e-6):y);}
function fmtReal(val){const p=invScale(val);if(p<=0)return '0.0000';return p>=1000?p.toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2}):p.toFixed(C.decimals);}
const pf={type:'custom',minMove:Math.pow(10,-C.decimals),formatter:fmtReal};

const chart=LightweightCharts.createChart(document.getElementById('chart-box'),{
  width:952,height:__CHART_INNER_H__,
  layout:{background:{type:'solid',color:'#0b101d'},textColor:'#d1d4dc',fontSize:12},
  grid:{vertLines:{color:'#162033'},horzLines:{color:'#162033'}},
  watermark:{visible:true,fontSize:60,horzAlign:'center',vertAlign:'center',color:'rgba(209,212,220,0.13)',text:'__HANDLE__',fontStyle:'bold'},
  rightPriceScale:{borderColor:'#24304a',scaleMargins:{top:0.06,bottom:0.09},entireTextOnly:true,ticksVisible:true,minimumWidth:78},
  timeScale:{borderColor:'#24304a',timeVisible:true,rightOffset:2},
  localization:{locale:'en-US',priceFormatter:fmtReal}
});
const candleSeries=chart.addCandlestickSeries({upColor:'#26a69a',downColor:'#ef5350',borderUpColor:'#26a69a',borderDownColor:'#ef5350',wickUpColor:'#26a69a',wickDownColor:'#ef5350',priceLineVisible:false,lastValueVisible:false,priceFormat:pf});
chart.addLineSeries({color:'rgba(0,0,0,0)',lineWidth:1,priceLineVisible:false,lastValueVisible:false,crosshairMarkerVisible:false,priceFormat:pf}).setData([{time:C.candles[0].time,value:C.yBot},{time:C.wsTail[C.wsTail.length-1].time,value:C.yTop}]);
const ma5Series=chart.addLineSeries({color:'#00e5ff',lineWidth:1.8,priceLineVisible:false,lastValueVisible:false,priceFormat:pf});
const ma9Series=chart.addLineSeries({color:'#ffd166',lineWidth:1.8,priceLineVisible:false,lastValueVisible:false,priceFormat:pf});
const ma20Series=chart.addLineSeries({color:'#2962ff',lineWidth:2.2,priceLineVisible:false,lastValueVisible:false,priceFormat:pf});
const volSeries=chart.addHistogramSeries({priceFormat:{type:'volume'},priceScaleId:'vol_scale',priceLineVisible:false,lastValueVisible:false});
chart.priceScale('vol_scale').applyOptions({scaleMargins:{top:0.90,bottom:0.0}});
[
  {p:C.tp3Y,c:'#ffd166',t:C.lineT.tp3},
  {p:C.tp2Y,c:'#06d6a0',t:C.lineT.tp2},
  {p:C.tp1Y,c:'#4cc9f0',t:C.lineT.tp1},
  {p:C.slY,c:'#ef476f',t:C.lineT.sl}
].forEach(x=>candleSeries.createPriceLine({price:x.p,color:x.c,lineWidth:2,lineStyle:2,axisLabelVisible:true,title:x.t}));
candleSeries.setData(C.candles.concat(C.wsTail));chart.timeScale().fitContent();

const elO=document.getElementById('oh-o'),elH=document.getElementById('oh-h'),elL=document.getElementById('oh-l'),elC=document.getElementById('oh-c'),elTime=document.getElementById('top-time'),elM5=document.getElementById('lg-m5'),elM9=document.getElementById('lg-m9'),elM20=document.getElementById('lg-m20');
const elProg=document.getElementById('prog-fill'),elPhase=document.getElementById('phase-pill'),elArrowOv=document.getElementById('arrow-overlay'),cbox=document.getElementById('chart-box');
const elP1=document.getElementById('tp-path-1'),elP2=document.getElementById('tp-path-2'),elP3=document.getElementById('tp-path-3');
const elPtE=document.getElementById('pt-entry'),elPt1=document.getElementById('pt-tp1'),elPt2=document.getElementById('pt-tp2'),elPt3=document.getElementById('pt-tp3'),elHead=document.getElementById('tp-head');
const elTag1=document.getElementById('tag-tp1'),elTag2=document.getElementById('tag-tp2'),elTag3=document.getElementById('tag-tp3'),elMBox=document.getElementById('measure-box');
const elSubStep=document.getElementById('sub-step'),elSubL1=document.getElementById('sub-l1'),elSubL2=document.getElementById('sub-l2'),elSubJp=document.getElementById('sub-jp'),elSubBox=document.getElementById('sub-box');
let len1=1,len2=1,len3=1,geoReady=false;

function buildZoneAndArrowGeometry(){
  const psW=(chart.priceScale('right')&&chart.priceScale('right').width)?chart.priceScale('right').width():86;
  const plotRight=Math.max(360,952-(psW||86)-6);
  let x0=chart.timeScale().timeToCoordinate(C.candles[C.entryIdx].time); if(x0===null||!isFinite(x0))x0=plotRight*0.72;
  let y0=candleSeries.priceToCoordinate(C.entryY),y1=candleSeries.priceToCoordinate(C.tp1Y),y2=candleSeries.priceToCoordinate(C.tp2Y),y3=candleSeries.priceToCoordinate(C.tp3Y),ySl=candleSeries.priceToCoordinate(C.slY);
  if(y0===null||!isFinite(y0))y0=490;if(y1===null||!isFinite(y1))y1=y0-95;if(y2===null||!isFinite(y2))y2=y0-190;if(y3===null||!isFinite(y3))y3=y0-285;if(ySl===null||!isFinite(ySl))ySl=y0+75;

  // 반투명 그린 존(상단 3차 저항까지) + 반투명 레드 존(하단 전략무효화까지)
  try{
    const zOv=document.getElementById('zone-overlay');
    if(zOv){
      zOv.innerHTML='';
      const zStart=Math.max(12, x0 - 110);
      const zEnd=Math.max(zStart+60, plotRight - 6);
      const zW=zEnd - zStart;
      if(y0 > y3 + 4){
        const gDiv=document.createElement('div');
        gDiv.className='tv-zone-green';
        gDiv.style.left=zStart.toFixed(1)+'px';
        gDiv.style.width=zW.toFixed(1)+'px';
        gDiv.style.top=y3.toFixed(1)+'px';
        gDiv.style.height=(y0 - y3).toFixed(1)+'px';
        zOv.appendChild(gDiv);
      }
      if(ySl > y0 + 4){
        const rDiv=document.createElement('div');
        rDiv.className='tv-zone-red';
        rDiv.style.left=zStart.toFixed(1)+'px';
        rDiv.style.width=zW.toFixed(1)+'px';
        rDiv.style.top=y0.toFixed(1)+'px';
        rDiv.style.height=(ySl - y0).toFixed(1)+'px';
        zOv.appendChild(rDiv);
      }
    }
  }catch(e){}

  const aw=Math.max(90,plotRight-x0-12),x1=x0+aw*0.30,x2=x0+aw*0.58,x3=x0+aw*0.82;
  const mkQ=(ax,ay,bx,by)=>'M '+ax.toFixed(1)+' '+ay.toFixed(1)+' Q '+(ax+(bx-ax)*0.58).toFixed(1)+' '+(ay-(ay-by)*0.28).toFixed(1)+' '+bx.toFixed(1)+' '+by.toFixed(1);
  elP1.setAttribute('d',mkQ(x0,y0,x1,y1));elP2.setAttribute('d',mkQ(x0,y0,x2,y2));elP3.setAttribute('d',mkQ(x0,y0,x3,y3));
  len1=Math.max(1,elP1.getTotalLength());len2=Math.max(1,elP2.getTotalLength());len3=Math.max(1,elP3.getTotalLength());
  elP1.style.strokeDasharray=len1.toFixed(1);elP2.style.strokeDasharray=len2.toFixed(1);elP3.style.strokeDasharray=len3.toFixed(1);
  elPtE.setAttribute('cx',x0.toFixed(1));elPtE.setAttribute('cy',y0.toFixed(1));elPt1.setAttribute('cx',x1.toFixed(1));elPt1.setAttribute('cy',y1.toFixed(1));
  elPt2.setAttribute('cx',x2.toFixed(1));elPt2.setAttribute('cy',y2.toFixed(1));elPt3.setAttribute('cx',x3.toFixed(1));elPt3.setAttribute('cy',y3.toFixed(1));

  // 저항선 배지 세로 최소 간격(38px) 충돌 회피 + 상승범위 그린 박스(좌)와 3차 저항 배지(우) 나란히 배치
  const minGap = 38;
  const yTag3 = Math.max(92, Math.min(726, y3 - 14));
  const yTag2 = Math.max(yTag3 + minGap, Math.min(764, y2 - 14));
  const yTag1 = Math.max(yTag2 + minGap, Math.min(802, y1 - 14));
  const pT = (el, tx, topY) => {
    el.style.left = Math.max(60, Math.min(plotRight - 60, tx)).toFixed(1) + 'px';
    el.style.top = topY.toFixed(1) + 'px';
  };
  pT(elTag2, x2, yTag2);
  pT(elTag1, x1, yTag1);

  const t3W = elTag3.offsetWidth || 86;
  const mBoxW = elMBox.offsetWidth || 152;
  const pairGap = 8;
  const pairW = mBoxW + pairGap + t3W;
  const pairLeft = Math.max(14, Math.min(plotRight - pairW - 8, x3 - mBoxW * 0.5));
  elMBox.style.left = pairLeft.toFixed(1) + 'px';
  elMBox.style.top = yTag3.toFixed(1) + 'px';
  elTag3.style.left = (pairLeft + mBoxW + pairGap).toFixed(1) + 'px';
  elTag3.style.top = yTag3.toFixed(1) + 'px';
  geoReady = true;
}

function setTpArrowStage(stage,frac){
  if(!geoReady)buildZoneAndArrowGeometry();
  const ease=1-Math.pow(1-Math.max(0.02,Math.min(1.0,frac)),2.2);
  [elP1,elP2,elP3,elPt1,elPt2,elPt3,elTag1,elTag2,elTag3].forEach(x=>x.style.opacity='0');
  if(stage<=0){
    elArrowOv.style.opacity='0';
    elMBox.style.opacity='0';
    return;
  }
  elArrowOv.style.opacity='1';
  let ap=elP1,al=len1;
  if(stage===1){elP1.style.opacity='1';if(ease>=0.88){elPt1.style.opacity='1';elTag1.style.opacity='1';}}
  else if(stage===2){elP1.style.opacity='0.30';elP1.style.strokeDashoffset='0';elPt1.style.opacity='0.85';elTag1.style.opacity='0.78';elP2.style.opacity='1';ap=elP2;al=len2;if(ease>=0.88){elPt2.style.opacity='1';elTag2.style.opacity='1';}}
  else{elP1.style.opacity='0.24';elP1.style.strokeDashoffset='0';elP2.style.opacity='0.28';elP2.style.strokeDashoffset='0';elPt1.style.opacity='0.80';elPt2.style.opacity='0.85';elTag1.style.opacity='0.72';elTag2.style.opacity='0.78';elP3.style.opacity='1';ap=elP3;al=len3;if(ease>=0.88){elPt3.style.opacity='1';elTag3.style.opacity='1';}}
  const curL=al*ease; ap.style.strokeDashoffset=(al-curL).toFixed(1);
  const pt=ap.getPointAtLength(curL),pp=ap.getPointAtLength(Math.max(0,curL-3.5));
  elHead.setAttribute('transform','translate('+pt.x.toFixed(1)+','+pt.y.toFixed(1)+') rotate('+(Math.atan2(pt.y-pp.y,pt.x-pp.x)*180/Math.PI).toFixed(1)+')');
  elMBox.style.opacity = (stage === 3 && ease >= 0.85) ? '1' : '0';
}

__AI_INTRO_JS__

window.__renderFrame=function(fi){
  const t = fi / C.inFps;
  const totalSec = C.totalFrames / C.inFps;
  const isThumb = (t < 2.0);
  const isIntroHold = (t >= 2.0 && t < C.candleStart);
  const isPreAI = (t >= C.candleStart && t < C.aiStart);
  const isAIHold = (t >= C.aiStart && t < C.aiEnd);
  const isPostAI = (t >= C.aiEnd && t < C.arrowStart);
  const isArrow = (t >= C.arrowStart && t <= C.arrowEnd);
  const isLoop = (t > totalSec - 0.65);

  const candSpan = Math.max(0, C.entryIdx - C.startIdx);
  const tailBars = (candSpan >= 6) ? Math.min(4, Math.max(2, Math.floor(candSpan * 0.08))) : (candSpan >= 2 ? 1 : 0);
  const freezeIdx = Math.max(C.startIdx, C.entryIdx - tailBars);

  let seg = C.segs[C.segs.length - 1];
  for(const s of C.segs){ if(t >= s.s0 && t < s.s1){ seg = s; break; } }
  elSubStep.textContent = seg.step;
  elSubL1.textContent = seg.l1;
  elSubL2.textContent = seg.l2;
  elSubJp.textContent = seg.sub || '';
  if(seg.tag === 'REASON'){
    elSubL1.style.fontSize='21px'; elSubL2.style.fontSize='20px'; elSubL2.style.color='#00ff9d';
    elSubBox.style.borderColor='rgba(0,255,157,0.72)';
  } else if(seg.tag === 'HOOK'){
    elSubL1.style.fontSize='22px'; elSubL2.style.fontSize='20px'; elSubL2.style.color='#38bdf8';
    elSubBox.style.borderColor='rgba(56,189,248,0.68)';
  } else {
    elSubL1.style.fontSize='23px'; elSubL2.style.fontSize='21px';
    elSubL2.style.color = (seg.tag==='TARGETS') ? '#00e676' : ((seg.tag==='CHANNEL') ? '#4cc9f0' : '#ffd166');
    elSubBox.style.borderColor='rgba(76,201,240,0.48)';
  }

  let showIdx = C.entryIdx, frac = 1.0, animateTip = false;
  if(isThumb){
    showIdx = C.entryIdx; elProg.style.width='0%';
    elPhase.textContent = C.uiP.thumb; elPhase.style.borderColor='#00e5ff';
  } else if(isIntroHold){
    showIdx = C.startIdx; elProg.style.width='0%';
    elPhase.textContent = C.uiP.scan; elPhase.style.borderColor='#00e5ff';
  } else if(isPreAI){
    const p = (t - C.candleStart) / Math.max(0.1, C.aiStart - C.candleStart);
    elProg.style.width = (p * 42.0).toFixed(1) + '%';
    const pos = C.startIdx + p * (freezeIdx - C.startIdx);
    showIdx = Math.min(freezeIdx, Math.floor(pos));
    frac = Math.min(1.0, Math.max(0.20, pos - Math.floor(pos)));
    animateTip = (showIdx < freezeIdx);
    if(t >= C.aiStart - 0.10){ showIdx = freezeIdx; frac = 1.0; animateTip = false; }
    elPhase.textContent = C.uiP.scan;
    elPhase.style.borderColor = '#00e5ff';
  } else if(isAIHold){
    showIdx = freezeIdx; frac = 1.0; animateTip = false;
    elProg.style.width = '42.0%';
    elPhase.textContent = C.uiP.scan;
    elPhase.style.borderColor = '#00e5ff';
  } else if(isPostAI){
    const p = (t - C.aiEnd) / Math.max(0.1, C.arrowStart - C.aiEnd);
    elProg.style.width = (42.0 + p * 8.0).toFixed(1) + '%';
    const pos = freezeIdx + p * (C.entryIdx - freezeIdx);
    showIdx = Math.min(C.entryIdx, Math.floor(pos));
    frac = Math.min(1.0, Math.max(0.20, pos - Math.floor(pos)));
    animateTip = (showIdx > freezeIdx && showIdx <= C.entryIdx);
    if(t >= C.arrowStart - 0.12){ showIdx = C.entryIdx; frac = 1.0; animateTip = false; }
    elPhase.textContent = (showIdx >= C.entryIdx) ? C.uiP.entry : C.uiP.scan;
    elPhase.style.borderColor = (showIdx >= C.entryIdx) ? '#00e676' : '#00e5ff';
  } else if(isArrow){
    const p = (t - C.arrowStart) / Math.max(0.1, C.arrowEnd - C.arrowStart);
    elProg.style.width = (50.0 + p * 50.0).toFixed(1) + '%';
    if(p < 0.333){ elPhase.textContent=C.uiP.tp1; elPhase.style.borderColor='#4cc9f0'; }
    else if(p < 0.666){ elPhase.textContent=C.uiP.tp2; elPhase.style.borderColor='#06d6a0'; }
    else { elPhase.textContent=C.uiP.tp3; elPhase.style.borderColor='#ffd166'; }
  } else {
    elProg.style.width='100%';
    elPhase.textContent = (seg.tag==='REASON') ? C.uiP.reason : C.uiP.outro;
    elPhase.style.borderColor = (seg.tag==='REASON') ? '#00ff9d' : '#00e5ff';
  }

  const dispC=[];
  for(let i=0;i<=showIdx;i++){
    const s=C.candles[i];
    if(i===showIdx && animateTip && frac<0.999){
      const cN=s.open+(s.close-s.open)*frac;
      dispC.push({time:s.time,open:s.open,high:Math.max(s.open,cN,s.open+(s.high-s.open)*frac),low:Math.min(s.open,cN,s.open+(s.low-s.open)*frac),close:cN});
    } else dispC.push(s);
  }
  for(let i=showIdx+1;i<C.candles.length;i++)dispC.push({time:C.candles[i].time});
  for(let i=0;i<C.wsTail.length;i++)dispC.push(C.wsTail[i]);
  candleSeries.setData(dispC);
  volSeries.setData(C.vols.slice(0,showIdx+1));
  ma5Series.setData(C.ma5.slice(0,showIdx+1).filter(Boolean));
  ma9Series.setData(C.ma9.slice(0,showIdx+1).filter(Boolean));
  ma20Series.setData(C.ma20.slice(0,showIdx+1).filter(Boolean));

  const lb=dispC[showIdx], cls=(lb.close>=lb.open)?'tv-val-up':'tv-val-dn';
  elO.textContent=fmtReal(lb.open);elO.className=cls;elH.textContent=fmtReal(lb.high);elH.className=cls;
  elL.textContent=fmtReal(lb.low);elL.className=cls;elC.textContent=fmtReal(lb.close);elC.className=cls;
  elTime.textContent=C.tAll[showIdx];
  elM5.textContent=C.ma5[showIdx]?fmtReal(C.ma5[showIdx].value):'-';
  elM9.textContent=C.ma9[showIdx]?fmtReal(C.ma9[showIdx].value):'-';
  elM20.textContent=C.ma20[showIdx]?fmtReal(C.ma20[showIdx].value):'-';
  candleSeries.setMarkers(showIdx>=C.entryIdx?[{time:C.candles[C.entryIdx].time,position:'belowBar',color:'#00e676',shape:'arrowUp',text:'DETECT',size:2}]:[]);

  let bMode='scan', bTag='SCANNING', bCol='transparent', tagCol='#00e5ff';
  if(isThumb){
    setTpArrowStage(3, 1.0);
    bMode='star'; bTag='LOCK-ON ★'; tagCol='#ffd166';
  } else if(isLoop){
    setTpArrowStage(3, 1.0);
    bMode='scan'; bTag='READY'; tagCol='#00e5ff';
  } else if(isIntroHold || isPreAI || isAIHold){
    setTpArrowStage(0, 0.0);
    if(seg.tag==='INTRO'){ bMode='wink'; bTag='HELLO! ;)'; tagCol='#38bdf8'; }
    else { bMode='scan'; bTag='SCANNING'; tagCol='#00e5ff'; }
  } else if(isPostAI){
    setTpArrowStage(0, 0.0);
    if(showIdx>=C.entryIdx-1){ bMode='spotted'; bTag='SPOTTED !'; tagCol='#67e8f9'; }
    else { bMode='scan'; bTag='SCANNING'; tagCol='#00e5ff'; }
  } else if(isArrow){
    const p=(t-C.arrowStart)/Math.max(0.1,C.arrowEnd-C.arrowStart);
    if(p<0.333){ setTpArrowStage(1,p/0.333); bMode='happy'; bTag='RES 1 ^_^'; bCol='#4cc9f0'; tagCol='#22d3ee'; }
    else if(p<0.666){ setTpArrowStage(2,(p-0.333)/0.333); bMode='bullish'; bTag='RES 2 BULLISH!'; bCol='#06d6a0'; tagCol='#00ff9d'; }
    else { setTpArrowStage(3,(p-0.666)/0.334); bMode='dollar'; bTag='RES 3 ★'; bCol='#ffd166'; tagCol='#00f59b'; }
  } else {
    setTpArrowStage(3, 1.0);
    if(seg.tag==='REASON'){ bMode='star'; bTag='SIGNAL KEY ★'; tagCol='#ffd166'; }
    else if(seg.tag==='FOLLOW'){ bMode='heart'; bTag='THANK YOU ♥'; tagCol='#ff5c93'; }
    else if(seg.tag==='CHANNEL'){ bMode='wink'; bTag='VISIT US ;)'; tagCol='#38bdf8'; }
    else { bMode='dollar'; bTag='RES 3 ★'; tagCol='#00f59b'; }
  }
  cbox.style.borderColor=bCol;

  renderAIIntroOverlay(t, C.aiStart, C.aiEnd);
  window.renderCyberBull3D('bot-bull-cv', t, bMode, { phase: 0.0, showRing: true });
  const bt=document.getElementById('bot-mode-tag');
  if(bt){ bt.textContent=bTag; bt.style.color=tagCol; bt.style.borderColor=tagCol; }
  const spk = C.segs.some(s=>t>=s.a0 && t<=s.a1);
  document.querySelectorAll('.wbar').forEach((bar,i)=>{
    bar.style.height=(spk?(6+Math.abs(Math.sin(t*14+i*0.9))*15):(4+Math.abs(Math.sin(t*2.5+i))*3)).toFixed(1)+'px';
    bar.style.opacity=spk?'1':'0.35';
  });
};

requestAnimationFrame(()=>requestAnimationFrame(()=>{
  buildZoneAndArrowGeometry();
  window.__renderFrame(0);
  window.__SIG_VID_READY=true;
}));
</script></body></html>"""

            html_content = (
                html_tpl
                .replace("__LW_JS__", _get_lw_charts_script_tags())
                .replace("__TOP_H__", str(TOPBAR_H))
                .replace("__CHART_H__", str(CHART_BOX_H))
                .replace("__CHART_INNER_H__", str(CHART_BOX_H - 8))
                .replace("__BOT_H__", str(BOTTOM_PANEL_H))
                .replace("__FOOT_H__", str(FOOTER_H))
                .replace("__AI_INTRO_CSS__", AI_INTRO_CSS)
                .replace("__AI_INTRO_HTML__", intro_html)
                .replace("__AI_INTRO_JS__", get_ai_intro_js())
                .replace("__BULL_3D_JS__", get_bull_3d_js())
                .replace("__BULL_BOT_HTML__", build_bull_bot_html(274, canvas_id="bot-bull-cv", tag_id="bot-mode-tag", init_tag="SCANNING", height_px=292))
                .replace("__SUB_JP_DISP__", sub_jp_display)
                .replace("__SYM__", html.escape(f"${base}USDT.P"))
                .replace("__TFLBL__", html.escape(tf_label))
                .replace("__TRK_BADGE__", html.escape(f"{track_badge} · {score} pts"))
                .replace("__HANDLE__", html.escape(WATERMARK_HANDLE))
                .replace("__ZONE_LBL__", html.escape(zone_legend_lbl))
                .replace("__INIT_PHASE__", html.escape(ui_phases["thumb"]))
                .replace("__TAG1_TXT__", html.escape(tag1_txt))
                .replace("__TAG2_TXT__", html.escape(tag2_txt))
                .replace("__TAG3_TXT__", html.escape(tag3_txt))
                .replace("__MEASURE_TXT__", html.escape(measure_text))
                .replace("__INIT_STEP__", html.escape(ui_init_step))
                .replace("__WAVE_BARS__", wave_bars)
                .replace("__UI_FOOTER__", html.escape(ui_footer))
                .replace("__CFG_JSON__", json.dumps(cfg_obj, ensure_ascii=False))
            )

            html_path = os.path.join(tmpdir, f"signal_video_{lang}.html")
            out_mp4 = os.path.join(tmpdir, f"signal_video_{lang}.mp4")
            with open(html_path, "w", encoding="utf-8") as f:
                f.write(html_content)

            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-setuid-sandbox", "--disable-dev-shm-usage"])
                try:
                    page = browser.new_page(viewport={"width": CHART_CSS_W, "height": CHART_CSS_H}, device_scale_factor=1.5)
                    page.on("pageerror", lambda err: js_errors.append(str(err)))
                    page.goto(Path(html_path).resolve().as_uri(), wait_until="load", timeout=25000)
                    page.wait_for_function("window.__SIG_VID_READY === true", timeout=15000)
                    page.wait_for_timeout(140)
                    for fi in range(total_frames):
                        page.evaluate(f"window.__renderFrame({fi})")
                        page.screenshot(path=os.path.join(tmpdir, f"sf_{fi:04d}.png"), type="png")
                finally:
                    browser.close()

            video_bytes, enc_err = encode_hd_mp4_with_sfx(
                os.path.join(tmpdir, "sf_%04d.png"), out_mp4, total_sec,
                tts_tracks=tts_tracks, sfx_tracks=sfx_tracks, in_fps=IN_FPS, out_fps=OUT_FPS,
            )
            if not video_bytes:
                err_s = f"포착 영상({lang}) ffmpeg 오류: {enc_err}"
                _set_signal_video_error(err_s)
                print(f"[포착 차트 영상 실패] {err_s}")
                return None

            print(f"[B.C.S 포착 차트 영상 완료({lang})] {symbol} ({tf_name}, {len(df)}봉 · {VIDEO_W}x{VIDEO_H} {IN_FPS}fps) | {len(segments)}단계 · {total_sec:.1f}초 · TTS={'OK' if tts_ok else 'OFF'}")
            return {"video": video_bytes, "width": VIDEO_W, "height": VIDEO_H, "duration": round(total_sec, 1)}
    except Exception as e:
        err_extra = f" | JS: {js_errors[0][:120]}" if js_errors else ""
        err_s = f"포착 영상({lang}) 예외: {str(e)[:150]}{err_extra}"
        _set_signal_video_error(err_s)
        print(f"[포착 차트 영상 예외] {symbol}: {err_s}")
        return None
# === END OF FILE ===
