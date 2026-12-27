"""
MLA(Multi-Language Audio) 유튜브 다국어 오디오 · 메타데이터 · 썸네일 팩 빌더.

표준 로케일 (Tier 0~3 · ko-KR은 1군 자동 더빙에서 제외, 관리/편집 기준 보관):
- Tier 0 (원본 고정): en (en-US · X/Rumble/YouTube 공용 영문차트 마스터)
- Tier 1 (핵심 우선): ja (ja-JP), de (de-DE), zh_tw (zh-TW 번체 전용)
- Tier 2 (고단가 확장): es (es-419 / TTS es-MX), ar (ar-XA / TTS ar-SA), fr (fr-FR)
- Tier 3 (트래픽 확장): ru (ru-RU), pt_br (pt-BR)

원칙:
- 영상/음성 재사용(단일 16:9 영어 마스터 영상 + sfx_bgm_bed.wav 기반 다국어 더빙 트랙 생성)
- 팁/후원/Rumble Wallet/서버비/커피 문구 0%
- V2 실전 스캐너(USE_SIGNAL_VIDEO_V2=True)가 생성한 audio_recipes/*_signal.json 과 완벽 연동
"""

import io
import os
import re
import glob
import json
import html
import time
import shutil
import zipfile
import argparse
import tempfile
from pathlib import Path
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor

from config import KST, to_float
from coin_meta_fetcher import normalize_base_coin, fetch_coin_meta, download_coin_icon_b64
from copy_master import (
    ALL_KNOWN_LOCALE_KEYS,
    FORBIDDEN_TIP_PATTERNS,
    LOCALE_SPEC_BY_KEY,
    SIGNAL_MLA_DUB_LANGS,
    SIGNAL_YOUTUBE_ACTIVE_LANGS,
    SIMPLIFIED_CN_FORBIDDEN_CHARS,
    assert_zero_tip_text,
    build_report_youtube_meta_dict,
    build_signal_youtube_meta_dict,
    build_v2_unified_signal_post_message,
    contains_simplified_cn,
    get_signal_thumbnail_copy,
)
from voice_bull_v2 import (
    VIDEO_W_16X9,
    VIDEO_H_16X9,
    MLA_VOICE_PROFILES,
    canonical_lang,
    synth_bull_voice_v2,
    generate_sfx_pack_v2,
    render_bgm_sfx_bed,
    mix_bed_with_tts_track,
)
from video_assets_3d import BRAND_NAME, BRAND_FULL, WATERMARK_HANDLE, get_bull_3d_js
from video_signal import _ensure_playwright
from post_templates import fmt_price
import notifier

DEFAULT_MLA_LANGS = SIGNAL_MLA_DUB_LANGS
META_LANGS = SIGNAL_YOUTUBE_ACTIVE_LANGS
RECIPES_DIR = "audio_recipes"
MLA_OUTPUTS_DIR = "mla_outputs"

# 다국어 복사 페이지(copy.html)와 동일한 00~08 순서 · 순수 한글 국가명 라벨 (YouTube Studio는 파일명 코드 무관)
LANG_FILE_LABELS = {
    "en": ("00", "미국_영어", "미국(영어)"),
    "ja": ("01", "일본", "일본"),
    "de": ("02", "독일", "독일"),
    "zh_tw": ("03", "대만_번체", "대만(번체)"),
    "es": ("04", "스페인", "스페인"),
    "ar": ("05", "아랍", "아랍"),
    "fr": ("06", "프랑스", "프랑스"),
    "ru": ("07", "러시아", "러시아"),
    "pt_br": ("08", "브라질_포르투갈", "브라질(포르투갈)"),
    "ko": ("99", "한국", "한국"),
}


def format_lang_sort_key(lang):
    canon = canonical_lang(lang)
    ord_str = LANG_FILE_LABELS.get(canon, ("98", canon, canon))[0]
    return (ord_str, canon)


def format_srt_filename(lang):
    """예: 'ja' -> '01_일본_자막.srt'"""
    canon = canonical_lang(lang)
    ord_str, ko_tag, _ = LANG_FILE_LABELS.get(canon, ("98", canon, canon))
    return f"{ord_str}_{ko_tag}_자막.srt"


def format_audio_filename(lang):
    """예: 'ja' -> '01_일본_음성.mp3'"""
    canon = canonical_lang(lang)
    ord_str, ko_tag, _ = LANG_FILE_LABELS.get(canon, ("98", canon, canon))
    return f"{ord_str}_{ko_tag}_음성.mp3"


def format_lang_display_list(langs):
    """예: ['ja', 'de'] -> '일본, 독일' (copy.html 국가 순서 정렬)"""
    items = []
    seen = set()
    for raw_l in sorted(langs or [], key=format_lang_sort_key):
        canon = canonical_lang(raw_l)
        if canon in seen:
            continue
        seen.add(canon)
        disp = LANG_FILE_LABELS.get(canon, ("98", canon, canon))[2]
        items.append(disp)
    return ", ".join(items)


def _fmt_timestamp(sec):
    s = max(0, int(round(to_float(sec, 0.0))))
    mm, ss = divmod(s, 60)
    return f"{mm:02d}:{ss:02d}"


def _thumb_prefix_for_mode(mode):
    m = str(mode or "signal").strip().lower()
    if m == "top3":
        return "top3_thumb"
    if m == "monday":
        return "monday_weekly_thumb"
    return "thumb"


def _base_coin_str(symbol_or_base):
    base, _ = normalize_base_coin(symbol_or_base)
    return base or "ALT"


def _coin_badge_html(coin_meta, icon_b64, size=82):
    base = html.escape(str((coin_meta or {}).get("base_coin") or "ALT")[:6])
    if icon_b64:
        src_uri = str(icon_b64) if str(icon_b64).startswith("data:") else f"data:image/png;base64,{icon_b64}"
        return (
            f'<img src="{html.escape(src_uri)}" '
            f'style="width:{size}px;height:{size}px;border-radius:50%;object-fit:cover;'
            f'border:2.5px solid rgba(76,201,240,0.75);box-shadow:0 0 22px rgba(76,201,240,0.45);background:#0f172a"/>'
        )
    mono = base[:3]
    return (
        f'<div style="width:{size}px;height:{size}px;border-radius:50%;display:flex;align-items:center;'
        f'justify-content:center;font-weight:900;font-size:{int(size * 0.34)}px;color:#e0f2fe;'
        f'background:radial-gradient(circle at 30% 30%, #1d4ed8, #0f172a);'
        f'border:2.5px solid rgba(76,201,240,0.78);box-shadow:0 0 22px rgba(76,201,240,0.4)">{mono}</div>'
    )


def _render_thumbnail_html_shell(body_inner, bull_mood="dollar", extra_css="", lang="en"):
    bull_js = get_bull_3d_js()
    is_rtl = bool(LOCALE_SPEC_BY_KEY.get(lang, {}).get("rtl"))
    html_dir = ' dir="rtl"' if is_rtl else ""
    return f"""<!DOCTYPE html>
<html{html_dir}>
<head>
<meta charset="utf-8">
<style>
*{{box-sizing:border-box;margin:0;padding:0}}
body{{
  width:{VIDEO_W_16X9}px;height:{VIDEO_H_16X9}px;overflow:hidden;
  background:#05070d;color:#f8fafc;
  font-family:'Noto Sans CJK JP','Noto Sans CJK TC','Noto Sans CJK KR','Noto Sans Arabic','Noto Naskh Arabic','Noto Sans','DejaVu Sans',-apple-system,sans-serif;
  position:relative;
}}
.bg-glow{{
  position:absolute;inset:0;
  background:
    radial-gradient(circle at 18% 22%, rgba(0,230,118,0.16), transparent 44%),
    radial-gradient(circle at 82% 20%, rgba(56,189,248,0.18), transparent 45%),
    radial-gradient(circle at 50% 90%, rgba(250,204,21,0.12), transparent 50%);
}}
.grid-overlay{{
  position:absolute;inset:0;opacity:0.16;
  background-image:linear-gradient(#1e293b 1px, transparent 1px),linear-gradient(90deg, #1e293b 1px, transparent 1px);
  background-size:64px 64px;
}}
.wrap{{position:relative;z-index:2;width:100%;height:100%;padding:56px 68px;display:flex;flex-direction:column;justify-content:space-between}}
.topbar{{display:flex;align-items:center;justify-content:space-between}}
.brand-pill{{
  display:inline-flex;align-items:center;gap:12px;
  padding:12px 24px;border-radius:999px;
  background:rgba(15,23,42,0.88);border:1.5px solid rgba(56,189,248,0.45);
  font-size:24px;font-weight:900;letter-spacing:0.6px;color:#e0f2fe;
}}
.brand-dot{{width:14px;height:14px;border-radius:50%;background:#00e676;box-shadow:0 0 14px #00e676}}
.handle-pill{{font-size:24px;font-weight:800;color:#94a3b8;letter-spacing:0.5px}}
.footer-bar{{display:flex;align-items:center;justify-content:space-between;font-size:20px;color:#94a3b8;font-weight:700}}
#bull-thumb-box{{position:relative;display:flex;align-items:center;justify-content:center}}
{extra_css}
</style>
</head>
<body>
<div class="bg-glow"></div>
<div class="grid-overlay"></div>
<div class="wrap">
  <div class="topbar">
    <div class="brand-pill"><span class="brand-dot"></span><span>{html.escape(BRAND_FULL)}</span></div>
    <div class="handle-pill">{html.escape(WATERMARK_HANDLE)}</div>
  </div>
  {body_inner}
  <div class="footer-bar">
    <span>{html.escape(BRAND_NAME)} · QUANTITATIVE FUTURES ENGINE</span>
    <span>DATA SIMULATION ONLY · NOT FINANCIAL ADVICE (NFA)</span>
  </div>
</div>
<script>
{bull_js}
try {{
  const cv = document.getElementById('bull-thumb-cv');
  if (cv && typeof window.renderCyberBull3D === 'function') {{
    window.renderCyberBull3D('bull-thumb-cv', 1.2, '{html.escape(bull_mood)}', {{ phase: 0.25, showRing: true, steamBoost: true }});
  }}
}} catch (e) {{}}
window.__THUMB_READY = true;
</script>
</body>
</html>"""


