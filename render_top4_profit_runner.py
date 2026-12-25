#!/usr/bin/env python3
"""
Public Media Renderer — TOP 4 Profit Trailing Replay 16:9 Video Renderer (ZERO Exchange API Calls).

Reads Lightsail-bundled `queue/top4_profit_payload.json` (4 newly CLOSED profit signals with
bundled 15m/1H OHLCV candles from detection -> peak -> close, `track_id="ENGINE"`):
  1. Renders 5 crisp 1920x1080 dark-mode slides (Cover + 4 real-chart coin replays) via Playwright.
  2. Synthesizes English voiceover via Edge-TTS (with safe silent AAC fallback) and encodes
     a uniform 16:9 1920x1080 30fps H.264/AAC MP4 (`top4_profit_replay.mp4`) + 1280x720 thumbnail.
  3. Sends Thumbnail + Video (with X intent auto-fill button, 0 links in X main post, ZERO Rumble)
     directly to Operator DM (`@an_roro_bot`).
  4. Optionally uploads to YouTube when `YT_AUTO_UPLOAD_ENABLED=true` (zero-TP metadata,
     Telegram Free Review Channel link ONLY).
  5. Cleans all temporary files in `finally:`.

Strict Compliance:
  - ZERO `TP`, `TP1–TP5`, `Take Profit`, `Target`, `Win Rate`, `Buy/Sell`, `Track A–H`.
  - Official watermark & handle: `@bcs_scn`.
"""

from __future__ import annotations

import argparse
import asyncio
import html
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

import youtube_uploader
from config import to_float
from copy_master import FREE_TELEGRAM_URL, build_youtube_meta_i18n_json_payload, write_youtube_meta_i18n_json
from post_templates import build_x_intent_reply_markup, fmt_price
from render_batch_video_runner import (
    _tg_send_photo,
    _tg_send_video,
    relabel_non_advisory_copy,
    resolve_operator_target,
)
from video_assets_3d import BRAND_NAME, EN_TTS_RATE, EN_TTS_VOICE, WATERMARK_HANDLE

TMP_VIDEOS_DIR = "tmp_videos"
TMP_CHARTS_DIR = "tmp_charts"

FORBIDDEN_TOP4_RE = re.compile(
    r"\bTP\s*[1-5]?\b|take[\s-]*profit|\bwin[\s-]*rate\b|\btrack\s*[a-h]\b|\btrack_[a-h]\b",
    re.IGNORECASE,
)


def assert_top4_compliant(text: str) -> str:
    """Guarantee ZERO TP / Take Profit / Win Rate / Track A–H leaks in any rendered frame or copy."""
    m = FORBIDDEN_TOP4_RE.search(str(text or ""))
    if m:
        raise ValueError(f"Non-compliant term detected in TOP4 profit output: {m.group(0)!r}")
    return str(text or "")


def _fmt_signed(v: float) -> str:
    n = to_float(v, 0.0)
    return f"+{n:.1f}%" if n >= 0 else f"{n:.1f}%"


