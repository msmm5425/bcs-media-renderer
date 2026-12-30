#!/usr/bin/env python3
"""
GitHub Private Actions 4-Coin Batch Video Renderer (ZERO Exchange API Calls!).

Pipeline:
1. Reads Lightsail-bundled `queue/batch_payload.json` (OHLCV candles already embedded).
2. Renders 4 uniform 16:9 clips (1920x1080, 30fps, libx264, yuv420p, aac 44100Hz stereo) once
   using Option 2-A non-advisory compliance (`Ref Level 1-5`, ZERO TP/buy/sell promises).
3. Assembles losslessly with FFmpeg `-c copy` (< 1s):
     - youtube_batch.mp4 (Clips 1+2+3+4) -> YouTube Data API upload (no Korean)
     - x_part1.mp4 (Clips 1+2) & x_part2.mp4 (Clips 3+4) -> Operator DM with English Main Post (0 links) + First Reply (links)
     - Silent Delayed Link Card (`disable_notification=True`) -> FREE_CHANNEL_ID
4. Always cleans temporary files (`tmp_videos/`, `tmp_charts/`).
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
import requests

import config as cfg
import youtube_uploader
from config import to_float
from copy_master import (
    YT_SUBTITLE_LOCALES,
    build_capture_pack_youtube_meta_dict,
    build_youtube_meta_i18n_json_payload,
    get_active_yt_localization_locales,
    write_youtube_meta_i18n_json,
    yt_bcp47_to_internal_key,
)
from mla_audio_builder import (
    build_srt_text_from_segments,
    render_capture_pack_thumbnail_html,
    render_thumbnail_png_from_html,
)
from post_templates import build_x_intent_reply_markup
from video_assets_3d import probe_audio_duration_sec
from youtube_capture_batch import (
    build_pack_chapters,
    ensure_mp4_under_max_bytes,
    merge_srt_texts_with_offsets,
)

TMP_VIDEOS_DIR = "tmp_videos"
TMP_CHARTS_DIR = "tmp_charts"
FREE_CHANNEL_CTA_LABEL = "⚡ Want Real-Time BCS Scanner?"


def relabel_non_advisory_copy(text: str) -> str:
    """Strict non-advisory compliance sanitizer: ZERO TP/TP1–TP5/Take Profit anywhere -> R1–R5 Resistance."""
    s = str(text or "")
    s = re.sub(r"\bTP\s*1\s*[-–~〜]\s*TP\s*5\b", "R1–R5", s, flags=re.IGNORECASE)
    s = re.sub(r"\bTP\s*([1-5])\b", r"R\1", s, flags=re.IGNORECASE)
    s = re.sub(r"\(\s*TP\s*\)", "(R1–R5)", s, flags=re.IGNORECASE)
    s = re.sub(r"\bTP-Referenzwerte\b", "R1–R5 Referenzwerte", s, flags=re.IGNORECASE)
    s = re.sub(r"\bTP-niveaus\b", "R1–R5 niveaus", s, flags=re.IGNORECASE)
    s = re.sub(r"\bTP\b", "R1–R5", s, flags=re.IGNORECASE)
    s = re.sub(r"\btake[\s-]*profit\b", "resistance level", s, flags=re.IGNORECASE)
    s = re.sub(r"\bMax Reference Result \(R5\)", "Extended Resistance (R5)", s, flags=re.IGNORECASE)
    return s


def _candles_json_to_df(rows: List[List[float]]) -> pd.DataFrame:
    if not rows:
        return pd.DataFrame(columns=["timestamp", "open", "high", "low", "close", "volume"])
    df = pd.DataFrame(rows, columns=["timestamp", "open", "high", "low", "close", "volume"])
    for col in ("open", "high", "low", "close", "volume"):
        df[col] = df[col].astype(float)
    df["timestamp"] = df["timestamp"].astype("int64")
    return df.sort_values("timestamp", ascending=True).drop_duplicates(subset=["timestamp"], keep="last").reset_index(drop=True)


def _slice_df_to_detection(df: pd.DataFrame, detected_at_sec: int, min_rows: int = 16) -> pd.DataFrame:
    """Clip bundled OHLCV candles to `timestamp <= detected_at * 1000` so post-detection candles never skew the chart."""
    if df is None or df.empty or int(detected_at_sec or 0) <= 0:
        return df if df is not None else pd.DataFrame()
    det_ms = int(detected_at_sec) * 1000
    sub = df[df["timestamp"] <= det_ms].copy().reset_index(drop=True)
    if len(sub) >= int(min_rows):
        return sub
    return df.copy().reset_index(drop=True)


def _resample_ohlcv_df(df: pd.DataFrame, bucket_ms: int) -> pd.DataFrame:
    """Resample real lower-timeframe OHLCV into higher-timeframe candles (e.g., 1H/15m -> 4H) so synthetic fallback is avoided."""
    if df is None or df.empty or int(bucket_ms) <= 0:
        return pd.DataFrame(columns=["timestamp", "open", "high", "low", "close", "volume"])
    work = df.sort_values("timestamp", ascending=True).copy()
    work["_b"] = (work["timestamp"].astype("int64") // int(bucket_ms)) * int(bucket_ms)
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
    return agg


def _is_already_uniform_1080p_stream(mp4_path: str) -> bool:
    """Fast-path probe: avoid redundant 1080p libx264 re-encoding when clip already matches uniform concat params."""
    if not shutil.which("ffprobe") or not mp4_path or not os.path.exists(mp4_path):
        return False
    try:
        r = subprocess.run(
            [
                "ffprobe", "-v", "error", "-print_format", "json",
                "-show_streams", mp4_path,
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if r.returncode != 0:
            return False
        streams = (json.loads(r.stdout or "{}") or {}).get("streams") or []
        v = next((s for s in streams if s.get("codec_type") == "video"), None)
        a = next((s for s in streams if s.get("codec_type") == "audio"), None)
        if not v or not a:
            return False
        return (
            str(v.get("codec_name") or "").lower() == "h264"
            and int(v.get("width") or 0) == 1920
            and int(v.get("height") or 0) == 1080
            and str(v.get("pix_fmt") or "").lower() == "yuv420p"
            and str(v.get("r_frame_rate") or "") in ("30/1", "30")
            and str(a.get("codec_name") or "").lower() == "aac"
            and int(a.get("sample_rate") or 0) == 48000
            and int(a.get("channels") or 0) == 2
        )
    except Exception:
        return False


def normalize_clip_stream_uniform(in_mp4: str, out_mp4: str) -> Tuple[bool, str]:
    """Ensure identical codec parameters (1920x1080, 30fps, libx264 yuv420p, aac 48000Hz stereo) for lossless -c copy."""
    if _is_already_uniform_1080p_stream(in_mp4):
        try:
            shutil.copyfile(in_mp4, out_mp4)
            return True, ""
        except Exception:
            pass
    if not shutil.which("ffmpeg"):
        return False, "ffmpeg_not_installed"
    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-i", in_mp4,
        "-vf", "scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        "-pix_fmt", "yuv420p", "-r", "30",
        "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2",
        "-movflags", "+faststart",
        out_mp4,
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=420)
    if r.returncode == 0 and os.path.exists(out_mp4) and os.path.getsize(out_mp4) > 1024:
        return True, ""
    return False, (r.stderr or "normalize_failed")[:240]


def concat_mp4_lossless_copy(clip_paths: List[str], out_mp4: str) -> Tuple[bool, str]:
    """Strictly lossless FFmpeg `-c copy` concatenation (< 1s)."""
    valid = [p for p in clip_paths if p and os.path.exists(p) and os.path.getsize(p) > 0]
    if not valid:
        return False, "no_valid_clips"
    if not shutil.which("ffmpeg"):
        return False, "ffmpeg_not_installed"
    os.makedirs(os.path.dirname(os.path.abspath(out_mp4)), exist_ok=True)
    list_txt = f"{out_mp4}.list.txt"
    try:
        with open(list_txt, "w", encoding="utf-8", newline="\n") as lf:
            for p in valid:
                abs_p = os.path.abspath(p).replace("\\", "/").replace("'", "'\\''")
                lf.write(f"file '{abs_p}'\n")
        cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            "-f", "concat", "-safe", "0", "-i", list_txt,
            "-c", "copy", "-movflags", "+faststart",
            out_mp4,
        ]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        if r.returncode == 0 and os.path.exists(out_mp4) and os.path.getsize(out_mp4) > 1024:
            return True, ""
        return False, (r.stderr or "concat_copy_failed")[:240]
    finally:
        if os.path.exists(list_txt):
            try:
                os.remove(list_txt)
            except Exception:
                pass


def assemble_lossless_batch_outputs(clip_paths: List[str], out_dir: str) -> Dict[str, str]:
    """
    Assemble 4 uniform clips via lossless FFmpeg `-c copy`:
      - youtube_batch.mp4 (Clips 1+2+3+4)
      - x_part1.mp4 (Clips 1+2)
      - x_part2.mp4 (Clips 3+4)
    """
    if len(clip_paths) < 4:
        raise ValueError(f"Expected 4 uniform clips, got {len(clip_paths)}")
    os.makedirs(out_dir, exist_ok=True)
    yt_out = os.path.join(out_dir, "youtube_batch.mp4")
    x1_out = os.path.join(out_dir, "x_part1.mp4")
    x2_out = os.path.join(out_dir, "x_part2.mp4")

    for target, subset in ((yt_out, clip_paths[:4]), (x1_out, clip_paths[:2]), (x2_out, clip_paths[2:4])):
        ok, err = concat_mp4_lossless_copy(subset, target)
        if not ok:
            raise RuntimeError(f"Lossless -c copy failed for {os.path.basename(target)}: {err}")
    return {"youtube_batch": yt_out, "x_part1": x1_out, "x_part2": x2_out}


def build_x_dm_copy_pair(
    part_items: List[Dict[str, Any]],
    part_num: int,
    yt_url: str,
    free_channel_url: str,
    *,
    delay_hours: int = 6,
    total_parts: int = 2,
) -> Tuple[str, str]:
    """
    Build English Main Post (STRICTLY ZERO LINKS) + First Reply (YouTube + Free Channel links).
    Strict Non-Advisory compliance: Ref Price & Invalidation Ref (SL) only.
    """
    bases = [str(it.get("symbol") or "").replace("USDT", "").upper() for it in part_items]
    hdr = " · ".join(f"${b}" for b in bases)
    lines = []
    for idx, it in enumerate(part_items, start=1):
        sym = str(it.get("symbol") or "").upper()
        ex = "Bybit Exclusive" if str(it.get("exchange") or "").upper() == "BYBIT_EXCLUSIVE" else "Binance"
        ref_p = to_float(it.get("ref_price"), 0.0)
        sl_p = to_float(it.get("sl_price"), 0.0)
        lines.append(
            f"{idx}) ${sym} ({ex})\n"
            f"- Ref Price: {ref_p:.6g} USDT\n"
            f"- Invalidation Ref (SL): {sl_p:.6g} USDT"
        )
    part_suffix = f" (Part {part_num})" if int(total_parts) > 1 else ""
    main_post = (
        f"⚡ {hdr} | 12h+ Delayed Scan Review{part_suffix}\n\n"
        + "\n\n".join(lines)
        + f"\n\n12h+ delayed review — selected highlights only (detected {int(delay_hours)}h+ ago).\n"
        "Full real-time feed, Swing/HTF & Live Dashboard are Members-Only.\n"
        f"#{bases[0] if bases else 'Altcoin'} #Crypto\n\n"
        "Automated technical scan log only. Not financial advice (NFA)."
    )
    reply_parts = ["📺 Technical Scan Review & Delayed Free Archive:"]
    if yt_url:
        reply_parts.append(f"YouTube (4-Coin Pack): {yt_url}")
    if free_channel_url:
        reply_parts.append(f"Free Review Channel: {free_channel_url}")
    first_reply = "\n".join(reply_parts)
    return main_post, first_reply


def _tg_send_message(token: str, chat_id: str, text: str, disable_notification: bool = False, reply_markup: Optional[dict] = None) -> bool:
    if not token or not chat_id:
        return False
    body: Dict[str, Any] = {
        "chat_id": str(chat_id),
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
        "disable_notification": bool(disable_notification),
    }
    if reply_markup:
        body["reply_markup"] = reply_markup
    try:
        r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage", json=body, timeout=15)
        return r.status_code == 200
    except Exception:
        return False


def build_free_channel_video_markup(bot_username: str) -> Optional[Dict[str, Any]]:
    """Build single Pay Bot CTA button placed directly underneath each Free Channel 2-coin video."""
    bot_clean = str(bot_username or "").lstrip("@").strip()
    if not bot_clean:
        return None
    return {
        "inline_keyboard": [
            [
                {
                    "text": FREE_CHANNEL_CTA_LABEL,
                    "url": f"https://t.me/{bot_clean}?start=delayed",
                }
            ]
        ]
    }


def resolve_operator_target(
    default_token: str,
    default_chat_id: str,
    operator_token: Optional[str] = None,
    operator_chat_id: Optional[str] = None,
) -> Tuple[str, str]:
    """Use optional existing coin-scanner bot/chat secrets when configured; otherwise fallback to default bot/admin."""
    tok = str(operator_token if operator_token is not None else os.getenv("OPERATOR_BOT_TOKEN", "")).strip() or str(default_token or "").strip()
    cid = str(operator_chat_id if operator_chat_id is not None else os.getenv("OPERATOR_CHAT_ID", "")).strip() or str(default_chat_id or "").strip()
    return tok, cid


def build_operator_part_dm_spec(
    part_items: List[Dict[str, Any]],
    part_num: int,
    batch_id: str,
    yt_url: str,
    free_channel_url: str,
    *,
    delay_hours: int = 6,
    total_parts: int = 2,
) -> Dict[str, Any]:
    """
    Build operator 2-coin X pack notification matching existing coin-scanner room UX (NO Rumble copy):
      - Thumbnail caption (X English)
      - Video caption + inline X intent auto-fill button
      - First reply links block (no Rumble title/description)
    """
    bases = [str(it.get("symbol") or "").replace("USDT", "").upper() for it in part_items]
    tickers_lbl = " · ".join(f"${b}" for b in bases if b)
    main_post, first_reply = build_x_dm_copy_pair(
        part_items,
        part_num,
        yt_url,
        free_channel_url,
        delay_hours=delay_hours,
        total_parts=total_parts,
    )
    btn_lbl = (
        f"🚀 X(트위터)에 {len(part_items)}종목 영문 원문 입력하기 (해시태그 ≤2)"
        if len(part_items) >= 2
        else "🚀 X(트위터)에 영문 원문 입력하기 (해시태그 ≤2)"
    )
    part_lbl = f" Part {part_num}/{total_parts}" if int(total_parts) > 1 else ""
    return {
        "tickers_label": tickers_lbl,
        "thumb_caption": f"🖼️ [{tickers_lbl} {len(part_items)}종목 합본 대표 썸네일] X 영문 (하트 황소봇)",
        "video_caption": f"🎬 [X {len(part_items)}종목 합본{part_lbl}] {tickers_lbl} ({batch_id})",
        "x_reply_markup": build_x_intent_reply_markup(main_post, button_label=btn_lbl),
        "main_post": main_post,
        "first_reply": first_reply,
        "reply_guide_html": (
            f"<b>💬 X 1st 답글 복사 ({'Part ' + str(part_num) + '/' + str(total_parts) + ' · ' if int(total_parts) > 1 else ''}링크 전용)</b>\n"
            f"<pre>{html.escape(first_reply)}</pre>"
        ),
    }


def _tg_send_photo(token: str, chat_id: str, photo_path: str, caption: str = "", disable_notification: bool = False) -> bool:
    if not token or not chat_id or not photo_path or not os.path.exists(photo_path):
        return False
    data: Dict[str, str] = {
        "chat_id": str(chat_id),
        "disable_notification": "true" if disable_notification else "false",
    }
    if caption:
        data["caption"] = caption[:1000]
    try:
        with open(photo_path, "rb") as pf:
            r = requests.post(
                f"https://api.telegram.org/bot{token}/sendPhoto",
                data=data,
                files={"photo": (os.path.basename(photo_path), pf, "image/png")},
                timeout=60,
            )
        return r.status_code == 200
    except Exception:
        return False


def _tg_send_video(
    token: str,
    chat_id: str,
    mp4_path: str,
    caption: str = "",
    disable_notification: bool = False,
    reply_markup: Optional[dict] = None,
    parse_mode: str = "HTML",
) -> bool:
    if not token or not chat_id or not mp4_path or not os.path.exists(mp4_path):
        return False
    data: Dict[str, str] = {
        "chat_id": str(chat_id),
        "supports_streaming": "true",
        "disable_notification": "true" if disable_notification else "false",
    }
    if caption:
        data["caption"] = caption[:1000]
        if parse_mode:
            data["parse_mode"] = parse_mode
    if reply_markup:
        data["reply_markup"] = json.dumps(reply_markup, ensure_ascii=False)
    try:
        with open(mp4_path, "rb") as vf:
            r = requests.post(
                f"https://api.telegram.org/bot{token}/sendVideo",
                data=data,
                files={"video": (os.path.basename(mp4_path), vf, "video/mp4")},
                timeout=120,
            )
        return r.status_code == 200
    except Exception:
        return False


def get_yt_video_format() -> str:
    raw = str(os.getenv("YT_VIDEO_FORMAT", "shorts_2k") or "shorts_2k").strip().lower()
    return "16x9" if raw in ("16x9", "16:9", "legacy", "landscape") else "shorts_2k"


def _build_stage1_shorts_payload_from_item(it: Dict[str, Any]) -> Dict[str, Any]:
    """Convert Lightsail-bundled queue item into Stage 1 2K Capture Shorts payload (ZERO exchange API calls)."""
    sym = str(it.get("symbol") or "SOLUSDT").upper().strip()
    base = sym[:-4] if sym.endswith("USDT") and len(sym) > 4 else sym
    det_ts = int(to_float(it.get("detected_at"), 0))
    ref_p = max(1e-9, to_float(it.get("ref_price"), 1.0))
    sl_p = to_float(it.get("sl_price"), ref_p * 0.94)
    risk_pct = abs(to_float(it.get("sl_pct"), 0.0))
    if risk_pct <= 0 and ref_p > 0:
        risk_pct = abs((sl_p - ref_p) / ref_p) * 100.0
    risk_pct = max(1.0, round(risk_pct or 6.0, 1))

    # Resolve R1-R5 resistance levels from bundled `levels` or fallback `tps`/`tp_pcts`
    levels_out: List[Dict[str, Any]] = []
    raw_lvs = list(it.get("levels") or [])
    raw_tps = list(it.get("tps") or [])
    raw_pcts = list(it.get("tp_pcts") or [])
    if raw_lvs:
        for idx, lv in enumerate(raw_lvs[:5], start=1):
            if not isinstance(lv, dict):
                continue
            px = to_float(lv.get("price"), 0.0)
            pct = to_float(lv.get("pct"), ((px - ref_p) / ref_p * 100.0) if px > 0 else 0.0)
            if px > 0:
                levels_out.append({
                    "tier": idx,
                    "label": f"R{idx}",
                    "price": px,
                    "pct": round(pct, 1),
                    "rr": round(pct / risk_pct, 1),
                })
    elif raw_tps:
        for idx, px_raw in enumerate(raw_tps[:5], start=1):
            px = to_float(px_raw, 0.0)
            pct = to_float(raw_pcts[idx - 1], 0.0) if idx - 1 < len(raw_pcts) else (((px - ref_p) / ref_p * 100.0) if px > 0 else 0.0)
            if px > 0:
                levels_out.append({
                    "tier": idx,
                    "label": f"R{idx}",
                    "price": px,
                    "pct": round(pct, 1),
                    "rr": round(pct / risk_pct, 1),
                })

    # Slice strictly <= det_ts so Stage 1 Capture Shorts NEVER leak post-detection candles
    df_15m = _slice_df_to_detection(_candles_json_to_df(it.get("candles_15m") or []), det_ts, min_rows=10)
    df_1h = _slice_df_to_detection(_candles_json_to_df(it.get("candles_1h") or []), det_ts, min_rows=8)
    df_4h = _slice_df_to_detection(_candles_json_to_df(it.get("candles_4h") or []), det_ts, min_rows=8)
    if df_4h.empty or len(df_4h) < 8:
        src_4h = df_1h if len(df_1h) >= 16 else df_15m
        res_4h = _resample_ohlcv_df(src_4h, 4 * 3600 * 1000)
        if len(res_4h) > len(df_4h):
            df_4h = res_4h
    df_1d = _slice_df_to_detection(_candles_json_to_df(it.get("candles_1d") or []), det_ts, min_rows=8)
    if df_1d.empty or len(df_1d) < 8:
        src_1d = df_4h if len(df_4h) >= 12 else df_1h
        res_1d = _resample_ohlcv_df(src_1d, 24 * 3600 * 1000)
        if len(res_1d) > len(df_1d):
            df_1d = res_1d

    def _df_to_rows(df_in: pd.DataFrame) -> List[List[float]]:
        if df_in is None or df_in.empty:
            return []
        return [
            [
                int(to_float(r["timestamp"], 0)),
                float(to_float(r["open"], 0.0)),
                float(to_float(r["high"], 0.0)),
                float(to_float(r["low"], 0.0)),
                float(to_float(r["close"], 0.0)),
                float(to_float(r["volume"], 0.0)),
            ]
            for _, r in df_in.iterrows()
        ]

    coin_meta = dict(it.get("coin_meta") or {}) if isinstance(it.get("coin_meta"), dict) else {}
    if not coin_meta.get("sector") and it.get("sector"):
        coin_meta["sector"] = str(it.get("sector"))

    return {
        "symbol": sym,
        "ticker": base,
        "exchange": str(it.get("exchange") or "BINANCE").upper().strip(),
        "market_type": str(it.get("market_type") or "PERP").upper().strip(),
        "is_long_term": bool(it.get("is_long_term", False)),
        "scan_ts_utc": det_ts,
        "entry_price": ref_p,
        "invalidation_price": sl_p,
        "risk_pct": risk_pct,
        "levels": levels_out,
        "coin_meta": coin_meta,
        "context_badges": it.get("context_badges") if isinstance(it.get("context_badges"), dict) else {},
        "candles_15m": _df_to_rows(df_15m),
        "candles_4h": _df_to_rows(df_4h),
        "candles_1d": _df_to_rows(df_1d),
    }


def render_capture_short_1coin(payload: Dict[str, Any]) -> Dict[str, Any]:
    """
    Stage 1 Production 2K 9:16 Capture Short (1 coin, 12h+ delayed, 30m minimum spacing):
      - Renders 1440x2560 9:16 MP4 via `shorts_capture_v1.render_stage1_capture_shorts`.
      - Uploads to YouTube (`#Shorts`, 14-lang localizations, ZERO subtitles/thumbnails -> 0 general-pool units).
      - Strictly ZERO Operator DM MP4 (구성 A: Operator receives YouTube upload confirmation notification only!).
    """
    import shorts_capture_v1 as sc1
    from copy_master import build_shorts_capture_youtube_meta_dict

    raw_items: List[Dict[str, Any]] = list(payload.get("items") or [])
    if not raw_items:
        raise ValueError("yt_short_1coin payload requires at least 1 item")
    it = raw_items[0]
    batch_id = str(payload.get("batch_id") or f"SHORT1_{it.get('symbol') or 'COIN'}")
    s1_payload = _build_stage1_shorts_payload_from_item(it)
    sym = s1_payload["symbol"]

    out_dir = os.path.join(TMP_VIDEOS_DIR, f"short1_{batch_id.lower()}")
    os.makedirs(out_dir, exist_ok=True)
    os.makedirs(TMP_CHARTS_DIR, exist_ok=True)

    render_meta = sc1.render_stage1_capture_shorts(s1_payload, out_dir=out_dir, save_keyframes=False)
    out_mp4 = str(render_meta["mp4_path"])

    yt_url = ""
    if str(os.getenv("YT_AUTO_UPLOAD_ENABLED", "false") or "false").strip().lower() in ("1", "true", "yes", "on"):
        yt_mode = youtube_uploader.get_yt_locale_mode()
        active_locs = get_active_yt_localization_locales(yt_mode)
        # Ensure R1-R5 normalized levels from Stage 1 are reflected in YouTube title/description
        norm_levels = sc1._normalize_levels(s1_payload)
        meta_item = {**s1_payload, "levels": norm_levels}
        clean_meta = build_shorts_capture_youtube_meta_dict(meta_item, langs=["en"] + list(active_locs))
        meta_payload = build_youtube_meta_i18n_json_payload(
            upload_key=batch_id,
            symbol=sym,
            video_path=out_mp4,
            thumbnail_path="",
            meta_by_lang=clean_meta,
            subtitle_paths_by_lang={},
            locale_mode=yt_mode,
            category_id="27",
            upload_category="capture",
            is_shorts=True,
        )
        meta_json_p = write_youtube_meta_i18n_json(meta_payload, os.path.join(TMP_CHARTS_DIR, "youtube_short_meta.json"))
        yt_res = youtube_uploader.upload_from_meta_json(meta_json_p, cleanup_temp_files=False)
        yt_url = f"https://youtu.be/{yt_res['video_id']}" if yt_res.get("ok") and yt_res.get("video_id") else ""

    return {
        "ok": True,
        "mode": "yt_short_1coin",
        "video_format": "shorts_2k",
        "batch_id": batch_id,
        "symbol": sym,
        "youtube_url": yt_url,
        "operator_video_sent": False,
        "outputs": {"youtube_short": out_mp4},
    }


def render_batch_from_payload(payload_path: str) -> Dict[str, Any]:
    """
    Render delayed video pack from Lightsail-bundled OHLCV JSON with ZERO exchange API calls.
    Supports three separated modes:
      - `yt_short_1coin` (1 coin >= 12h, 30m spacing): Renders 2K 9:16 Capture Short -> YouTube ONLY
        (ZERO Operator DM MP4 per 구성 A, ZERO Free Channel video).
      - `x_2coin` (legacy 2 coins): Disabled by default (replaced by 4:5 X cards).
      - `yt_4coin` (legacy 16:9 4-coin pack rollback): Renders 4 clips -> YouTube ONLY.
    """
    os.environ["BCS_NO_EXCHANGE_API"] = "1"

    with open(payload_path, "r", encoding="utf-8") as f:
        payload = json.load(f)
    raw_items: List[Dict[str, Any]] = list(payload.get("items") or [])
    mode = str(payload.get("mode") or ("x_2coin" if len(raw_items) == 2 else ("yt_short_1coin" if len(raw_items) == 1 else "yt_4coin"))).lower().strip()
    is_x_mode = (mode == "x_2coin")
    vid_fmt = str(payload.get("video_format") or get_yt_video_format()).strip().lower()
    if mode == "yt_short_1coin" or (not is_x_mode and len(raw_items) == 1 and vid_fmt == "shorts_2k"):
        return render_capture_short_1coin(payload)

    import api as _api_mod
    import video_signal as _vs_mod
    import video_signal_v2 as _v2_mod
    from video_signal_v2 import generate_signal_chart_video_bytes_v2

    req_count = 2 if is_x_mode else 4
    items = raw_items[:req_count]
    batch_id = str(payload.get("batch_id") or ("X2" if is_x_mode else "BATCH"))
    if len(items) < req_count:
        raise ValueError(f"Batch payload ({mode}) requires {req_count} items, found {len(items)}")

    os.makedirs(TMP_VIDEOS_DIR, exist_ok=True)
    os.makedirs(TMP_CHARTS_DIR, exist_ok=True)

    # Block ANY live exchange API calls during GitHub Actions rendering by serving ONLY bundled candles
    # anchored at each signal's exact detected_at timestamp (including REAL 4H candles — zero synthetic distortion!).
    candle_store: Dict[Tuple[str, str], pd.DataFrame] = {}
    for it in items:
        sym = str(it.get("symbol") or "").upper()
        det_ts = int(to_float(it.get("detected_at"), 0))
        df_15m = _slice_df_to_detection(_candles_json_to_df(it.get("candles_15m") or []), det_ts, min_rows=20)
        df_1h = _slice_df_to_detection(_candles_json_to_df(it.get("candles_1h") or []), det_ts, min_rows=12)
        df_4h = _slice_df_to_detection(_candles_json_to_df(it.get("candles_4h") or []), det_ts, min_rows=8)
        if df_4h.empty or len(df_4h) < 8:
            src_for_4h = df_1h if len(df_1h) >= 16 else df_15m
            res_4h = _resample_ohlcv_df(src_for_4h, 4 * 3600 * 1000)
            if len(res_4h) > len(df_4h):
                df_4h = res_4h
        df_1d = _slice_df_to_detection(_candles_json_to_df(it.get("candles_1d") or []), det_ts, min_rows=8)
        if df_1d.empty or len(df_1d) < 8:
            src_for_1d = df_4h if len(df_4h) >= 12 else df_1h
            res_1d = _resample_ohlcv_df(src_for_1d, 24 * 3600 * 1000)
            if len(res_1d) > len(df_1d):
                df_1d = res_1d
        candle_store[(sym, "15")] = df_15m
        candle_store[(sym, "60")] = df_1h
        candle_store[(sym, "240")] = df_4h
        candle_store[(sym, "D")] = df_1d

    def _bundled_klines(symbol, interval="15", limit=200, **_kw):
        sym = str(symbol or "").upper()
        iv = str(interval or "15").upper()
        df = candle_store.get((sym, iv))
        if df is not None and not df.empty:
            return df.tail(int(limit)).copy()
        return pd.DataFrame()

    def _bundled_load_df(symbol, is_long=False):
        sym = str(symbol or "").upper()
        df = candle_store.get((sym, "60" if is_long else "15"))
        return (df.copy() if df is not None else pd.DataFrame()), ("1H" if is_long else "15m")

    # Monkey-patch exchange fetchers strictly inside this runner process (ZERO exchange API calls!)
    _api_mod.fetch_klines = _bundled_klines
    _api_mod.fetch_binance_klines_direct = _bundled_klines
    _vs_mod.fetch_exact_bybit_klines = _bundled_klines
    _vs_mod._load_signal_chart_df = _bundled_load_df
    _v2_mod.fetch_exact_bybit_klines = _bundled_klines
    _v2_mod._load_signal_chart_df = _bundled_load_df

    uniform_clips: List[str] = []
    seg_specs: List[Tuple[str, float]] = []
    seg_srts: Dict[str, List[Tuple[str, float]]] = {bcp: [] for bcp in YT_SUBTITLE_LOCALES}
    pack_meta_items: List[Dict[str, Any]] = []
    thumb_pack_items: List[Dict[str, Any]] = []
    lead_thumb_path = ""

    for idx, it in enumerate(items, start=1):
        sym = str(it.get("symbol") or "").upper()
        base = sym[:-4] if sym.endswith("USDT") and len(sym) > 4 else sym
        res_dict = {
            "symbol": sym,
            "base_coin": base,
            "price": to_float(it.get("ref_price"), 1.0),
            "entry_price": to_float(it.get("ref_price"), 1.0),
            "entry_low": to_float(it.get("ref_price"), 1.0) * 0.997,
            "entry_high": to_float(it.get("ref_price"), 1.0) * 1.002,
            "stop_price": to_float(it.get("sl_price"), to_float(it.get("ref_price"), 1.0) * 0.94),
            "sl_pct": abs(to_float(it.get("sl_pct"), 6.0)),
            "tps": list(it.get("tps") or []),
            "tp_pcts": list(it.get("tp_pcts") or []),
            "is_long_term": False,
            "track_type": str(it.get("track_id") or "ENGINE"),
            "created_at": int(to_float(it.get("detected_at"), 0)),
            "preserve_ref_price": True,
        }
        v2_out = generate_signal_chart_video_bytes_v2(
            res_dict,
            lang="en",
            out_root=TMP_CHARTS_DIR,
            allow_synthetic_candles=True,
            include_mla_zip=False,
            yt_direct_upload=False,
        )
        if not v2_out or not v2_out.get("video"):
            raise RuntimeError(f"Failed rendering clip {idx} ({sym})")

        raw_p = os.path.join(TMP_VIDEOS_DIR, f"raw_{idx:02d}_{base.lower()}.mp4")
        uni_p = os.path.join(TMP_VIDEOS_DIR, f"clip_{idx:02d}_{base.lower()}.mp4")
        Path(raw_p).write_bytes(v2_out["video"])
        ok_n, err_n = normalize_clip_stream_uniform(raw_p, uni_p)
        if not ok_n:
            raise RuntimeError(f"Stream normalize failed ({sym}): {err_n}")
        os.remove(raw_p)

        dur = float(probe_audio_duration_sec(uni_p, default_sec=to_float(v2_out.get("duration"), 104.0)))
        uniform_clips.append(uni_p)
        seg_specs.append((base, dur))

        if v2_out.get("thumb_bytes") and not lead_thumb_path:
            lead_thumb_path = os.path.join(TMP_CHARTS_DIR, "batch_thumb.png")
            Path(lead_thumb_path).write_bytes(v2_out["thumb_bytes"])

        thumb_pack_items.append({
            "symbol": sym,
            "base_coin": base,
            "exchange": str(it.get("exchange") or "BINANCE").upper(),
            "sector": str((v2_out.get("coin_meta") or {}).get("sector") or "Perpetual Altcoin"),
            "display_tps": v2_out.get("display_tps") or [],
            "icon_b64": v2_out.get("icon_b64") or "",
        })

        if not is_x_mode:
            rec_path = str(v2_out.get("recipe_path") or "")
            rec_loaded = json.loads(Path(rec_path).read_text(encoding="utf-8")) if rec_path and os.path.exists(rec_path) else {}
            segs = list(rec_loaded.get("segments") or [])
            for bcp in YT_SUBTITLE_LOCALES:
                ikey = yt_bcp47_to_internal_key(bcp)
                srt_txt = relabel_non_advisory_copy(build_srt_text_from_segments(segs, lang=ikey)) if segs else ""
                seg_srts[bcp].append((srt_txt, dur))
            pack_meta_items.append({**res_dict, "display_tps": v2_out.get("display_tps") or []})

    # Render multi-coin pack thumbnail showing ALL coins in the pack (2-coin X / 4-coin YT) with official logos
    if thumb_pack_items:
        pack_thumb_path = os.path.join(TMP_CHARTS_DIR, f"pack_{len(thumb_pack_items)}coin_thumb.png")
        try:
            pack_thumb_html = relabel_non_advisory_copy(
                render_capture_pack_thumbnail_html(thumb_pack_items, lang="en")
            )
            if render_thumbnail_png_from_html(pack_thumb_html, pack_thumb_path):
                lead_thumb_path = pack_thumb_path
        except Exception as thumb_exc:
            print(f"[render_batch_video_runner] multi-coin pack thumb fallback: {thumb_exc}")

    token = str(os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    admin_id = str(os.getenv("ADMIN_TELEGRAM_ID") or "").strip()
    op_token, op_chat_id = resolve_operator_target(token, admin_id)
    op_dm_enabled = str(os.getenv("OPERATOR_DM_ENABLED", "true") or "true").strip().lower() not in ("0", "false", "no", "off")
    send_detection_video = str(os.getenv("TELEGRAM_SEND_DETECTION_VIDEO", "false") or "false").strip().lower() in ("1", "true", "yes", "on")
    free_ch_url = str(os.getenv("FREE_CHANNEL_URL") or "").strip()

    # MODE A: X 2-Coin Pack -> Disabled for Operator DM by default (`TELEGRAM_SEND_DETECTION_VIDEO=false`;
    # replaced by 4:5 PNG capture cards in render_x_card_runner.py). YouTube 4-Coin Mode B stays 100% untouched!
    if is_x_mode:
        x_out = os.path.join(TMP_VIDEOS_DIR, "x_part1.mp4")
        ok_x, err_x = concat_mp4_lossless_copy(uniform_clips[:2], x_out)
        if not ok_x:
            raise RuntimeError(f"Lossless -c copy failed for x_part1.mp4: {err_x}")
        total_dur = sum(d for _, d in seg_specs[:2])
        ensure_mp4_under_max_bytes(
            x_out,
            total_dur,
            max_bytes=int(getattr(cfg, "X_CAPTURE_TELEGRAM_MAX_BYTES", 46 * 1024 * 1024)),
        )
        op_sent = False
        if send_detection_video and op_dm_enabled and op_token and op_chat_id:
            dm_spec = build_operator_part_dm_spec(
                items[:2], 1, batch_id, "", free_ch_url, delay_hours=12, total_parts=1
            )
            if lead_thumb_path:
                _tg_send_photo(op_token, op_chat_id, lead_thumb_path, caption=dm_spec["thumb_caption"])
            op_sent = _tg_send_video(
                op_token,
                op_chat_id,
                x_out,
                caption=dm_spec["video_caption"],
                reply_markup=dm_spec["x_reply_markup"],
            )
        else:
            print("[render_batch_video_runner] Skipped Operator DM detection video (TELEGRAM_SEND_DETECTION_VIDEO=false)")
        return {"ok": True, "mode": "x_2coin", "batch_id": batch_id, "youtube_url": "", "operator_video_sent": op_sent, "outputs": {"x_part1": x_out}}

    # MODE B: YouTube 4-Coin Pack (each coin >= 360m) -> YouTube Data API ONLY (ZERO Free Channel video!)
    yt_out = os.path.join(TMP_VIDEOS_DIR, "youtube_batch.mp4")
    ok_yt, err_yt = concat_mp4_lossless_copy(uniform_clips[:4], yt_out)
    if not ok_yt:
        raise RuntimeError(f"Lossless -c copy failed for youtube_batch.mp4: {err_yt}")

    merged_srts: Dict[str, str] = {}
    for bcp in YT_SUBTITLE_LOCALES:
        txt = merge_srt_texts_with_offsets(seg_srts[bcp])
        if txt.strip():
            sp = os.path.join(TMP_CHARTS_DIR, f"sub_{yt_bcp47_to_internal_key(bcp)}.srt")
            Path(sp).write_text(txt, encoding="utf-8")
            merged_srts[bcp] = sp

    chapters = build_pack_chapters(seg_specs)
    yt_mode = youtube_uploader.get_yt_locale_mode()
    active_locs = get_active_yt_localization_locales(yt_mode)
    raw_meta = build_capture_pack_youtube_meta_dict(pack_meta_items, chapters, langs=["en"] + list(active_locs))
    clean_meta = {
        lc: {
            **blk,
            "title": relabel_non_advisory_copy(blk.get("title", "")),
            "description": relabel_non_advisory_copy(blk.get("description", "")),
        }
        for lc, blk in raw_meta.items()
    }
    meta_payload = build_youtube_meta_i18n_json_payload(
        upload_key=batch_id,
        symbol=f"PACK4_{'_'.join(b for b, _ in seg_specs)}",
        video_path=yt_out,
        thumbnail_path=lead_thumb_path,
        meta_by_lang=clean_meta,
        subtitle_paths_by_lang=merged_srts,
        locale_mode=yt_mode,
        upload_category="capture",
    )
    meta_json_p = write_youtube_meta_i18n_json(meta_payload, os.path.join(TMP_CHARTS_DIR, "youtube_meta_i18n.json"))
    yt_res = youtube_uploader.upload_from_meta_json(meta_json_p, cleanup_temp_files=False)
    yt_url = f"https://youtu.be/{yt_res['video_id']}" if yt_res.get("ok") and yt_res.get("video_id") else ""
    return {"ok": True, "mode": "yt_4coin", "batch_id": batch_id, "youtube_url": yt_url, "outputs": {"youtube_batch": yt_out}}


def main():
    parser = argparse.ArgumentParser(description="GitHub Private Actions Lossless 4-Coin Batch Renderer")
    parser.add_argument("--payload", default="queue/batch_payload.json")
    args = parser.parse_args()
    try:
        res = render_batch_from_payload(args.payload)
        print(f"[render_batch_video_runner] done: {youtube_uploader.sanitize_log(json.dumps(res, ensure_ascii=False))}")
    finally:
        for d in (TMP_VIDEOS_DIR, TMP_CHARTS_DIR):
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    main()