def render_signal_thumbnail_html(symbol, base_coin, display_tps, coin_meta, icon_b64=None, lang="en"):
    """포착영상 16:9 공용 영문 썸네일 HTML 생성 (티커 + TP5% + 하트 황소봇 + 블리쉬 코인 스캐너 문구 · 영문 통일)"""
    base = _base_coin_str(base_coin or symbol)
    tp5_pct = 0.0
    tp5_price_str = ""
    if display_tps and len(display_tps) >= 5:
        tp5_pct = to_float(display_tps[4].get("pct"), 0.0)
        tp5_price_str = str(display_tps[4].get("price_str") or "")
    sector = str((coin_meta or {}).get("sector") or "Perpetual Altcoin")

    copy_blk = get_signal_thumbnail_copy("en", tp5_pct=tp5_pct)
    kicker = copy_blk["kicker"]
    tp_line = copy_blk["tp_line"]
    mystery_line = copy_blk["mystery"]
    mood = copy_blk.get("bull_mood", "heart")
    badge_html = _coin_badge_html(coin_meta or {"base_coin": base}, icon_b64, size=144)

    body = f"""
  <div style="display:grid;grid-template-columns:1.32fr 0.68fr;gap:42px;align-items:center;flex:1;padding:24px 0">
    <div style="display:flex;flex-direction:column;gap:26px">
      <div style="display:flex;align-items:center;gap:28px">
        {badge_html}
        <div>
          <div style="font-size:28px;font-weight:800;color:#38bdf8;letter-spacing:1px">{html.escape(kicker)}</div>
          <div dir="ltr" style="font-size:108px;font-weight:950;line-height:1.0;color:#ffffff;margin-top:6px;unicode-bidi:isolate">${html.escape(base)}<span style="font-size:44px;color:#94a3b8">.USDT</span></div>
          <div style="font-size:24px;color:#cbd5e1;font-weight:700;margin-top:8px">{html.escape(sector)}</div>
        </div>
      </div>
      <div style="background:linear-gradient(90deg, rgba(0,230,118,0.22), rgba(56,189,248,0.14));border:2px solid #00e676;border-radius:22px;padding:26px 34px;box-shadow:0 0 36px rgba(0,230,118,0.22)">
        <div style="font-size:66px;font-weight:950;color:#00e676;line-height:1.1">{html.escape(tp_line)}</div>
        <div dir="ltr" style="font-size:32px;font-weight:800;color:#facc15;margin-top:10px;unicode-bidi:isolate">{html.escape(tp5_price_str)}</div>
      </div>
      <div style="display:inline-flex;align-items:center;gap:14px;background:rgba(15,23,42,0.9);border:1.5px solid #facc15;border-radius:16px;padding:18px 26px;font-size:31px;font-weight:800;color:#fef08a">
        <span>🔒 {html.escape(mystery_line)}</span>
      </div>
    </div>
    <div id="bull-thumb-box" style="width:520px;height:560px;background:radial-gradient(circle, rgba(255,92,147,0.24), rgba(5,7,13,0.4));border:2px solid rgba(255,92,147,0.48);border-radius:32px"><canvas id="bull-thumb-cv" width="480" height="520" style="width:100%;height:100%"></canvas></div>
  </div>"""
    html_out = _render_thumbnail_html_shell(body, bull_mood=mood, lang="en")
    assert_zero_tip_text(html_out)
    return html_out


def render_capture_pack_thumbnail_html(pack_items, lang="en"):
    """2종목(X) · 4종목(YouTube) 멀티코인 포착 합본 16:9 공용 영문 썸네일 HTML 생성 (전 종목 공식 로고·티커·R5% + 하트 황소봇)."""
    items = [dict(x) for x in (pack_items or [])[:4] if isinstance(x, dict)]
    n_coins = max(1, len(items))
    is_two = n_coins <= 2
    badge_lbl = f"BULLISH COIN SCANNER · {n_coins}-COIN SCAN PACK"
    title_txt = (
        "2-COIN DELAYED SCAN & RESISTANCE MAP"
        if is_two
        else f"{n_coins}-COIN DELAYED SCAN & RESISTANCE MAP"
    )
    cols = 2 if is_two else min(4, max(3, n_coins))
    icon_sz = 104 if is_two else 72
    sym_fs = 54 if is_two else 38
    pct_fs = 48 if is_two else 40
    pad_css = "28px 28px" if is_two else "20px 18px"
    gap_px = 28 if is_two else 18

    cards = []
    for idx, it in enumerate(items, start=1):
        sym = _base_coin_str(it.get("base_coin") or it.get("symbol"))
        exch_raw = str(it.get("exchange") or "BINANCE").upper().strip()
        exch_lbl = "BYBIT EXCL" if exch_raw == "BYBIT_EXCLUSIVE" else "BINANCE"
        sector_lbl = str(it.get("sector") or (it.get("coin_meta") or {}).get("sector") or "Perpetual Altcoin")[:26]
        disp_tps = list(it.get("display_tps") or [])
        r_code = "R5"
        r_pct = 0.0
        if len(disp_tps) >= 5:
            r_pct = to_float(disp_tps[4].get("pct"), 0.0)
        elif disp_tps:
            r_code = f"R{len(disp_tps)}"
            r_pct = to_float(disp_tps[-1].get("pct"), 0.0)
        pct_line = f"{r_code} +{r_pct:.0f}%" if r_pct > 0 else "R1–R5 MAP"
        icon_html = _coin_badge_html({"base_coin": sym}, it.get("icon_b64"), size=icon_sz)
        usdt_span = '<span style="font-size:24px;color:#94a3b8">.USDT</span>' if is_two else ""
        cards.append(f"""
        <div style="background:rgba(15,23,42,0.92);border:2px solid rgba(56,189,248,0.58);border-radius:22px;padding:{pad_css};display:flex;flex-direction:column;gap:14px;box-shadow:0 0 28px rgba(56,189,248,0.16);min-width:0">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px">
            <span style="font-size:20px;font-weight:900;color:#38bdf8;white-space:nowrap">#{idx} SCAN</span>
            <span style="font-size:15px;font-weight:800;color:#cbd5e1;background:#1e293b;padding:4px 10px;border-radius:999px;white-space:nowrap">{html.escape(exch_lbl)}</span>
          </div>
          <div style="display:flex;align-items:center;gap:16px;min-width:0">
            {icon_html}
            <div style="min-width:0">
              <div dir="ltr" style="font-size:{sym_fs}px;font-weight:950;color:#ffffff;line-height:1.05;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${html.escape(sym)}{usdt_span}</div>
              <div style="font-size:18px;font-weight:700;color:#94a3b8;margin-top:4px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">{html.escape(sector_lbl)}</div>
            </div>
          </div>
          <div style="font-size:{pct_fs}px;font-weight:950;color:#00e676;line-height:1.05;white-space:nowrap">{html.escape(pct_line)}</div>
        </div>""")
    cards_html = "".join(cards) or '<div style="color:#94a3b8;font-size:32px">NO COINS</div>'

    body = f"""
  <div style="display:flex;flex-direction:column;gap:26px;flex:1;justify-content:center">
    <div style="display:flex;align-items:center;justify-content:space-between;gap:28px">
      <div style="flex:1">
        <div style="display:inline-block;padding:10px 22px;border-radius:999px;background:rgba(56,189,248,0.18);border:1.5px solid #38bdf8;color:#38bdf8;font-size:25px;font-weight:900;letter-spacing:1px">{html.escape(badge_lbl)}</div>
        <div style="font-size:60px;font-weight:950;line-height:1.12;color:#ffffff;margin-top:16px;text-shadow:0 0 28px rgba(56,189,248,0.35)">{html.escape(title_txt)}</div>
      </div>
      <div id="bull-thumb-box" style="width:320px;height:300px;background:radial-gradient(circle, rgba(255,92,147,0.22), rgba(5,7,13,0.4));border:2px solid rgba(255,92,147,0.5);border-radius:26px"><canvas id="bull-thumb-cv" width="300" height="280" style="width:100%;height:100%"></canvas></div>
    </div>
    <div style="display:grid;grid-template-columns:repeat({cols},1fr);gap:{gap_px}px">{cards_html}</div>
  </div>"""
    html_out = _render_thumbnail_html_shell(body, bull_mood="heart", lang="en")
    assert_zero_tip_text(html_out)
    return html_out