def _build_replay_chart_svg(item: Dict[str, Any]) -> str:
    """Build crisp 1180x560 SVG candlestick chart from bundled 15m/1H candles (detection -> peak -> close)."""
    raw = list(item.get("candles_15m") or [])
    if len(raw) < 8:
        raw = list(item.get("candles_1h") or [])
    raw = raw[-140:]

    ref_p = max(to_float(item.get("ref_price"), 1.0), 1e-12)
    sl_p = to_float(item.get("sl_price"), ref_p * 0.94)
    peak_p = to_float(item.get("peak_price_7d"), ref_p * 1.15)
    close_p = to_float(item.get("close_price"), ref_p * 1.08)
    det_ms = int(to_float(item.get("detected_at"), 0)) * 1000
    levels = list(item.get("levels") or [])[:5]
    hi_lvl = int(to_float(item.get("highest_level_reached"), 0))

    W, H = 1180, 560
    pad_l, pad_r, pad_t, pad_b = 20, 118, 34, 34
    plot_w = W - pad_l - pad_r
    plot_h = H - pad_t - pad_b

    if not raw:
        return (
            f'<svg viewBox="0 0 {W} {H}" width="{W}" height="{H}" xmlns="http://www.w3.org/2000/svg">'
            f'<rect width="{W}" height="{H}" rx="16" fill="#060d1b" stroke="#1b2c4a" stroke-width="2"/>'
            f'<text x="{W//2}" y="{H//2}" text-anchor="middle" fill="#7c93b5" font-size="26" font-family="monospace">'
            f'Ref {html.escape(fmt_price(ref_p))} → Peak {html.escape(fmt_price(peak_p))} → Close {html.escape(fmt_price(close_p))}'
            f'</text></svg>'
        )

    highs = [to_float(c[2], ref_p) for c in raw]
    lows = [to_float(c[3], ref_p) for c in raw]
    min_p = min(min(lows), ref_p, sl_p if sl_p > 0 else ref_p, close_p)
    max_p = max(max(highs), ref_p, peak_p, close_p)
    for idx_lv, lv in enumerate(levels, start=1):
        lp = to_float(lv.get("price"), 0.0)
        if lp > 0 and idx_lv <= max(1, hi_lvl):
            max_p = max(max_p, lp)
            min_p = min(min_p, lp)
    span = max(max_p - min_p, abs(ref_p) * 0.04, 1e-12)
    min_p -= span * 0.08
    max_p += span * 0.10

    def to_y(px: float) -> float:
        return pad_t + ((max_p - px) / (max_p - min_p)) * plot_h

    n = len(raw)
    step = plot_w / max(n, 1)
    bw = max(2.2, min(10.0, step * 0.64))

    parts: List[str] = [
        f'<svg viewBox="0 0 {W} {H}" width="{W}" height="{H}" xmlns="http://www.w3.org/2000/svg">',
        f'<rect width="{W}" height="{H}" rx="16" fill="#060d1b" stroke="#1b2c4a" stroke-width="2"/>',
    ]
    # Subtle horizontal grid
    for g in range(5):
        gy = pad_t + (plot_h / 4.0) * g
        parts.append(f'<line x1="{pad_l}" y1="{gy:.1f}" x2="{W - pad_r}" y2="{gy:.1f}" stroke="#13223b" stroke-width="1"/>')

    # Reference & cleared resistance horizontal levels
    def _hline(px: float, col: str, lbl: str, dash: str = "6 4") -> None:
        if px <= 0:
            return
        y = to_y(px)
        if y < pad_t - 6 or y > H - pad_b + 6:
            return
        parts.append(
            f'<line x1="{pad_l}" y1="{y:.1f}" x2="{W - pad_r}" y2="{y:.1f}" '
            f'stroke="{col}" stroke-width="1.8" stroke-dasharray="{dash}" opacity="0.88"/>'
        )
        parts.append(
            f'<rect x="{W - pad_r + 6}" y="{y - 12:.1f}" width="104" height="24" rx="6" fill="{col}" opacity="0.18"/>'
        )
        parts.append(
            f'<text x="{W - pad_r + 12}" y="{y + 5:.1f}" fill="{col}" font-size="14" font-weight="700" font-family="monospace">'
            f'{html.escape(lbl)}</text>'
        )

    _hline(sl_p, "#ff4d6d", "SL", "4 4")
    _hline(ref_p, "#cbd5e1", "REF", "5 4")
    for idx_lv, lv in enumerate(levels, start=1):
        if idx_lv <= max(1, hi_lvl):
            lbl = str(lv.get("label") or f"R{idx_lv}")
            _hline(to_float(lv.get("price"), 0.0), "#00ff9d" if idx_lv <= hi_lvl else "#38bdf8", lbl, "6 4")

    # Candlesticks + locate detection & peak indices
    det_idx = 0
    best_det_diff = float("inf")
    peak_idx = 0
    best_high = -1.0
    for i, c in enumerate(raw):
        ts_i = int(to_float(c[0], 0))
        o_i, h_i, l_i, cl_i = to_float(c[1]), to_float(c[2]), to_float(c[3]), to_float(c[4])
        if det_ms > 0:
            diff = abs(ts_i - det_ms)
            if diff < best_det_diff:
                best_det_diff = diff
                det_idx = i
        if h_i > best_high:
            best_high = h_i
            peak_idx = i
        x = pad_l + i * step + step * 0.5
        up = cl_i >= o_i
        col = "#00ff9d" if up else "#ff4d6d"
        yh, yl, yo, yc = to_y(h_i), to_y(l_i), to_y(o_i), to_y(cl_i)
        top = min(yo, yc)
        bh = max(1.6, abs(yc - yo))
        parts.append(f'<line x1="{x:.1f}" y1="{yh:.1f}" x2="{x:.1f}" y2="{yl:.1f}" stroke="{col}" stroke-width="1.4"/>')
        parts.append(f'<rect x="{x - bw/2:.1f}" y="{top:.1f}" width="{bw:.1f}" height="{bh:.1f}" fill="{col}" rx="1"/>')

    # Highlight DETECT and PEAK markers
    dx = pad_l + det_idx * step + step * 0.5
    dy = to_y(ref_p)
    parts.append(f'<circle cx="{dx:.1f}" cy="{dy:.1f}" r="7" fill="#38bdf8" stroke="#020611" stroke-width="2"/>')
    parts.append(
        f'<text x="{min(W - pad_r - 90, max(pad_l + 6, dx - 30)):.1f}" y="{min(H - pad_b - 6, dy + 24):.1f}" '
        f'fill="#38bdf8" font-size="15" font-weight="800" font-family="monospace">DETECT</text>'
    )

    px_x = pad_l + peak_idx * step + step * 0.5
    px_y = to_y(best_high if best_high > 0 else peak_p)
    parts.append(f'<circle cx="{px_x:.1f}" cy="{px_y:.1f}" r="8" fill="#00ff9d" stroke="#020611" stroke-width="2"/>')
    peak_disp_pct = max(0.0, to_float(item.get("peak_pct_7d"), 0.0))
    parts.append(
        f'<text x="{min(W - pad_r - 125, max(pad_l + 6, px_x - 42)):.1f}" y="{max(pad_t + 16, px_y - 12):.1f}" '
        f'fill="#00ff9d" font-size="16" font-weight="900" font-family="monospace">PEAK +{peak_disp_pct:.1f}%</text>'
    )
    parts.append("</svg>")
    return "".join(parts)


