#!/usr/bin/env python3
"""
GitHub Private Actions Weekly `Top 2 + SL 2` Native 16:9 Video Renderer (ZERO Exchange API Calls).

Reads Lightsail-bundled `queue/weekly_payload.json`, renders a clean 16:9 1920x1080 MP4 displaying
ONLY `7D Peak Move Avg (%)` and `Avg SL (%)` (STRICTLY NO sample count, N=, or win rate),
uploads to `FREE_CHANNEL_ID` via `sendVideo` (`disable_notification=False`) with CTA button,
and removes all temporary artifacts.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List

import requests

from dispatch_weekly_review import (
    assert_no_forbidden_weekly_metrics,
    build_weekly_review_caption,
    compute_signal_peak_pct,
    compute_signal_sl_pct,
)
from post_templates import build_x_intent_reply_markup
from render_batch_video_runner import resolve_operator_target

TMP_VIDEOS_DIR = "tmp_videos"
TMP_CHARTS_DIR = "tmp_charts"


def build_weekly_overlay_html(payload: Dict[str, Any]) -> str:
    """Build 1920x1080 dark-mode 16:9 summary card HTML strictly compliant with Non-Advisory rules."""
    date_str = str(payload.get("date_str") or "")
    metrics = payload.get("metrics") or {}
    peak_disp = str(metrics.get("peak_move_avg_7d_display") or "+0.0%")
    sl_disp = str(metrics.get("avg_sl_display") or "N/A (0 SL Hits)")
    top2 = list(payload.get("top2") or [])[:2]
    sl2 = list(payload.get("sl2") or [])[:2]

    top_cards = "".join(
        f'<div class="item win"><div class="sym">${html.escape(str(s.get("symbol", "")))}</div>'
        f'<div class="val">7D Peak Move: +{compute_signal_peak_pct(s):.1f}%</div></div>'
        for s in top2
    ) or '<div class="item">No peak logs</div>'

    sl_cards = "".join(
        f'<div class="item sl"><div class="sym">${html.escape(str(s.get("symbol", "")))}</div>'
        f'<div class="val">Invalidation Ref (SL): {compute_signal_sl_pct(s):.1f}%</div></div>'
        for s in sl2
    ) or '<div class="item">No SL hits</div>'

    html_doc = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8"><style>
body{{margin:0;width:1920px;height:1080px;background:#0b0f17;color:#e6edf7;font-family:sans-serif;display:flex;flex-direction:column;justify-content:space-between;padding:70px 90px;box-sizing:border-box;}}
.hdr{{display:flex;justify-content:space-between;align-items:center;border-bottom:2px solid #1f2a3d;padding-bottom:24px;}}
.title{{font-size:52px;font-weight:800;color:#38bdf8;}}
.date{{font-size:32px;color:#8a9bb5;}}
.metrics{{display:grid;grid-template-columns:1fr 1fr;gap:36px;margin:28px 0;}}
.mbox{{background:#131a26;border:2px solid #1f2a3d;border-radius:20px;padding:34px 40px;}}
.mlbl{{font-size:28px;color:#8a9bb5;margin-bottom:10px;}}
.mval{{font-size:66px;font-weight:900;}}
.mval.g{{color:#22c55e;}} .mval.r{{color:#ef4444;}}
.cols{{display:grid;grid-template-columns:1fr 1fr;gap:36px;flex:1;}}
.col{{background:#131a26;border:1px solid #1f2a3d;border-radius:20px;padding:32px;}}
.col h2{{margin:0 0 22px;font-size:34px;color:#e6edf7;}}
.item{{background:#0d131d;border-radius:14px;padding:24px;margin-bottom:18px;border-left:6px solid #38bdf8;}}
.item.win{{border-left-color:#22c55e;}} .item.sl{{border-left-color:#ef4444;}}
.sym{{font-size:36px;font-weight:800;}} .val{{font-size:30px;color:#cbd5e1;margin-top:8px;}}
.foot{{text-align:center;color:#8a9bb5;font-size:24px;padding-top:20px;}}
</style></head><body>
<div class="hdr"><div class="title">BCS Bull Engine · Weekly Technical Review — Top 2 + SL 2</div><div class="date">{html.escape(date_str)} · @bcs_scn</div></div>
<div class="metrics">
  <div class="mbox"><div class="mlbl">7D Peak Move Avg (%)</div><div class="mval g">{html.escape(peak_disp)}</div></div>
  <div class="mbox"><div class="mlbl">Avg SL (%)</div><div class="mval r">{html.escape(sl_disp)}</div></div>
</div>
<div class="cols">
  <div class="col"><h2>Top 2 Peak Moves</h2>{top_cards}</div>
  <div class="col"><h2>2 Invalidation Reviews (SL)</h2>{sl_cards}</div>
</div>
<div class="foot">@bcs_scn · Automated 7-day technical scanner log across Binance &amp; Bybit Exclusive. Objective metrics only — Not financial advice.</div>
</body></html>"""
    assert_no_forbidden_weekly_metrics(html_doc)
    return html_doc