def render_report_thumbnail_html(report_bundle, mode="top3", lang="en"):
    """4종목(TOP4) / 탑2(Monday) 공용 영문 16:9 썸네일 HTML 생성 (영문 통일 · 하트 황소봇)"""
    m = str(mode or report_bundle.get("mode") or "top3").strip().lower()
    if m == "top4":
        m = "top3"

    if m == "top3":
        picks = list(report_bundle.get("picks") or [])[:4]
        n_picks = max(1, len(picks))
        badge_lbl = "BULLISH COIN SCANNER · TOP 4 PEAK WINNERS"
        title_txt = "SCANNER DETECTION CONDITIONS REVEALED"
        is_four = len(picks) >= 4
        icon_sz = 72 if is_four else 92
        sym_fs = 38 if is_four else 48
        peak_fs = 44 if is_four else 56
        pad_css = "20px 18px" if is_four else "26px 24px"
        cards = []
        for idx, p in enumerate(picks, start=1):
            sym = _base_coin_str(p.get("base_coin") or p.get("symbol"))
            peak_pct = to_float(p.get("peak_pct", p.get("max_favorable_pct")), 0.0)
            track_lbl = html.escape(str(p.get("track_short") or "BULL ENGINE"))
            icon_html = _coin_badge_html({"base_coin": sym}, p.get("icon_b64"), size=icon_sz)
            cards.append(f"""
            <div style="background:rgba(15,23,42,0.92);border:2px solid rgba(0,230,118,0.58);border-radius:22px;padding:{pad_css};display:flex;flex-direction:column;gap:14px;box-shadow:0 0 28px rgba(0,230,118,0.16);min-width:0">
              <div style="display:flex;align-items:center;justify-content:space-between;gap:8px">
                <span style="font-size:20px;font-weight:900;color:#facc15;white-space:nowrap">#{idx} PEAK</span>
                <span style="font-size:16px;font-weight:800;color:#93c5fd;background:#1e293b;padding:4px 10px;border-radius:999px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">{track_lbl}</span>
              </div>
              <div style="display:flex;align-items:center;gap:14px;min-width:0">
                {icon_html}
                <div style="font-size:{sym_fs}px;font-weight:950;color:#ffffff;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${html.escape(sym)}</div>
              </div>
              <div style="font-size:{peak_fs}px;font-weight:950;color:#00e676;line-height:1.05;white-space:nowrap">PEAK +{peak_pct:.1f}%</div>
            </div>""")
        cards_html = "".join(cards) or '<div style="color:#94a3b8;font-size:32px">NO PICKS</div>'
        cols = min(4, max(3, n_picks))
        gap_px = 18 if cols >= 4 else 24
        body = f"""
  <div style="display:flex;flex-direction:column;gap:26px;flex:1;justify-content:center">
    <div style="display:flex;align-items:center;justify-content:space-between;gap:28px">
      <div style="flex:1">
        <div style="display:inline-block;padding:10px 22px;border-radius:999px;background:rgba(0,230,118,0.18);border:1.5px solid #00e676;color:#00e676;font-size:25px;font-weight:900;letter-spacing:1px">{html.escape(badge_lbl)}</div>
        <div style="font-size:64px;font-weight:950;line-height:1.12;color:#ffffff;margin-top:16px;text-shadow:0 0 28px rgba(56,189,248,0.35)">{html.escape(title_txt)}</div>
      </div>
      <div id="bull-thumb-box" style="width:320px;height:300px;background:radial-gradient(circle, rgba(255,92,147,0.22), rgba(5,7,13,0.4));border:2px solid rgba(255,92,147,0.5);border-radius:26px"><canvas id="bull-thumb-cv" width="300" height="280" style="width:100%;height:100%"></canvas></div>
    </div>
    <div style="display:grid;grid-template-columns:repeat({cols},1fr);gap:{gap_px}px">{cards_html}</div>
  </div>"""
        html_out = _render_thumbnail_html_shell(body, bull_mood="heart", lang="en")
        assert_zero_tip_text(html_out)
        return html_out

    # monday mode: Left Green TOP 2 PEAK vs Center Heart Bull vs Right Red MISSED 2 STOP LOSS
    top2 = list(report_bundle.get("top2") or [])[:2]
    missed2 = list(report_bundle.get("missed2") or [])[:2]
    title_txt = "WEEKLY REVIEW: TOP 2 PEAK & 2 STOP LOSS LESSONS"
    left_hdr = "TOP 2 PEAK"
    right_hdr = "MISSED 2 · STOP LOSS"

    def _side_cards(items, is_win=True):
        out = []
        color = "#00e676" if is_win else "#ff4d6d"
        border = "rgba(0,230,118,0.62)" if is_win else "rgba(255,77,109,0.62)"
        for it in items:
            sym = _base_coin_str(it.get("base_coin") or it.get("symbol"))
            icon_html = _coin_badge_html({"base_coin": sym}, it.get("icon_b64"), size=74)
            if is_win:
                pct = to_float(it.get("peak_pct", it.get("max_favorable_pct")), 0.0)
                pct_str = f"+{pct:.1f}%"
                sub = str(it.get("track_short") or "PEAK WIN")
            else:
                sl_pct = to_float(it.get("sl_pct", it.get("actual_sl_pct")), -6.0)
                if sl_pct > 0:
                    sl_pct = -sl_pct
                post_hi = to_float(it.get("autopsy_post_high_pct"), 0.0)
                pct_str = f"SL {sl_pct:.1f}%"
                sub = str(it.get("autopsy_type") or "REGRET") + (f" · POST +{post_hi:.0f}%" if post_hi > 0 else "")
            out.append(f"""
            <div style="background:rgba(15,23,42,0.92);border:2px solid {border};border-radius:20px;padding:18px 22px;display:flex;align-items:center;justify-content:space-between;gap:16px">
              <div style="display:flex;align-items:center;gap:16px">
                {icon_html}
                <div>
                  <div style="font-size:38px;font-weight:950;color:#ffffff">${html.escape(sym)}</div>
                  <div style="font-size:19px;font-weight:800;color:#cbd5e1;margin-top:4px">{html.escape(sub)}</div>
                </div>
              </div>
              <div style="font-size:40px;font-weight:950;color:{color}">{html.escape(pct_str)}</div>
            </div>""")
        return "".join(out) or '<div style="color:#94a3b8;font-size:26px">NO DATA</div>'

    left_cards = _side_cards(top2, is_win=True)
    right_cards = _side_cards(missed2, is_win=False)
    extra_css = ".bg-glow{background:radial-gradient(circle at 18% 55%, rgba(0,230,118,0.22), transparent 46%),radial-gradient(circle at 82% 55%, rgba(255,77,109,0.22), transparent 46%);}"
    body = f"""
  <div style="display:flex;flex-direction:column;gap:24px;flex:1;justify-content:center">
    <div style="text-align:center;font-size:52px;font-weight:950;color:#ffffff;letter-spacing:0.5px">{html.escape(title_txt)}</div>
    <div style="display:grid;grid-template-columns:1fr 310px 1fr;gap:24px;align-items:center">
      <div style="display:flex;flex-direction:column;gap:16px">
        <div style="font-size:26px;font-weight:950;color:#00e676;letter-spacing:1px">▲ {html.escape(left_hdr)}</div>
        {left_cards}
      </div>
      <div id="bull-thumb-box" style="width:310px;height:380px;background:radial-gradient(circle, rgba(255,92,147,0.22), rgba(5,7,13,0.45));border:2px solid rgba(255,92,147,0.52);border-radius:26px"><canvas id="bull-thumb-cv" width="290" height="350" style="width:100%;height:100%"></canvas></div>
      <div style="display:flex;flex-direction:column;gap:16px">
        <div style="font-size:26px;font-weight:950;color:#ff4d6d;letter-spacing:1px">▼ {html.escape(right_hdr)}</div>
        {right_cards}
      </div>
    </div>
  </div>"""
    html_out = _render_thumbnail_html_shell(body, bull_mood="heart", extra_css=extra_css, lang="en")
    assert_zero_tip_text(html_out)
    return html_out