def build_top4_cover_html(payload: Dict[str, Any]) -> str:
    """Build 1920x1080 dark-mode Cover / Thumbnail card for TOP 4 Profit Trailing Replay (ZERO TP, @bcs_scn)."""
    date_str = str(payload.get("date_str") or "")
    items = list(payload.get("items") or [])[:4]
    avg_peak = sum(to_float(it.get("peak_pct_7d"), 0.0) for it in items) / max(len(items), 1)

    cards_html = []
    for rank, it in enumerate(items, start=1):
        sym = str(it.get("symbol") or "").upper()
        exch = "Bybit Excl" if str(it.get("exchange") or "").upper() == "BYBIT_EXCLUSIVE" else "Binance"
        ch = "SWING" if str(it.get("channel_type") or "").upper() == "SWING" else "SHORT-TERM"
        peak_pct = to_float(it.get("peak_pct_7d"), 0.0)
        close_pct = to_float(it.get("close_move_pct"), 0.0)
        hi_lv = int(to_float(it.get("highest_level_reached"), 0))
        zone_txt = f"R{hi_lv} Cleared" if hi_lv > 0 else "Structure Move"
        cards_html.append(
            f'<div class="card">'
            f'  <div class="rank">#{rank} · {html.escape(ch)} · {html.escape(exch)}</div>'
            f'  <div class="sym">${html.escape(sym)}</div>'
            f'  <div class="peak">+{peak_pct:.1f}% <span class="lbl">PEAK MOVE</span></div>'
            f'  <div class="meta">Close: {html.escape(_fmt_signed(close_pct))} &nbsp;·&nbsp; {html.escape(zone_txt)}</div>'
            f'  <div class="px">Ref {html.escape(fmt_price(it.get("ref_price")))} → Peak {html.escape(fmt_price(it.get("peak_price_7d")))}</div>'
            f'</div>'
        )

    doc = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8"><style>
