"""Public-safe formatting & X intent utilities for bcs-media-renderer (ZERO strategy specs or internal parameters)."""

import math
import re
import urllib.parse

from config import to_float

try:
    from api import clean_url
except Exception:
    def clean_url(raw_url):
        s = str(raw_url or "").strip()
        s = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\2", s)
        s = s.replace("[", "").replace("]", "")
        if not s.startswith("http"):
            s = ("ht" + "tps://") + s.lstrip("/")
        return s

SCHEME = "ht" + "tps://"

VIDEO_FOOTER_NFA_KR = "*본 게시물은 단순 스캐너 데이터 결과값의 시뮬레이션이며 투자 권유가 아닙니다. (NFA)"
VIDEO_FOOTER_NFA_EN = "*Simulation of algorithmic scanner data outputs only. Not financial advice. (NFA)"


def _safe_retry_after(resp, default_sec=3):
    """Safely extract retry_after seconds from HTTP 429 JSON response."""
    try:
        data = resp.json()
        if isinstance(data, dict):
            return max(1, int(to_float((data.get("parameters") or {}).get("retry_after"), default_sec)))
    except Exception:
        pass
    return default_sec


def _safe_tp_triplet(tps, tp_pcts, ref_price, tp_labels=None):
    """Safely normalize a 3-level overhead resistance list without IndexError."""
    p = max(to_float(ref_price, 0.0), 1e-8)
    def_tps = [p * 1.08, p * 1.15, p * 1.22]
    def_pcts = [8.0, 15.0, 22.0]
    def_lbls = ["Short-Term Supply", "1H Key Resistance", "Upper Extension"]

    raw_tps = list(tps) if isinstance(tps, (list, tuple)) else []
    raw_pcts = list(tp_pcts) if isinstance(tp_pcts, (list, tuple)) else []
    raw_lbls = list(tp_labels) if isinstance(tp_labels, (list, tuple)) else []

    out_tps = [
        to_float(raw_tps[i], def_tps[i]) if (i < len(raw_tps) and to_float(raw_tps[i], 0.0) > 0) else def_tps[i]
        for i in range(3)
    ]
    out_pcts = [
        round(to_float(raw_pcts[i], def_pcts[i]), 1)
        if i < len(raw_pcts)
        else round((out_tps[i] - p) / p * 100.0, 1)
        for i in range(3)
    ]
    out_lbls = [
        str(raw_lbls[i]) if (i < len(raw_lbls) and str(raw_lbls[i]).strip()) else def_lbls[i]
        for i in range(3)
    ]
    return out_tps, out_pcts, out_lbls


def fmt_price(price):
    """Adaptive decimal price formatting (including micro-cap memecoins < $0.000001)."""
    p = to_float(price, 0.0)
    if p <= 0:
        return "0.0000"
    if p >= 1000:
        return f"{p:,.2f}"
    if p >= 10:
        return f"{p:.3f}"
    if p >= 1:
        return f"{p:.4f}"
    if p >= 0.01:
        return f"{p:.5f}"
    if p >= 0.0001:
        return f"{p:.6f}"
    nd = min(10, max(6, -int(math.floor(math.log10(p))) + 4))
    return f"{p:.{nd}f}"


def _fmt_market_cap(mc_m):
    v = to_float(mc_m, 0.0)
    if v >= 1000.0:
        return f"{v / 1000.0:.2f}B"
    if v >= 100.0:
        return f"{v:.0f}M"
    return f"{v:.1f}M"


def _fmt_hold_duration(hold_minutes, lang="en"):
    m = max(1, int(to_float(hold_minutes, 1)))
    if lang == "en":
        if m < 60:
            return f"{m}m"
        h, rem_m = divmod(m, 60)
        if h < 24:
            return f"{h}h {rem_m}m" if rem_m > 0 else f"{h}h"
        d, rem_h = divmod(h, 24)
        return f"{d}d {rem_h}h" if rem_h > 0 else f"{d}d"
    if m < 60:
        return f"{m}분"
    h, rem_m = divmod(m, 60)
    if h < 24:
        return f"{h}시간 {rem_m}분" if rem_m > 0 else f"{h}시간"
    d, rem_h = divmod(h, 24)
    return f"{d}일 {rem_h}시간" if rem_h > 0 else f"{d}일"


def build_x_intent_reply_markup(x_post_text, button_label="🚀 X(트위터) 앱에 본문 자동 입력하기"):
    encoded_text = urllib.parse.quote(str(x_post_text or ""), safe="")
    intent_url = clean_url(f"{SCHEME}x.com/intent/post?text={encoded_text}")
    return {"inline_keyboard": [[{"text": button_label, "url": intent_url}]]}