def render_thumbnail_png_from_html(html_doc, out_png_path, width=VIDEO_W_16X9, height=VIDEO_H_16X9, also_jpg_path=""):
    """Playwright Chromium으로 1920x1080 무손실 PNG(+선택 2초 인트로용 JPEG) 썸네일 캡처"""
    assert_zero_tip_text(html_doc)
    os.makedirs(os.path.dirname(os.path.abspath(out_png_path)), exist_ok=True)
    if also_jpg_path:
        os.makedirs(os.path.dirname(os.path.abspath(also_jpg_path)), exist_ok=True)
    if not _ensure_playwright():
        return False
    tmp_html = None
    try:
        from playwright.sync_api import sync_playwright

        with tempfile.NamedTemporaryFile("w", suffix=".html", delete=False, encoding="utf-8") as hf:
            hf.write(html_doc)
            tmp_html = hf.name
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-setuid-sandbox", "--disable-dev-shm-usage"])
            try:
                page = browser.new_page(viewport={"width": int(width), "height": int(height)}, device_scale_factor=1.0)
                page.goto(Path(tmp_html).resolve().as_uri(), wait_until="load", timeout=25000)
                page.wait_for_function("window.__THUMB_READY === true", timeout=10000)
                page.wait_for_timeout(120)
                page.screenshot(path=out_png_path, type="png")
                if also_jpg_path:
                    page.screenshot(path=also_jpg_path, type="jpeg", quality=92)
                return os.path.exists(out_png_path) and os.path.getsize(out_png_path) > 0
            finally:
                browser.close()
    except Exception as e:
        print(f"[썸네일 렌더링 예외] {out_png_path}: {e}")
        return False
    finally:
        if tmp_html and os.path.exists(tmp_html):
            try:
                os.remove(tmp_html)
            except Exception:
                pass


def build_signal_youtube_meta_i18n(recipe_doc, langs=SIGNAL_YOUTUBE_ACTIVE_LANGS):
    """단일 신호 V2용 다국어(기본 9종: en + Tier 1~3) YouTube 메타 딕셔너리 생성 (조건 비공개 · 팁 0% · 번체 zh-TW)"""
    return build_signal_youtube_meta_dict(recipe_doc, langs=langs)


def build_report_youtube_meta_i18n(report_bundle, mode="top3", langs=SIGNAL_YOUTUBE_ACTIVE_LANGS):
    """TOP3 / 월요 복기 리포트용 9개 활성 로케일(+선택 ko) YouTube 메타 딕셔너리 생성 (팁 0% · 번체 zh-TW)"""
    return build_report_youtube_meta_dict(report_bundle, mode=mode, langs=langs)


def render_mobile_metadata_html(meta_dict, title_label="B.C.S 다국어 1탭 복사"):
    """스마트폰 UTF-8 깨짐 0% 오프라인 모바일 1탭 복사 HTML 생성 (8개 외국어 전용)."""
    ordered_keys = [k for k in ALL_KNOWN_LOCALE_KEYS if k in meta_dict]
    for k in meta_dict:
        if k not in ordered_keys:
            ordered_keys.append(k)
    items_js = []
    for lang_key in ordered_keys:
        blk = meta_dict.get(lang_key) or {}
        spec = LOCALE_SPEC_BY_KEY.get(lang_key, {})
        items_js.append({
            "key": lang_key,
            "label": str(spec.get("name_ko") or lang_key.upper()),
            "code": str(spec.get("locale") or lang_key),
            "rtl": bool(spec.get("rtl")),
            "title": str(blk.get("title") or ""),
            "desc": str(blk.get("description") or ""),
            "tags": ", ".join(blk.get("tags") or []),
        })
    data_json = json.dumps(items_js, ensure_ascii=False).replace("</", "<\\/")
    html_out = f"""<!doctype html>
<html lang="ko"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(title_label)}</title>
<style>
*{{box-sizing:border-box;margin:0;padding:0}}
body{{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI','Noto Sans KR',sans-serif;background:#070d1a;color:#f1f5f9;padding:12px 12px 28px;line-height:1.45}}
.wrap{{max-width:680px;margin:0 auto}}
.hdr{{padding:10px 12px;border-radius:12px;background:#0f172a;border:1px solid #23324d;margin-bottom:10px}}
.hdr h1{{font-size:15px;font-weight:900;color:#e0f2fe}}
.tabs{{display:grid;grid-template-columns:repeat(4,1fr);gap:6px;margin-bottom:10px}}
.tab{{border:1px solid #23324d;background:#0f172a;color:#cbd5e1;border-radius:10px;padding:8px 2px;font-size:12px;font-weight:800;cursor:pointer;white-space:nowrap;overflow:hidden}}
.tab.active{{background:#0ea5e9;border-color:#7dd3fc;color:#fff}}
.card{{background:#0f172a;border:1px solid #23324d;border-radius:13px;padding:12px;margin-bottom:10px}}
.top{{display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:8px}}
.lbl{{font-size:13.5px;font-weight:900}}
.btn{{border:none;border-radius:10px;padding:8px 13px;font-size:13px;font-weight:900;background:#10b981;color:#04101f;cursor:pointer}}
.box{{background:#060b16;border:1px solid #1e2d48;border-radius:9px;padding:10px;font-size:14px;white-space:pre-wrap;word-break:break-word;user-select:all;-webkit-user-select:all}}
.stack{{display:flex;flex-direction:column;gap:8px;margin-bottom:10px}}
.big{{width:100%;border:none;border-radius:12px;padding:14px 16px;font-size:15px;font-weight:900;cursor:pointer;display:flex;align-items:center;justify-content:space-between;text-decoration:none}}
.big-d{{background:#38bdf8;color:#04101f}}.big-g{{background:#a78bfa;color:#04101f}}.big-y{{background:#dc2626;color:#fff;justify-content:center}}
.toast{{position:fixed;left:50%;bottom:20px;transform:translateX(-50%);background:#10b981;color:#04101f;font-weight:900;font-size:13.5px;padding:10px 20px;border-radius:999px;display:none}}
</style></head><body><div class="wrap">
<div class="hdr"><h1>🌍 {html.escape(title_label)}</h1></div>
<div class="tabs" id="tabs"></div>
<div class="card"><div class="top"><span class="lbl" id="t-lbl">1) 제목</span><button class="btn" id="cp-t" type="button">📋 제목 복사</button></div><div class="box" id="b-t"></div></div>
<div class="stack">
<button class="big big-d" id="cp-d" type="button"><span>📋 2) 본문 설명 복사</span><span id="m-d" style="font-size:12px;opacity:0.75"></span></button>
<button class="big big-g" id="cp-g" type="button"><span>📋 3) 태그 복사</span><span id="m-g" style="font-size:12px;opacity:0.75"></span></button>
</div>
<a class="big big-y" id="yt-go" href="https://studio.youtube.com" target="_blank" rel="noopener noreferrer">▶️ YouTube 스튜디오 열기 (삼성 브라우저)</a>
</div><div class="toast" id="toast">✓ 복사 완료!</div>
<script>
const ITEMS={data_json};let idx=0;
if(/Android/i.test(navigator.userAgent||'')){{const y=document.getElementById('yt-go');if(y){{y.href='intent://studio.youtube.com/#Intent;scheme=https;package=com.sec.android.app.sbrowser;S.browser_fallback_url=https%3A%2F%2Fstudio.youtube.com;end';y.removeAttribute('target');}}}}
function toast(m){{const e=document.getElementById('toast');e.textContent=m;e.style.display='block';clearTimeout(window._tt);window._tt=setTimeout(()=>e.style.display='none',1600);}}
function cp(t,l){{if(navigator.clipboard&&navigator.clipboard.writeText){{navigator.clipboard.writeText(t).then(()=>toast('✓ '+l+' 복사 완료!')).catch(()=>fb(t,l));}}else fb(t,l);}}
function fb(t,l){{const a=document.createElement('textarea');a.value=t;a.style.position='fixed';a.style.top='-999px';document.body.appendChild(a);a.select();try{{document.execCommand('copy');toast('✓ '+l+' 복사 완료!');}}catch(e){{}}document.body.removeChild(a);}}
function render(){{
  const tabs=document.getElementById('tabs');tabs.innerHTML='';
  ITEMS.forEach((it,i)=>{{const b=document.createElement('button');b.type='button';b.className='tab'+(i===idx?' active':'');b.textContent=it.label.split(' ')[0];b.onclick=()=>{{idx=i;render();}};tabs.appendChild(b);}});
  const cur=ITEMS[idx];if(!cur)return;const d=cur.rtl?'rtl':'ltr';
  document.getElementById('t-lbl').textContent='1) 제목 ('+cur.title.length+'/100자)';
  document.getElementById('b-t').dir=d;
  document.getElementById('b-t').textContent=cur.title;
  document.getElementById('m-d').textContent=cur.desc.length+'자';
  document.getElementById('m-g').textContent=(cur.tags?cur.tags.split(',').length:0)+'개';
  document.getElementById('cp-t').onclick=()=>cp(cur.title,cur.label+' 제목');
  document.getElementById('cp-d').onclick=()=>cp(cur.desc,cur.label+' 설명');
  document.getElementById('cp-g').onclick=()=>cp(cur.tags,cur.label+' 태그');
}}
render();
</script></body></html>"""
    assert_zero_tip_text(html_out)
    return html_out