def render_weekly_mp4(payload: Dict[str, Any], out_mp4: str) -> str:
    """Render 1920x1080 16:9 MP4 from static HTML card via Playwright + FFmpeg (ZERO exchange API calls)."""
    from playwright.sync_api import sync_playwright

    os.makedirs(TMP_CHARTS_DIR, exist_ok=True)
    os.makedirs(os.path.dirname(os.path.abspath(out_mp4)), exist_ok=True)
    html_path = os.path.join(TMP_CHARTS_DIR, "weekly_card.html")
    png_path = os.path.join(TMP_CHARTS_DIR, "weekly_card.png")
    Path(html_path).write_text(build_weekly_overlay_html(payload), encoding="utf-8")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1920, "height": 1080})
            page.goto(Path(html_path).resolve().as_uri(), wait_until="load")
            page.screenshot(path=png_path, full_page=False)
        finally:
            browser.close()

    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-loop", "1", "-t", "18", "-i", png_path,
        "-f", "lavfi", "-t", "18", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-r", "30",
        "-c:a", "aac", "-b:a", "128k", "-shortest", "-movflags", "+faststart",
        out_mp4,
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    if r.returncode != 0 or not os.path.exists(out_mp4):
        raise RuntimeError(f"FFmpeg weekly render failed: {(r.stderr or '')[:240]}")
    return out_mp4


def build_weekly_x_main_post(payload: Dict[str, Any]) -> str:
    """Build strictly Non-Advisory, 0-link English X post for Sunday Weekly Top 2 + SL 2 video."""
    date_str = str(payload.get("date_str") or "")
    metrics = payload.get("metrics") or {}
    peak_disp = str(metrics.get("peak_move_avg_7d_display") or "+0.0%")
    sl_disp = str(metrics.get("avg_sl_display") or "N/A (0 SL Hits)")
    top2 = list(payload.get("top2") or [])[:2]
    sl2 = list(payload.get("sl2") or [])[:2]

    top_str = ", ".join(
        f"${str(s.get('symbol') or '').replace('USDT', '').upper()} (+{compute_signal_peak_pct(s):.1f}%)"
        for s in top2
    ) or "None logged"
    sl_str = ", ".join(
        f"${str(s.get('symbol') or '').replace('USDT', '').upper()} ({compute_signal_sl_pct(s):.1f}%)"
        for s in sl2
    ) or "0 SL Hits"

    post = (
        f"📊 Weekly Technical Review — Top 2 & SL 2 ({date_str})\n\n"
        f"• 7D Peak Move Avg: {peak_disp}\n"
        f"• Avg SL: {sl_disp}\n"
        f"• Top 2 Peak Moves: {top_str}\n"
        f"• Invalidation Reviews (SL): {sl_str}\n\n"
        "#Crypto #Altcoins\n\n"
        "Automated 7-day technical scanner log only. Not financial advice (NFA)."
    )
    assert_no_forbidden_weekly_metrics(post)
    return post