*{{box-sizing:border-box;margin:0;padding:0;}}
body{{width:1920px;height:1080px;background:radial-gradient(circle at 18% 12%,#102549 0%,#060c18 55%,#030712 100%);color:#e6edf7;font-family:'Segoe UI',system-ui,sans-serif;padding:58px 76px;display:flex;flex-direction:column;justify-content:space-between;}}
.hdr{{display:flex;justify-content:space-between;align-items:flex-end;border-bottom:2px solid rgba(0,229,255,0.28);padding-bottom:24px;}}
.kicker{{font-family:monospace;font-size:22px;font-weight:800;letter-spacing:0.14em;color:#00e5ff;text-transform:uppercase;margin-bottom:8px;}}
.title{{font-size:60px;font-weight:900;letter-spacing:-0.01em;color:#f8fafc;}}
.title span{{color:#00ff9d;}}
.badge-r{{text-align:right;font-family:monospace;}}
.handle{{font-size:32px;font-weight:900;color:#00e5ff;}}
.date{{font-size:24px;color:#8fa3bf;margin-top:6px;}}
.avg-bar{{display:flex;align-items:center;justify-content:space-between;background:rgba(0,255,157,0.09);border:2px solid rgba(0,255,157,0.42);border-radius:18px;padding:22px 34px;margin:24px 0;}}
.avg-lbl{{font-size:28px;font-weight:700;color:#cbd5e1;}}
.avg-val{{font-family:monospace;font-size:52px;font-weight:900;color:#00ff9d;}}
.grid{{display:grid;grid-template-columns:1fr 1fr;gap:28px;flex:1;}}
.card{{background:linear-gradient(180deg,rgba(12,24,48,0.95),rgba(7,15,31,0.95));border:2px solid rgba(0,229,255,0.26);border-left:8px solid #00ff9d;border-radius:20px;padding:28px 34px;display:flex;flex-direction:column;justify-content:space-between;}}
.rank{{font-family:monospace;font-size:20px;font-weight:700;color:#38bdf8;letter-spacing:0.06em;}}
.sym{{font-family:monospace;font-size:48px;font-weight:900;color:#ffffff;margin-top:6px;}}
.peak{{font-family:monospace;font-size:56px;font-weight:900;color:#00ff9d;margin-top:4px;}}
.peak .lbl{{font-size:22px;color:#94a3b8;font-weight:700;vertical-align:middle;margin-left:8px;}}
.meta{{font-size:24px;font-weight:700;color:#e2e8f0;margin-top:8px;}}
.px{{font-family:monospace;font-size:21px;color:#8fa3bf;margin-top:6px;}}
.foot{{display:flex;justify-content:space-between;font-family:monospace;font-size:21px;color:#8fa3bf;padding-top:18px;border-top:1px solid rgba(148,163,184,0.18);}}
</style></head><body>
<div class="hdr">
  <div>
    <div class="kicker">🐂 {html.escape(BRAND_NAME)} BULL ENGINE · CLOSED STRUCTURE REPLAY</div>
    <div class="title">TOP 4 <span>TRAILING REPLAY</span></div>
  </div>
  <div class="badge-r">
    <div class="handle">{html.escape(WATERMARK_HANDLE)}</div>
    <div class="date">{html.escape(date_str)} · Binance &amp; Bybit Excl</div>
  </div>
</div>
<div class="avg-bar">
  <div class="avg-lbl">4-Coin Average Peak Expansion (Closed Trailing Structures)</div>
  <div class="avg-val">+{avg_peak:.1f}%</div>
</div>
<div class="grid">{''.join(cards_html)}</div>
<div class="foot">
  <span>Official Channel &amp; Handle: {html.escape(WATERMARK_HANDLE)}</span>
  <span>Objective closed technical scan archive · Not financial advice (NFA)</span>
</div>
</body></html>"""
    return assert_top4_compliant(doc)


def build_top4_coin_slide_html(item: Dict[str, Any], rank: int, total: int, date_str: str) -> str:
    """Build 1920x1080 individual coin replay slide with real bundled candlestick SVG (ZERO TP, @bcs_scn)."""
    sym = str(item.get("symbol") or "").upper()
    exch = "Bybit Excl" if str(item.get("exchange") or "").upper() == "BYBIT_EXCLUSIVE" else "Binance"
    ch = "SWING & HTF" if str(item.get("channel_type") or "").upper() == "SWING" else "SHORT-TERM"
    sector = str(item.get("sector") or "").strip()
    ref_p = to_float(item.get("ref_price"), 0.0)
    sl_p = to_float(item.get("sl_price"), 0.0)
    peak_p = to_float(item.get("peak_price_7d"), ref_p)
    peak_pct = to_float(item.get("peak_pct_7d"), 0.0)
    close_p = to_float(item.get("close_price"), ref_p)
    close_pct = to_float(item.get("close_move_pct"), 0.0)
    hi_lv = int(to_float(item.get("highest_level_reached"), 0))
    levels = list(item.get("levels") or [])[:5]
    chart_svg = _build_replay_chart_svg(item)

    zone_rows = []
    for idx_lv, lv in enumerate(levels, start=1):
        lbl = str(lv.get("label") or f"R{idx_lv}")
        px = fmt_price(lv.get("price"))
        pct = _fmt_signed(to_float(lv.get("pct"), 0.0))
        hit = idx_lv <= hi_lv
        cls = "zrow hit" if hit else "zrow"
        tag = "CLEARED ✓" if hit else "ZONE"
        zone_rows.append(
            f'<div class="{cls}"><span><b>{html.escape(lbl)}</b> · {html.escape(px)}</span>'
            f'<span class="zpct">{html.escape(pct)} · {tag}</span></div>'
        )
    if not zone_rows:
        zone_rows.append('<div class="zrow hit"><span>Structure Move</span><span class="zpct">CLOSED</span></div>')

    sec_badge = f' · {html.escape(sector)}' if sector else ""
    doc = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8"><style>
*{{box-sizing:border-box;margin:0;padding:0;}}
body{{width:1920px;height:1080px;background:#050b16;color:#e6edf7;font-family:'Segoe UI',system-ui,sans-serif;padding:44px 62px;display:flex;flex-direction:column;justify-content:space-between;}}
.top{{display:flex;justify-content:space-between;align-items:center;border-bottom:2px solid rgba(0,229,255,0.24);padding-bottom:18px;}}
.sym-wrap{{display:flex;align-items:center;gap:18px;}}
.rank-pill{{background:rgba(0,255,157,0.16);border:2px solid #00ff9d;color:#00ff9d;font-family:monospace;font-size:28px;font-weight:900;padding:6px 18px;border-radius:12px;}}
.sym{{font-family:monospace;font-size:52px;font-weight:900;color:#ffffff;}}
.sub{{font-family:monospace;font-size:22px;color:#8fa3bf;margin-left:8px;}}
.wm{{font-family:monospace;font-size:28px;font-weight:900;color:#00e5ff;}}
.main{{display:grid;grid-template-columns:1200px 1fr;gap:34px;align-items:stretch;margin:24px 0;flex:1;}}
.chart-panel{{background:#081224;border:1px solid rgba(0,229,255,0.22);border-radius:20px;padding:18px;display:flex;flex-direction:column;justify-content:space-between;}}
.chart-hdr{{display:flex;justify-content:space-between;font-family:monospace;font-size:20px;color:#94a3b8;margin-bottom:10px;padding:0 6px;}}
.side{{background:linear-gradient(180deg,#0c1830,#071021);border:1px solid rgba(0,229,255,0.24);border-radius:20px;padding:26px 28px;display:flex;flex-direction:column;justify-content:space-between;}}
.kpi-big{{background:rgba(0,255,157,0.10);border:2px solid rgba(0,255,157,0.45);border-radius:16px;padding:20px 22px;}}
.kpi-lbl{{font-family:monospace;font-size:18px;color:#94a3b8;text-transform:uppercase;letter-spacing:0.08em;}}
.kpi-val{{font-family:monospace;font-size:56px;font-weight:900;color:#00ff9d;margin-top:4px;}}
.kv-grid{{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin:16px 0;}}
.kv{{background:#050c19;border:1px solid rgba(148,163,184,0.16);border-radius:12px;padding:12px 14px;}}
.kv .k{{font-size:16px;color:#8fa3bf;font-family:monospace;}}
.kv .v{{font-size:24px;font-weight:800;color:#f8fafc;font-family:monospace;margin-top:4px;}}
.kv .v.g{{color:#00ff9d;}} .kv .v.r{{color:#ff4d6d;}}
.ztitle{{font-family:monospace;font-size:19px;font-weight:800;color:#00e5ff;margin-bottom:8px;letter-spacing:0.06em;}}
.zlist{{display:flex;flex-direction:column;gap:8px;}}
.zrow{{display:flex;justify-content:space-between;background:#050c19;border:1px solid rgba(148,163,184,0.14);border-radius:10px;padding:10px 14px;font-family:monospace;font-size:19px;color:#94a3b8;}}
.zrow.hit{{border-color:rgba(0,255,157,0.45);background:rgba(0,255,157,0.09);color:#e6edf7;}}
.zrow.hit .zpct{{color:#00ff9d;font-weight:800;}}
.foot{{display:flex;justify-content:space-between;font-family:monospace;font-size:20px;color:#8fa3bf;border-top:1px solid rgba(148,163,184,0.18);padding-top:14px;}}
</style></head><body>
<div class="top">
  <div class="sym-wrap">
    <div class="rank-pill">#{rank} / {total}</div>
    <div class="sym">${html.escape(sym)}</div>
    <div class="sub">{html.escape(exch)} · {html.escape(ch)}{sec_badge}</div>
  </div>
  <div class="wm">🐂 {html.escape(BRAND_NAME)} · {html.escape(WATERMARK_HANDLE)}</div>
</div>
<div class="main">
  <div class="chart-panel">
    <div class="chart-hdr">
      <span>REAL CANDLE REPLAY (DETECTION → PEAK → TRAILING CLOSE)</span>
      <span>{html.escape(date_str)}</span>
    </div>
    {chart_svg}
  </div>
  <div class="side">
    <div>
      <div class="kpi-big">
        <div class="kpi-lbl">Peak Expansion from Ref</div>
        <div class="kpi-val">+{peak_pct:.1f}%</div>
      </div>
      <div class="kv-grid">
        <div class="kv"><div class="k">Ref Price</div><div class="v">{html.escape(fmt_price(ref_p))}</div></div>
        <div class="kv"><div class="k">Peak Price</div><div class="v g">{html.escape(fmt_price(peak_p))}</div></div>
        <div class="kv"><div class="k">Trailing Close</div><div class="v g">{html.escape(fmt_price(close_p))} ({html.escape(_fmt_signed(close_pct))})</div></div>
        <div class="kv"><div class="k">Invalidation (SL)</div><div class="v r">{html.escape(fmt_price(sl_p))}</div></div>
      </div>
    </div>
    <div>
      <div class="ztitle">RESISTANCE ZONES CLEARED (R1–R5)</div>
      <div class="zlist">{''.join(zone_rows)}</div>
    </div>
  </div>
</div>
<div class="foot">
  <span>{html.escape(WATERMARK_HANDLE)} · BCS Bull Engine Closed Trailing Replay</span>
  <span>Automated technical scan archive only · Not financial advice (NFA)</span>
</div>
</body></html>"""
    return assert_top4_compliant(doc)


def build_top4_x_main_post(payload: Dict[str, Any]) -> str:
    """Build strictly Non-Advisory, 0-link English X post for TOP 4 Profit Trailing Replay (ZERO TP/Rumble)."""
    date_str = str(payload.get("date_str") or "")
    items = list(payload.get("items") or [])[:4]
    bases = [str(it.get("symbol") or "").replace("USDT", "").upper() for it in items]
    lines = []
    for idx, it in enumerate(items, start=1):
        sym = str(it.get("symbol") or "").upper()
        ex = "Bybit Excl" if str(it.get("exchange") or "").upper() == "BYBIT_EXCLUSIVE" else "Binance"
        peak = to_float(it.get("peak_pct_7d"), 0.0)
        close_p = to_float(it.get("close_move_pct"), 0.0)
        hi_lv = int(to_float(it.get("highest_level_reached"), 0))
        z_str = f" · R{hi_lv} cleared" if hi_lv > 0 else ""
        lines.append(f"{idx}) ${sym} ({ex}) — Peak +{peak:.1f}% | Close {_fmt_signed(close_p)}{z_str}")
    tag1 = f"#{bases[0]}" if bases else "#Crypto"
    post = (
        f"🏁 TOP 4 Closed Trailing Replay ({date_str})\n\n"
        + "\n".join(lines)
        + f"\n\nReal chart replay from detection Ref to trailing close via {WATERMARK_HANDLE}.\n"
        f"{tag1} #Crypto\n\n"
        "Automated technical scan archive only. Not financial advice (NFA)."
    )
    return assert_top4_compliant(post)


def build_top4_youtube_meta(payload: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Build strictly Non-Advisory, zero-TP English YouTube metadata (Telegram-only link)."""
    date_str = str(payload.get("date_str") or "")
    items = list(payload.get("items") or [])[:4]
    bases = [str(it.get("symbol") or "").replace("USDT", "").upper() for it in items]
    top_peak = max((to_float(it.get("peak_pct_7d"), 0.0) for it in items), default=0.0)
    syms_short = " · ".join(f"${b}" for b in bases[:4])
    title = relabel_non_advisory_copy(f"TOP 4 Trailing Replay +{top_peak:.0f}% Peak | {syms_short} | BCS Bull Engine")[:98]
    rows = []
    for idx, it in enumerate(items, start=1):
        sym = str(it.get("symbol") or "").upper()
        peak = to_float(it.get("peak_pct_7d"), 0.0)
        hi_lv = int(to_float(it.get("highest_level_reached"), 0))
        z_txt = f"R{hi_lv} Resistance Cleared" if hi_lv > 0 else "Closed Trailing Structure"
        rows.append(f"{idx}. ${sym} — Peak +{peak:.1f}% ({z_txt})")
    desc = relabel_non_advisory_copy(
        f"BCS Bull Engine ({WATERMARK_HANDLE}) TOP 4 Closed Trailing Structure Replay ({date_str})\n\n"
        + "\n".join(rows)
        + f"\n\nTelegram Free Review Channel: {FREE_TELEGRAM_URL}\n\n"
        "Automated technical scan archive only. Objective price structure & resistance levels — Not financial advice (NFA)."
    )
    assert_top4_compliant(title)
    assert_top4_compliant(desc)
    return {
        "en": {
            "title": title,
            "description": desc,
            "tags": ["Crypto", "Altcoins", "Technical Analysis", "BCS Bull Engine", "Resistance Levels"],
        }
    }


def _synth_tts_en(text: str, out_mp3: str) -> bool:
    """Generate English narration via edge_tts with safe non-fatal fallback."""
    try:
        import edge_tts

        async def _run():
            comm = edge_tts.Communicate(text=text, voice=EN_TTS_VOICE, rate=EN_TTS_RATE)
            await comm.save(out_mp3)

        asyncio.run(_run())
        return os.path.exists(out_mp3) and os.path.getsize(out_mp3) > 512
    except Exception:
        return False


def _render_slide_segment(png_path: str, duration_sec: float, mp3_path: Optional[str], out_mp4: str) -> None:
    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-loop", "1", "-t", f"{duration_sec:.2f}", "-i", png_path,
    ]
    if mp3_path and os.path.exists(mp3_path) and os.path.getsize(mp3_path) > 512:
        cmd.extend(["-i", mp3_path, "-af", "apad", "-shortest"])
    else:
        cmd.extend(["-f", "lavfi", "-t", f"{duration_sec:.2f}", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100", "-shortest"])
    cmd.extend([
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        "-pix_fmt", "yuv420p", "-r", "30",
        "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2",
        "-movflags", "+faststart",
        out_mp4,
    ])
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    if r.returncode != 0 or not os.path.exists(out_mp4):
        raise RuntimeError(f"FFmpeg TOP4 slide encode failed: {(r.stderr or '')[:240]}")


def render_top4_profit_video(payload: Dict[str, Any], out_mp4: str, thumb_png: str) -> Tuple[str, str]:
    """Render 5-slide 1920x1080 16:9 TOP 4 Profit Trailing Replay MP4 + 1280x720 thumbnail."""
    from playwright.sync_api import sync_playwright

    items = list(payload.get("items") or [])[:4]
    date_str = str(payload.get("date_str") or "")
    os.makedirs(TMP_CHARTS_DIR, exist_ok=True)
    os.makedirs(os.path.dirname(os.path.abspath(out_mp4)), exist_ok=True)

    slides: List[Tuple[str, str, float]] = []
    bases_spoken = ", ".join(str(it.get("symbol") or "").replace("USDT", "") for it in items)
    slides.append((
        build_top4_cover_html(payload),
        f"B C S Bull Engine Top 4 closed trailing structure replay. Featured pairs: {bases_spoken}.",
        5.0,
    ))
    for rank, it in enumerate(items, start=1):
        base = str(it.get("symbol") or "").replace("USDT", "").upper()
        peak_pct = to_float(it.get("peak_pct_7d"), 0.0)
        close_pct = to_float(it.get("close_move_pct"), 0.0)
        hi_lv = int(to_float(it.get("highest_level_reached"), 0))
        z_txt = f"clearing resistance zone R {hi_lv}" if hi_lv > 0 else "completing its trailing move"
        narration = (
            f"Number {rank}, {base}, expanded plus {peak_pct:.1f} percent to its peak, "
            f"{z_txt}, before closing the trailing structure at {close_pct:+.1f} percent."
        )
        assert_top4_compliant(narration)
        slides.append((build_top4_coin_slide_html(it, rank, len(items), date_str), narration, 9.0))

    seg_mp4s: List[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1920, "height": 1080})
            for idx, (doc_html, narration, dur_s) in enumerate(slides):
                hp = os.path.join(TMP_CHARTS_DIR, f"top4_slide_{idx}.html")
                pp = os.path.join(TMP_CHARTS_DIR, f"top4_slide_{idx}.png")
                Path(hp).write_text(doc_html, encoding="utf-8")
                page.goto(Path(hp).resolve().as_uri(), wait_until="load")
                page.screenshot(path=pp, full_page=False)
                if idx == 0:
                    shutil.copy2(pp, thumb_png)
                mp3_p = os.path.join(TMP_CHARTS_DIR, f"top4_tts_{idx}.mp3")
                has_tts = _synth_tts_en(narration, mp3_p)
                seg_p = os.path.join(TMP_VIDEOS_DIR, f"top4_seg_{idx}.mp4")
                os.makedirs(TMP_VIDEOS_DIR, exist_ok=True)
                _render_slide_segment(pp, dur_s, mp3_p if has_tts else None, seg_p)
                seg_mp4s.append(seg_p)
        finally:
            browser.close()

    list_txt = f"{out_mp4}.list.txt"
    try:
        with open(list_txt, "w", encoding="utf-8", newline="\n") as lf:
            for sp in seg_mp4s:
                abs_p = os.path.abspath(sp).replace("\\", "/").replace("'", "'\\''")
                lf.write(f"file '{abs_p}'\n")
        r = subprocess.run(
            [
                "ffmpeg", "-y", "-loglevel", "error",
                "-f", "concat", "-safe", "0", "-i", list_txt,
                "-c", "copy", "-movflags", "+faststart",
                out_mp4,
            ],
            capture_output=True,
            text=True,
            timeout=180,
        )
        if r.returncode != 0 or not os.path.exists(out_mp4):
            raise RuntimeError(f"FFmpeg TOP4 concat failed: {(r.stderr or '')[:240]}")
    finally:
        if os.path.exists(list_txt):
            try:
                os.remove(list_txt)
            except Exception:
                pass
    return out_mp4, thumb_png


def run_top4_render_and_deliver(payload_path: str) -> Dict[str, Any]:
    """Render TOP 4 Profit Replay MP4, deliver to Operator DM (@an_roro_bot), and optionally upload to YouTube."""
    with open(payload_path, "r", encoding="utf-8") as f:
        payload = json.load(f)
    items = list(payload.get("items") or [])[:4]
    if len(items) < 1:
        raise ValueError("top4_profit payload has no items")
    pack_id = str(payload.get("pack_id") or "TOP4_PROFIT")

    os.makedirs(TMP_VIDEOS_DIR, exist_ok=True)
    os.makedirs(TMP_CHARTS_DIR, exist_ok=True)
    out_mp4 = os.path.join(TMP_VIDEOS_DIR, f"{pack_id.lower()}.mp4")
    thumb_png = os.path.join(TMP_CHARTS_DIR, f"{pack_id.lower()}_thumb.png")
    render_top4_profit_video(payload, out_mp4, thumb_png)

    token = str(os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    admin_id = str(os.getenv("ADMIN_TELEGRAM_ID") or "").strip()
    op_token, op_chat_id = resolve_operator_target(token, admin_id)
    op_dm_enabled = str(os.getenv("OPERATOR_DM_ENABLED", "true") or "true").strip().lower() not in ("0", "false", "no", "off")

    bases = [str(it.get("symbol") or "").replace("USDT", "").upper() for it in items]
    tickers_lbl = " · ".join(f"${b}" for b in bases if b)

    op_sent = False
    if op_dm_enabled and op_token and op_chat_id:
        x_post = build_top4_x_main_post(payload)
        x_markup = build_x_intent_reply_markup(
            x_post, button_label="🚀 X(트위터)에 TOP 4 수익 리플레이 영문 원문 입력하기"
        )
        if os.path.exists(thumb_png):
            _tg_send_photo(
                op_token,
                op_chat_id,
                thumb_png,
                caption=f"🖼️ [TOP 4 수익 리플레이 대표 썸네일] {tickers_lbl} ({WATERMARK_HANDLE})",
            )
        op_sent = _tg_send_video(
            op_token,
            op_chat_id,
            out_mp4,
            caption=f"🏁 [TOP 4 수익 트레일링 리플레이 영상] {tickers_lbl} ({pack_id})",
            reply_markup=x_markup,
        )

    yt_url = ""
    if str(os.getenv("YT_AUTO_UPLOAD_ENABLED", "false") or "false").strip().lower() in ("1", "true", "yes", "on"):
        meta_by_lang = build_top4_youtube_meta(payload)
        meta_payload = build_youtube_meta_i18n_json_payload(
            upload_key=pack_id,
            symbol=f"TOP4_{'_'.join(bases[:4])}",
            video_path=out_mp4,
            thumbnail_path=thumb_png,
            meta_by_lang=meta_by_lang,
            subtitle_paths_by_lang={},
            locale_mode="en_only",
            upload_category="profit",
        )
        meta_json_p = write_youtube_meta_i18n_json(meta_payload, os.path.join(TMP_CHARTS_DIR, "top4_yt_meta.json"))
        yt_res = youtube_uploader.upload_from_meta_json(meta_json_p, cleanup_temp_files=False)
        if yt_res.get("ok") and yt_res.get("video_id"):
            yt_url = f"https://youtu.be/{yt_res['video_id']}"

    return {
        "ok": True,
        "pack_id": pack_id,
        "operator_video_sent": op_sent,
        "youtube_url": yt_url,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="BCS TOP 4 Profit Trailing Replay Video Renderer")
    parser.add_argument("--payload", default="queue/top4_profit_payload.json")
    args = parser.parse_args()
    try:
        res = run_top4_render_and_deliver(args.payload)
        print(f"[render_top4_profit_runner] done: {youtube_uploader.sanitize_log(json.dumps(res, ensure_ascii=False))}")
    finally:
        for d in (TMP_VIDEOS_DIR, TMP_CHARTS_DIR):
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    main()