def write_youtube_meta_files(meta_dict, out_dir, exclude_langs=("en",)):
    """다국어 메타 txt(UTF-8 BOM) + json + 오프라인 모바일 1탭 복사 HTML 저장 (기본: 영문 제외 8개국 외국어만 저장)."""
    os.makedirs(out_dir, exist_ok=True)
    excl = {str(x) for x in (exclude_langs or ())}
    filtered_meta = {k: v for k, v in (meta_dict or {}).items() if k not in excl}
    if not filtered_meta:
        filtered_meta = dict(meta_dict or {})

    json_path = os.path.join(out_dir, "youtube_meta_i18n.json")
    txt_path = os.path.join(out_dir, "youtube_meta_i18n.txt")
    html_path = os.path.join(out_dir, "youtube_metadata_mobile.html")
    with open(json_path, "w", encoding="utf-8") as jf:
        json.dump(filtered_meta, jf, ensure_ascii=False, indent=2)

    ordered_keys = [k for k in ALL_KNOWN_LOCALE_KEYS if k in filtered_meta]
    for k in filtered_meta:
        if k not in ordered_keys:
            ordered_keys.append(k)

    blocks = []
    for lang_key in ordered_keys:
        blk = filtered_meta.get(lang_key) or {}
        spec = LOCALE_SPEC_BY_KEY.get(lang_key, {})
        hdr = f"{lang_key.upper()} · yt={spec.get('yt_code', lang_key)} · {spec.get('name_ko', lang_key)}"
        tags_str = ", ".join(blk.get("tags") or [])
        blocks.append(
            f"================ [{hdr}] ================\n"
            f"TITLE:\n{blk.get('title', '')}\n\n"
            f"DESCRIPTION:\n{blk.get('description', '')}\n\n"
            f"TAGS:\n{tags_str}\n"
        )
    full_txt = "\n".join(blocks)
    assert_zero_tip_text(full_txt)
    # 스마트폰 기본 텍스트 뷰어 EUC-KR 오인식(글자 깨짐) 방지용 UTF-8 BOM 저장
    with open(txt_path, "w", encoding="utf-8-sig", newline="\n") as tf:
        tf.write(full_txt)
    with open(html_path, "w", encoding="utf-8", newline="\n") as hf:
        hf.write(render_mobile_metadata_html(filtered_meta))
    return txt_path, json_path


def _fmt_srt_ts(sec_val):
    ms_total = max(0, int(round(to_float(sec_val, 0.0) * 1000.0)))
    hh = ms_total // 3600000
    mm = (ms_total % 3600000) // 60000
    ss = (ms_total % 60000) // 1000
    ms = ms_total % 1000
    return f"{hh:02d}:{mm:02d}:{ss:02d},{ms:03d}"


def build_srt_text_from_segments(segments, lang="en"):
    """세그먼트(t0~t1) 타임스탬프 기반 YouTube 표준 SubRip(.srt) 자막 생성 (팁 0% · zh-TW 번체 검증)"""
    canon = canonical_lang(lang)
    sub_keys = ("sub_en", "tts_en") if canon == "en" else (f"sub_{canon}", f"tts_{canon}", "sub_en", "tts_en")
    cues = []
    idx_out = 1
    for sg in segments or []:
        if not isinstance(sg, dict):
            continue
        t0 = max(0.0, to_float(sg.get("t0"), 0.0))
        t1 = max(t0 + 0.6, to_float(sg.get("t1"), t0 + 3.0))
        raw_txt = ""
        for k in sub_keys:
            v = str(sg.get(k) or "").strip()
            if v:
                raw_txt = v
                break
        if not raw_txt:
            continue
        assert_zero_tip_text(raw_txt)
        if canon == "zh_tw" and contains_simplified_cn(raw_txt):
            raise ValueError(f"Simplified CN detected in zh_tw SRT cue: {raw_txt[:80]}")
        cues.append(f"{idx_out}\n{_fmt_srt_ts(t0)} --> {_fmt_srt_ts(t1)}\n{raw_txt}\n")
        idx_out += 1
    return "\n".join(cues)


def write_multilang_srt_files(segments, out_dir, langs=SIGNAL_YOUTUBE_ACTIVE_LANGS):
    """활성 9개국어(한국어 제외) YouTube 업로드용 .srt 자막 파일 일괄 생성"""
    os.makedirs(out_dir, exist_ok=True)
    srt_files = {}
    seen = set()
    for raw_l in langs or SIGNAL_YOUTUBE_ACTIVE_LANGS:
        canon = canonical_lang(raw_l)
        if canon in seen:
            continue
        seen.add(canon)
        srt_txt = build_srt_text_from_segments(segments, lang=canon)
        if srt_txt:
            out_p = os.path.join(out_dir, format_srt_filename(canon))
            # 스마트폰 뷰어·유튜브 모두 깨짐 없이 열리도록 UTF-8 BOM(utf-8-sig) 저장
            with open(out_p, "w", encoding="utf-8-sig", newline="\n") as sf:
                sf.write(srt_txt)
            srt_files[canon] = out_p
    return srt_files


def build_mla_pack_zip_bytes(pack_res, zip_name="", include_meta=False):
    """다국어 8종 더빙 MP3 + 9종 SRT 자막(영문 유지 · UTF-8 BOM · 국가명 기재)을 인메모리 경량 ZIP으로 패키징"""
    if not isinstance(pack_res, dict):
        return b"", "", {}
    audio_files = dict(pack_res.get("audio_files") or {})
    srt_files = dict(pack_res.get("srt_files") or {})
    meta_txt = str(pack_res.get("meta_txt_path") or "") if include_meta else ""
    meta_html = str(pack_res.get("meta_html_path") or "") if include_meta else ""
    if include_meta and not meta_html and meta_txt:
        cand_html = os.path.join(os.path.dirname(os.path.abspath(meta_txt)), "youtube_metadata_mobile.html")
        if os.path.exists(cand_html):
            meta_html = cand_html

    buf = io.BytesIO()
    audio_cnt, srt_cnt, has_meta, has_html = 0, 0, False, False
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for lg, p in sorted(audio_files.items(), key=lambda kv: format_lang_sort_key(kv[0])):
            if p and os.path.exists(p):
                zf.write(p, arcname=f"음성_더빙/{format_audio_filename(lg)}", compress_type=zipfile.ZIP_STORED)
                audio_cnt += 1
        for lg, p in sorted(srt_files.items(), key=lambda kv: format_lang_sort_key(kv[0])):
            if p and os.path.exists(p):
                zf.write(p, arcname=f"자막/{format_srt_filename(lg)}", compress_type=zipfile.ZIP_DEFLATED)
                srt_cnt += 1
        if include_meta and meta_txt and os.path.exists(meta_txt):
            zf.write(meta_txt, arcname="youtube_meta_i18n.txt", compress_type=zipfile.ZIP_DEFLATED)
            has_meta = True
        if include_meta and meta_html and os.path.exists(meta_html):
            zf.write(meta_html, arcname="youtube_metadata_mobile.html", compress_type=zipfile.ZIP_DEFLATED)
            has_html = True

    if audio_cnt == 0 and srt_cnt == 0 and not has_meta and not has_html:
        return b"", "", {"audio": 0, "srt": 0, "meta": False, "html": False}

    if not zip_name:
        sym = _base_coin_str(pack_res.get("base_coin") or pack_res.get("symbol") or pack_res.get("mode") or "bcs").lower()
        zip_name = f"{sym}_youtube_mla_dub_srt_pack.zip"
    return buf.getvalue(), zip_name, {"audio": audio_cnt, "srt": srt_cnt, "meta": has_meta, "html": has_html}


def send_mla_pack_zip_to_telegram(
    pack_res,
    label_prefix="",
    zip_name="",
    notif_mod=None,
    is_test=False,
    copy_page_url="",
    send_telegram_doc=False,
):
    """다국어 자막·더빙 통합 ZIP 전송 (기본값: 텔레그램 .zip 미발송, PC 지메일 백업만 발송)."""
    ntf = notif_mod or notifier
    zip_bytes, zname, counts = build_mla_pack_zip_bytes(pack_res, zip_name=zip_name)
    if not zip_bytes:
        return False
    audio_langs_list = sorted((pack_res.get("audio_files") or {}).keys(), key=format_lang_sort_key)
    tg_ok = False
    if send_telegram_doc:
        send_doc = getattr(ntf, "send_telegram_document", None) or getattr(notifier, "send_telegram_document", None)
        if callable(send_doc):
            mb = len(zip_bytes) / (1024 * 1024)
            test_tag = "🧪 [테스트] " if is_test else ""
            audio_langs = format_lang_display_list(audio_langs_list) or "없음"
            dub_line = (
                f"• 🎙️ 더빙 오디오({counts['audio']}개국·한국어 제외): {audio_langs}\n"
                if counts.get("audio", 0) > 0
                else "• 🎙️ 더빙 오디오: 유튜브 자동 더빙 활용(커스텀 .mp3 생략)\n"
            )
            cap = (
                f"{test_tag}🌍 [{label_prefix or 'B.C.S'} 유튜브 다국어 자막·더빙 팩] ({mb:.1f} MB)\n"
                f"{dub_line}"
                f"• 💬 자막 파일({counts['srt']}개국 .srt · 영문자막 유지 · UTF-8 BOM)\n"
                f"• 📋 다국어 제목·설명·태그는 위 다국어 복사 버튼(PC·모바일 공용)에서 복사"
            )
            tg_ok = bool(send_doc(zip_bytes, filename=zname, caption_text=cap, mime_type="application/zip"))
    mail_ok = False
    send_mail = getattr(ntf, "send_email_mla_pack", None) or getattr(notifier, "send_email_mla_pack", None)
    if callable(send_mail):
        mail_ok = bool(
            send_mail(
                label=label_prefix or "B.C.S",
                copy_page_url=copy_page_url,
                zip_bytes=zip_bytes,
                zip_filename=zname,
                counts=counts,
                audio_langs=audio_langs_list,
                is_test=is_test,
            )
        )
    return tg_ok if send_telegram_doc else mail_ok