def run_weekly_render_and_post(payload_path: str) -> Dict[str, Any]:
    """
    Option 1-A Sunday Weekly Pipeline:
      1. Render 16:9 weekly Top 2 + SL 2 MP4 and send to Operator DM ONLY (for X posting).
      2. Post clean text summary + Pay Bot CTA button ONLY (`sendMessage`, ZERO video) to Free Channel.
    """
    with open(payload_path, "r", encoding="utf-8") as f:
        payload = json.load(f)

    os.makedirs(TMP_VIDEOS_DIR, exist_ok=True)
    out_mp4 = os.path.join(TMP_VIDEOS_DIR, f"weekly_{payload.get('date_str', 'review')}.mp4")
    render_weekly_mp4(payload, out_mp4)

    bot_user = str(os.getenv("BOT_USERNAME") or "").lstrip("@").strip()
    caption, reply_markup = build_weekly_review_caption(
        payload.get("metrics") or {},
        payload.get("top2") or [],
        payload.get("sl2") or [],
        bot_username=bot_user,
        date_label=str(payload.get("date_str") or ""),
    )

    token = str(os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    admin_id = str(os.getenv("ADMIN_TELEGRAM_ID") or "").strip()
    op_token, op_chat_id = resolve_operator_target(token, admin_id)
    op_dm_enabled = str(os.getenv("OPERATOR_DM_ENABLED", "true") or "true").strip().lower() not in ("0", "false", "no", "off")
    free_ch_id = str(os.getenv("FREE_CHANNEL_ID") or "").strip()

    operator_video_sent = False
    if op_dm_enabled and op_token and op_chat_id:
        x_post = build_weekly_x_main_post(payload)
        x_markup = build_x_intent_reply_markup(x_post, button_label="🚀 X(트위터)에 주간 리뷰 영문 원문 입력하기")
        with open(out_mp4, "rb") as vf:
            resp_op = requests.post(
                f"https://api.telegram.org/bot{op_token}/sendVideo",
                data={
                    "chat_id": op_chat_id,
                    "caption": f"🎬 [X 주간 리뷰 Top 2 + SL 2] ({payload.get('date_str', '')})",
                    "disable_notification": "false",
                    "supports_streaming": "true",
                    "reply_markup": json.dumps(x_markup, ensure_ascii=False),
                },
                files={"video": (os.path.basename(out_mp4), vf, "video/mp4")},
                timeout=120,
            )
            operator_video_sent = resp_op.status_code == 200

    # Option 1-A + A-1: Free Channel receives clean text summary + Pay Bot CTA ONLY (protect_content=True, ZERO video uploads)
    free_text_sent = False
    if token and free_ch_id:
        resp_free = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={
                "chat_id": free_ch_id,
                "text": caption,
                "parse_mode": "HTML",
                "protect_content": True,
                "disable_web_page_preview": True,
                "disable_notification": False,
                "reply_markup": reply_markup,
            },
            timeout=15,
        )
        free_text_sent = resp_free.status_code == 200

    return {
        "ok": True,
        "video": out_mp4,
        "operator_video_sent": operator_video_sent,
        "free_text_sent": free_text_sent,
        "sent": free_text_sent or operator_video_sent,
    }


def main():
    parser = argparse.ArgumentParser(description="GitHub Private Actions Weekly Top 2 + SL 2 Renderer")
    parser.add_argument("--payload", default="queue/weekly_payload.json")
    args = parser.parse_args()
    try:
        res = run_weekly_render_and_post(args.payload)
        print(f"[render_weekly_review_runner] done: {json.dumps(res, ensure_ascii=False)}")
    finally:
        for d in (TMP_VIDEOS_DIR, TMP_CHARTS_DIR):
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    main()