def _synthesize_lang_mixed_audio(segments, bed_wav_path, total_sec, out_mp3_path, lang):
    """공용 SFX/BGM 베드(bed_wav_path) 위에 특정 언어 TTS 세그먼트만 병렬 합성·믹싱"""
    canon = canonical_lang(lang)
    tts_key = "tts_ja" if canon == "ja" else f"tts_{canon}"
    jobs = []
    for idx, sg in enumerate(segments):
        txt = str(sg.get(tts_key) or sg.get("tts_en") or "").strip()
        if not txt:
            continue
        assert_zero_tip_text(txt)
        t0 = to_float(sg.get("t0"), 0.0)
        t1 = to_float(sg.get("t1"), t0 + 3.0)
        jobs.append((idx, txt, t0, max(1.0, t1 - t0)))

    with tempfile.TemporaryDirectory() as tmpdir:
        def _run_seg(job):
            idx_i, txt_i, t0_i, slot_i = job
            seg_mp3 = os.path.join(tmpdir, f"{canon}_{idx_i:02d}.mp3")
            ok_v, _, err_v = synth_bull_voice_v2(txt_i, seg_mp3, lang=canon, max_slot_sec=slot_i, fixed_atempo=1.10)
            return idx_i, ok_v, seg_mp3, t0_i, err_v

        tts_tracks = []
        with ThreadPoolExecutor(max_workers=4) as seg_ex:
            for idx_i, ok_v, seg_mp3, t0_i, err_v in seg_ex.map(_run_seg, jobs):
                if ok_v:
                    tts_tracks.append((seg_mp3, t0_i, 1.0))
                elif err_v:
                    print(f"[MLA TTS 경고] {canon} seg#{idx_i}: {err_v}")
        if jobs and not tts_tracks:
            return False, f"all {len(jobs)} TTS segments failed for {canon}"
        ok_m, err_m = mix_bed_with_tts_track(
            bed_wav_path,
            tts_tracks,
            total_sec=to_float(total_sec, 102.0),
            out_audio_path=out_mp3_path,
            codec="mp3",
            bitrate="96k",
        )
        return ok_m, err_m


def build_signal_mla_pack(
    recipe_json_path,
    out_dir,
    langs=SIGNAL_MLA_DUB_LANGS,
    synth_audio=True,
    render_thumbs=True,
    include_en_thumb=True,
):
    """
    audio_recipes/{SYM}_{TS}_signal.json을 읽어 영상 재렌더링 없이
    Tier 1~3 더빙 오디오(기본 8종: ja/de/zh_tw/es/ar/fr/ru/pt_br) + 9개 활성 로케일 메타 + 썸네일 생성.
    (X·Rumble·YouTube 원본 MP4 자체에 Tier 0 영문 en-US 음성이 포함되어 있습니다.)
    """
    with open(recipe_json_path, "r", encoding="utf-8") as rf:
        recipe = json.load(rf)

    symbol = str(recipe.get("symbol") or "UNKNOWNUSDT").upper()
    base = _base_coin_str(recipe.get("base_coin") or symbol)
    total_sec = to_float(recipe.get("total_sec"), 102.0)
    coin_meta = dict(recipe.get("coin_meta") or {"symbol": symbol, "base_coin": base})
    display_tps = list(recipe.get("display_tps") or [])
    segments = list(recipe.get("segments") or [])
    sfx_schedule = list(recipe.get("sfx_schedule") or [])

    os.makedirs(out_dir, exist_ok=True)
    bed_wav_path = os.path.join(out_dir, "sfx_bgm_bed.wav")
    audio_files = {}
    thumb_files = {}
    errors = []

    norm_dub_langs = []
    for x in langs:
        c = canonical_lang(x)
        if c not in norm_dub_langs:
            norm_dub_langs.append(c)

    if synth_audio:
        with tempfile.TemporaryDirectory() as sfx_tmp:
            sfx_pack = generate_sfx_pack_v2(sfx_tmp, total_sec=total_sec)
            sfx_tracks = []
            for item in sfx_schedule:
                key = str(item.get("key") or "")
                if key in sfx_pack and key != "bgm":
                    sfx_tracks.append((sfx_pack[key], to_float(item.get("at"), 0.0), to_float(item.get("vol"), 0.5)))
            ok_bed, err_bed = render_bgm_sfx_bed(
                bed_wav_path,
                total_sec=total_sec,
                sfx_tracks=sfx_tracks,
                bgm_wav=sfx_pack.get("bgm"),
                bgm_vol=0.14,
            )
            if not ok_bed:
                errors.append(f"bed:{err_bed}")
        if os.path.exists(bed_wav_path):
            def _dub_sig_lang(canon_l):
                out_mp3 = os.path.join(out_dir, format_audio_filename(canon_l))
                try:
                    ok_m, err_m = _synthesize_lang_mixed_audio(segments, bed_wav_path, total_sec, out_mp3, canon_l)
                    return canon_l, out_mp3, ok_m, err_m
                except Exception as exc_l:
                    return canon_l, out_mp3, False, f"{type(exc_l).__name__}: {str(exc_l)[:120]}"

            with ThreadPoolExecutor(max_workers=2) as lang_ex:
                for canon, out_mp3, ok_m, err_m in lang_ex.map(_dub_sig_lang, norm_dub_langs):
                    if ok_m and os.path.exists(out_mp3):
                        audio_files[canon] = out_mp3
                    else:
                        errors.append(f"audio_{canon}:{err_m}")

    meta_langs = tuple(["en"] + [c for c in norm_dub_langs if c != "en"])
    meta_dict = build_signal_youtube_meta_i18n(recipe, langs=meta_langs)
    meta_txt_path, meta_json_path = write_youtube_meta_files(meta_dict, out_dir)
    srt_files = write_multilang_srt_files(segments, out_dir, langs=meta_langs)

    icon_b64 = None
    if render_thumbs:
        icon_b64 = download_coin_icon_b64(coin_meta.get("icon_url") or "", base_coin=base)

    # A2 확정: 썸네일은 유튜브 전 국가·럼블·X 공용 영문 1장(하트 황소봇)으로만 통일 제작
    thumb_html = render_signal_thumbnail_html(symbol, base, display_tps, coin_meta, icon_b64=icon_b64, lang="en")
    if render_thumbs:
        out_png = os.path.join(out_dir, "thumb_en.png")
        if render_thumbnail_png_from_html(thumb_html, out_png):
            thumb_files["en"] = out_png
        else:
            errors.append("thumb_en:render_failed")

    return {
        "symbol": symbol,
        "base_coin": base,
        "out_dir": out_dir,
        "bed_wav_path": bed_wav_path if os.path.exists(bed_wav_path) else "",
        "audio_files": audio_files,
        "srt_files": srt_files,
        "thumb_files": thumb_files,
        "meta_txt_path": meta_txt_path,
        "meta_json_path": meta_json_path,
        "meta_i18n": meta_dict,
        "errors": errors,
    }


def build_report_mla_pack(
    report_script_bundle,
    bed_wav_path,
    total_sec,
    out_dir,
    mode="top3",
    langs=SIGNAL_MLA_DUB_LANGS,
    synth_audio=True,
    render_thumbs=True,
):
    """
    주간/TOP3 리포트가 이미 생성한 sfx_bgm_bed.wav를 그대로 재사용하여
    8개국어 더빙 오디오 + 9개 활성 로케일 메타 + 공용 영문 썸네일 1장(하트 황소봇) 생성.
    """
    os.makedirs(out_dir, exist_ok=True)
    m = str(mode or report_script_bundle.get("mode") or "top3").strip().lower()
    segments = list(report_script_bundle.get("segments") or [])
    thumb_prefix = _thumb_prefix_for_mode(m)
    audio_files = {}
    thumb_files = {}
    errors = []

    norm_dub_langs = []
    for x in langs:
        c = canonical_lang(x)
        if c not in norm_dub_langs:
            norm_dub_langs.append(c)

    if synth_audio and bed_wav_path and os.path.exists(bed_wav_path):
        def _dub_rep_lang(canon_l):
            out_mp3 = os.path.join(out_dir, format_audio_filename(canon_l))
            ok_m, err_m = _synthesize_lang_mixed_audio(segments, bed_wav_path, total_sec, out_mp3, canon_l)
            return canon_l, out_mp3, ok_m, err_m

        with ThreadPoolExecutor(max_workers=2) as lang_ex:
            for canon, out_mp3, ok_m, err_m in lang_ex.map(_dub_rep_lang, norm_dub_langs):
                if ok_m and os.path.exists(out_mp3):
                    audio_files[canon] = out_mp3
                else:
                    errors.append(f"audio_{canon}:{err_m}")

    meta_langs = tuple(["en"] + [c for c in norm_dub_langs if c != "en"])
    meta_dict = build_report_youtube_meta_i18n(report_bundle=report_script_bundle, mode=m, langs=meta_langs)
    meta_txt_path, meta_json_path = write_youtube_meta_files(meta_dict, out_dir)
    srt_files = write_multilang_srt_files(segments, out_dir, langs=meta_langs)

    thumb_html = render_report_thumbnail_html(report_script_bundle, mode=m, lang="en")
    if render_thumbs:
        out_png = os.path.join(out_dir, f"{thumb_prefix}_en.png")
        if render_thumbnail_png_from_html(thumb_html, out_png):
            thumb_files["en"] = out_png
        else:
            errors.append(f"{thumb_prefix}_en:render_failed")

    return {
        "mode": m,
        "out_dir": out_dir,
        "bed_wav_path": bed_wav_path,
        "audio_files": audio_files,
        "srt_files": srt_files,
        "thumb_files": thumb_files,
        "meta_txt_path": meta_txt_path,
        "meta_json_path": meta_json_path,
        "meta_i18n": meta_dict,
        "errors": errors,
    }


def find_latest_signal_recipe(symbol_arg, recipes_dir=RECIPES_DIR):
    """audio_recipes/ 폴더에서 해당 심볼의 최신 *_signal.json 탐색"""
    if not os.path.isdir(recipes_dir):
        return None
    want = str(symbol_arg or "").upper().strip()
    if want and not want.endswith("USDT"):
        want_usdt = f"{want}USDT"
    else:
        want_usdt = want
    candidates = sorted(glob.glob(os.path.join(recipes_dir, "*_signal.json")), reverse=True)
    if want_usdt:
        matched = [
            p for p in candidates
            if os.path.basename(p).upper().startswith(f"{want_usdt}_")
            or os.path.basename(p).upper().startswith(f"{want}_")
        ]
        if matched:
            return max(matched, key=lambda p: (os.path.getmtime(p), p))
        return None
    return max(candidates, key=lambda p: (os.path.getmtime(p), p)) if candidates else None


def _build_signal_copy_page_url(recipe_doc):
    """시그널 레시피에서 8개국 다국어 복사 페이지 URL(copy.html#...) 생성."""
    if not isinstance(recipe_doc, dict):
        return ""
    try:
        uni = build_v2_unified_signal_post_message(
            recipe_doc,
            display_tps=recipe_doc.get("display_tps") or None,
            recipe_doc=recipe_doc,
        )
        ext_url = getattr(notifier, "extract_copy_page_url", None)
        if callable(ext_url):
            return ext_url((uni or {}).get("reply_markup")) or ""
    except Exception as exc:
        print(f"[mla_audio_builder] copy_page_url 생성 경고: {exc}")
    return ""


def list_recent_signal_symbols(limit=6):
    """bot_state_*.json에서 최근 포착 종목 N개를 중복 제거 후 최신순으로 반환."""
    n = max(1, int(limit or 6))
    try:
        from weekly_report import load_merged_state_readonly
        st = load_merged_state_readonly()
    except Exception as exc:
        print(f"[mla_audio_builder] 최근 종목 조회 실패: {exc}")
        return []
    latest_by_sym = {}
    for sec in ("tracked", "signal_episodes"):
        for k, v in (st.get(sec) or {}).items():
            if not isinstance(v, dict):
                continue
            sym = str(v.get("symbol") or str(k).split("_")[0]).upper().strip()
            if not sym:
                continue
            ep = to_float(v.get("entry_price") or v.get("price"), 0.0)
            ts = to_float(v.get("created_at"), 0.0)
            if ep <= 0 or ts <= 0:
                continue
            prev = latest_by_sym.get(sym)
            if prev is None or ts > prev:
                latest_by_sym[sym] = ts
    ranked = sorted(latest_by_sym.items(), key=lambda kv: kv[1], reverse=True)
    return [sym for sym, _ in ranked[:n]]


def _dispatch_mla_telegram_summary(pack_res, copy_page_url=""):
    sym = pack_res.get("base_coin") or pack_res.get("symbol") or "ALT"
    send_mla_pack_zip_to_telegram(
        pack_res,
        label_prefix=f"${sym} 포착영상",
        notif_mod=notifier,
        copy_page_url=copy_page_url,
    )
    en_meta = dict((pack_res.get("meta_i18n") or {}).get("en") or {})
    if en_meta.get("title") and en_meta.get("description"):
        yt_copy_html = (
            f"<b>▶️ [YouTube 영문 업로드 1탭 복사 · ${html.escape(str(sym))}]</b>\n"
            f"• 업로드 주소: https://studio.youtube.com\n\n"
            f"<b>1) 제목 (터치 복사)</b>\n<code>{html.escape(str(en_meta['title']))}</code>\n\n"
            f"<b>2) 본문 설명 (터치 복사)</b>\n<pre>{html.escape(str(en_meta['description'])[:3000])}</pre>"
        )
        notifier.send_telegram_single(yt_copy_html, parse_mode="HTML")
    for lang_key, thumb_path in sorted((pack_res.get("thumb_files") or {}).items()):
        try:
            with open(thumb_path, "rb") as tf:
                img_bytes = tf.read()
            if lang_key == "en":
                cap = f"🖼️ [${sym} 공용 영문 썸네일] X·럼블·유튜브 전 국가 공용 (하트 황소봇)"
            else:
                spec = LOCALE_SPEC_BY_KEY.get(lang_key, {})
                ko_lbl = spec.get("name_ko") or lang_key
                yt_cd = spec.get("yt_code") or lang_key
                cap = f"🖼️ [${sym} 유튜브 썸네일] {ko_lbl} (yt={yt_cd})"
            notifier.send_telegram_photo_with_caption(img_bytes, caption_text=cap)
        except Exception as e:
            print(f"[MLA 텔레그램 썸네일 전송 경고] {lang_key}: {e}")


def _dispatch_mla_email_only(pack_res, copy_page_url=""):
    """텔레그램 전송 없이 PC 지메일로만 다국어 복사 URL + 한글 국가명 자막·더빙 ZIP 발송."""
    sym = pack_res.get("base_coin") or pack_res.get("symbol") or "ALT"
    zname_default = f"{str(sym).lower()}_signal_mla_dub_srt_pack.zip"
    zip_bytes, zname, counts = build_mla_pack_zip_bytes(pack_res, zip_name=zname_default)
    if not zip_bytes:
        return False
    audio_langs_list = sorted((pack_res.get("audio_files") or {}).keys(), key=format_lang_sort_key)
    send_mail = getattr(notifier, "send_email_mla_pack", None)
    if not callable(send_mail):
        return False
    return bool(
        send_mail(
            label=f"${sym} 포착영상",
            copy_page_url=copy_page_url,
            zip_bytes=zip_bytes,
            zip_filename=zname,
            counts=counts,
            audio_langs=audio_langs_list,
            is_test=False,
        )
    )


def _reconstruct_recipe_from_state(symbol_arg, out_root=".", duration_override=0.0):
    """zero-media-in-git 정책으로 audio_recipes/가 비어 있을 때 bot_state_*.json에서 최신 포착 레시피를 원본 영상 길이와 정확히 일치하게 복원."""
    try:
        from weekly_report import load_merged_state_readonly
        from video_signal_v2 import (
            V2_IN_FPS,
            V2_TOTAL_SEC,
            V2_VOICE_TEMPO,
            build_display_tp5_levels,
            _build_v2_signal_narration_spec,
        )
        st = load_merged_state_readonly()
        want = str(symbol_arg or "").upper().strip()
        want_usdt = f"{want}USDT" if (want and not want.endswith("USDT")) else want
        pool = []
        for sec in ("tracked", "signal_episodes"):
            for k, v in (st.get(sec) or {}).items():
                if not isinstance(v, dict):
                    continue
                sym = str(v.get("symbol") or k.split("_")[0]).upper()
                if want_usdt and sym != want_usdt:
                    continue
                if to_float(v.get("entry_price") or v.get("price"), 0.0) > 0:
                    rec_c = dict(v, symbol=sym)
                    pool.append(rec_c)
        if not pool:
            return None
        pool.sort(key=lambda x: (to_float(x.get("created_at"), 0.0), 1 if isinstance(x.get("display_tps"), list) and len(x.get("display_tps") or []) >= 5 else 0), reverse=True)
        picked = pool[0]
        sym = picked["symbol"]
        base = _base_coin_str(sym)
        price = to_float(picked.get("entry_price") or picked.get("price"), 1.0)
        res_eff = dict(picked, price=price, base_coin=base, symbol=sym)
        saved_tps = picked.get("display_tps")
        if (
            isinstance(saved_tps, list)
            and len(saved_tps) >= 5
            and all(isinstance(x, dict) and to_float(x.get("price"), 0.0) > 0 and x.get("tts_en") for x in saved_tps[:5])
        ):
            disp_tps = [dict(x) for x in saved_tps[:5]]
        else:
            disp_tps = build_display_tp5_levels(res_eff)
        try:
            meta = fetch_coin_meta(sym) or {}
        except Exception:
            meta = {}
        meta = dict(meta)
        meta.setdefault("symbol", sym)
        meta.setdefault("base_coin", base)
        meta.setdefault("sector", "Perpetual Altcoin")
        meta.setdefault("summary_en", f"{base} perpetual futures breakout alert.")

        # 원본 영상(video_signal_v2.py)과 100% 동일한 영문 TTS 발화 실측(measured_durs)을 사용해 길이·자막 타임스탬프 일치 보장
        measured_durs = dict(picked.get("video_measured_durs") or {}) if isinstance(picked.get("video_measured_durs"), dict) else {}
        if not measured_durs:
            prelim_spec = _build_v2_signal_narration_spec(res_eff, meta, disp_tps, total_sec=V2_TOTAL_SEC)
            with tempfile.TemporaryDirectory() as en_tmp:
                def _measure_en_seg(idx_sg):
                    idx_i, sg_i = idx_sg
                    txt_i = str(sg_i.get("tts_en") or "").strip()
                    mp3_i = os.path.join(en_tmp, f"en_m_{idx_i:02d}.mp3")
                    ok_v, dur_v, _ = synth_bull_voice_v2(
                        txt_i, mp3_i, lang="en", max_slot_sec=None, fixed_atempo=V2_VOICE_TEMPO
                    )
                    return sg_i["key"], ok_v, dur_v

                with ThreadPoolExecutor(max_workers=4) as en_ex:
                    for seg_key, ok_v, dur_v in en_ex.map(_measure_en_seg, enumerate(prelim_spec["segments"])):
                        if ok_v and dur_v > 0:
                            measured_durs[seg_key] = dur_v

        spec = _build_v2_signal_narration_spec(
            res_eff, meta, disp_tps, total_sec=V2_TOTAL_SEC, measured_durs=measured_durs or None
        )
        calc_total = to_float(spec.get("total_sec"), V2_TOTAL_SEC)
        saved_dur = to_float(picked.get("video_duration_sec"), 0.0)
        if to_float(duration_override, 0.0) > 10.0:
            exact_total = float(to_float(duration_override, calc_total))
        elif saved_dur > 10.0:
            exact_total = float(saved_dur)
        else:
            # video_signal_v2.py의 total_frames = round(total_sec * V2_IN_FPS) 프레임 길이와 동일 경계로 정밀 맞춤
            exact_total = round(calc_total * V2_IN_FPS) / float(V2_IN_FPS)

        rec_doc = {
            "symbol": sym,
            "base_coin": base,
            "created_at": int(to_float(picked.get("created_at"), time.time())),
            "price": price,
            "entry_price": price,
            "entry_low": to_float(picked.get("entry_low"), price * 0.992),
            "entry_high": to_float(picked.get("entry_high"), price * 1.005),
            "stop_price": to_float(picked.get("stop_price") or picked.get("initial_stop_price"), price * 0.94),
            "sl_pct": int(round(to_float(picked.get("sl_pct"), 6))),
            "is_long_term": bool(picked.get("is_long_term") or str(picked.get("track_type") or "").upper() == "TRACK_D"),
            "track_type": str(picked.get("track_type") or ""),
            "sub_strategy": str(picked.get("sub_strategy") or ""),
            "score": int(round(to_float(picked.get("score"), 88))),
            "reasons": list(picked.get("reasons") or []),
            "total_sec": round(exact_total, 3),
            "chapters": spec.get("chapters") or [],
            "sfx_schedule": spec.get("sfx_schedule") or [],
            "display_tps": [{k: v for k, v in lv.items() if k != "yScaled"} for lv in disp_tps],
            "coin_meta": meta,
            "segments": spec.get("segments") or [],
        }
        rec_dir = os.path.join(out_root, RECIPES_DIR)
        os.makedirs(rec_dir, exist_ok=True)
        out_p = os.path.join(rec_dir, f"{sym}_{rec_doc['created_at']}_signal.json")
        with open(out_p, "w", encoding="utf-8") as wf:
            json.dump(rec_doc, wf, ensure_ascii=False)
        return out_p
    except Exception as exc:
        print(f"[mla_audio_builder] 상태 기반 레시피 복원 실패: {exc}")
        return None


def main():
    parser = argparse.ArgumentParser(description="Build Tier 0~3 YouTube MLA audio + metadata + thumbnails.")
    parser.add_argument("--symbol", default="", help="Base coin or symbol (e.g. SOON or SOONUSDT)")
    parser.add_argument("--recipe", default="", help="Optional explicit path to *_signal.json")
    parser.add_argument("--out-root", default=".", help="Workspace output root")
    parser.add_argument(
        "--langs",
        default=",".join(SIGNAL_MLA_DUB_LANGS),
        help="Comma-separated target MLA dub languages (default Tier 1~3: ja,de,zh_tw,es,ar,fr,ru,pt_br)",
    )
    parser.add_argument("--no-telegram", action="store_true", help="Skip Telegram notification")
    parser.add_argument("--email-only", action="store_true", help="Send Gmail MLA pack only (skip Telegram & thumbnail render)")
    parser.add_argument("--recent", type=int, default=0, help="Process N most recent detected signals from bot_state_*.json")
    parser.add_argument("--duration-sec", type=float, default=0.0, help="Optional exact target audio duration in seconds (for single-symbol override)")
    args = parser.parse_args()

    langs = tuple(canonical_lang(x.strip()) for x in str(args.langs).split(",") if x.strip()) or SIGNAL_MLA_DUB_LANGS
    recipes_dir = os.path.join(args.out_root, RECIPES_DIR)
    day_tag = datetime.now(KST).strftime("%Y%m%d")

    if int(args.recent or 0) > 0:
        # 오래된 순 -> 최신 순으로 보내서 가장 최근 포착 종목이 메일함 최상단에 오도록 정렬
        target_symbols = list(reversed(list_recent_signal_symbols(limit=int(args.recent))))
        if not target_symbols:
            print("[mla_audio_builder] bot_state_*.json에서 최근 포착 종목을 찾지 못했습니다.")
            raise SystemExit(1)
        print(f"[mla_audio_builder] 최근 {len(target_symbols)}개 종목 일괄 처리 시작: {', '.join(target_symbols)}")
    else:
        target_symbols = [args.symbol]

    any_ok = False
    for sym_arg in target_symbols:
        recipe_path = (args.recipe if len(target_symbols) == 1 else "") or find_latest_signal_recipe(sym_arg, recipes_dir=recipes_dir)
        if not recipe_path or not os.path.exists(recipe_path):
            dur_ov = float(args.duration_sec or 0.0) if len(target_symbols) == 1 else 0.0
            recipe_path = _reconstruct_recipe_from_state(sym_arg, out_root=args.out_root, duration_override=dur_ov)
        if not recipe_path or not os.path.exists(recipe_path):
            print(f"[mla_audio_builder] 레시피 JSON을 찾을 수 없습니다 (symbol={sym_arg}, dir={recipes_dir})")
            continue

        with open(recipe_path, "r", encoding="utf-8") as rf:
            rec_meta = json.load(rf)
        sym = _base_coin_str(rec_meta.get("base_coin") or rec_meta.get("symbol") or sym_arg or "ALT")
        out_dir = os.path.join(args.out_root, MLA_OUTPUTS_DIR, f"{sym}_{day_tag}")
        copy_url = _build_signal_copy_page_url(rec_meta)

        res = build_signal_mla_pack(
            recipe_path,
            out_dir=out_dir,
            langs=langs,
            render_thumbs=not args.email_only,
        )
        print(
            f"[mla_audio_builder] 완료({sym}): "
            + json.dumps(
                {
                    "out_dir": res["out_dir"],
                    "total_sec": round(to_float(rec_meta.get("total_sec"), 0.0), 3),
                    "audio": list(res["audio_files"].keys()),
                    "srt": len(res["srt_files"]),
                    "has_copy_url": bool(copy_url),
                    "errors": res["errors"],
                },
                ensure_ascii=False,
            )
        )
        if args.email_only:
            ok_em = _dispatch_mla_email_only(res, copy_page_url=copy_url)
            print(f"[mla_audio_builder] 이메일 전용 발송({sym}): {'성공' if ok_em else '실패'}")
            if ok_em:
                any_ok = True
        elif not args.no_telegram:
            _dispatch_mla_telegram_summary(res, copy_page_url=copy_url)
            any_ok = True
        else:
            any_ok = True

    if not any_ok:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
