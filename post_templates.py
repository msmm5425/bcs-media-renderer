import re
import html
import urllib.parse

import config as cfg
from config import (
    FIXED_SL_PCT,
    LONGTERM_SL_PCT,
    to_float,
)
from video_assets_3d import (
    BRAND_NAME,
    BRAND_FULL,
    WATERMARK_HANDLE,
)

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

VIDEO_FOOTER_NFA_KR = "*본 게시물은 단순 스캐너 데이터 결과값의 시물레이션이며 투자 권유가 아닙니다. (NFA)"
VIDEO_FOOTER_NFA_EN = "*Simulation of algorithmic scanner data outputs only. Not financial advice. (NFA)"

X_POST_DISCLAIMER = (
    "본 계정의 감지가격·SL·참고저항구간(TP)은 포착된 전략 조건에 따른 스캐너 단순 결과값이며, "
    "특정 자산의 매수·매도 권유나 수익 보장이 아닙니다. "
    "가상자산은 원금 손실 위험이 있으며, 모든 투자 판단과 책임은 본인에게 있습니다."
)
RUMBLE_DISCLAIMER_EN = (
    "Detected Price, SL, and Reference Resistance (TP) on this account are merely algorithmic scanner outputs "
    "based on detected strategy criteria and do not constitute a recommendation to buy or sell any specific asset, "
    "nor do they guarantee returns. Digital assets carry risk of principal loss, and you are solely responsible for all investment decisions."
)


def _safe_retry_after(resp, default_sec=3):
    """HTTP 429 응답에서 retry_after 초를 예외 없이 안전 추출"""
    try:
        data = resp.json()
        if isinstance(data, dict):
            return max(1, int(to_float((data.get("parameters") or {}).get("retry_after"), default_sec)))
    except Exception:
        pass
    return default_sec


def _safe_tp_triplet(tps, tp_pcts, ref_price, tp_labels=None):
    """저항선(TP) 3단 리스트 길이 부족 시 IndexError 없이 안전 보정"""
    p = max(to_float(ref_price, 0.0), 1e-8)
    def_tps = [p * 1.08, p * 1.15, p * 1.22]
    def_pcts = [8.0, 15.0, 22.0]
    def_lbls = ["단기 매물대 저항", "1H 주요 저항구간", "상단 확장 저항선"]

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
    """가격대별 최적 소수점 포맷팅 (초저가 밈코인 $0.000001 이하 동적 유효숫자 지원)"""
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
    import math as _m
    nd = min(10, max(6, -int(_m.floor(_m.log10(p))) + 4))
    return f"{p:.{nd}f}"


def _fmt_market_cap(mc_m):
    v = to_float(mc_m, 0.0)
    if v >= 1000.0:
        return f"{v / 1000.0:.2f}B"
    if v >= 100.0:
        return f"{v:.0f}M"
    return f"{v:.1f}M"


def _fmt_hold_duration(hold_minutes, lang="kr_jp"):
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


# =============================================================================
# 1. 텔레그램 브리핑 · 36종 한/일/영 훅 · X / Rumble 포스팅 양식 빌더
# =============================================================================
def _build_supply_overlay_line(res):
    parts = []
    mc_m = to_float(res.get("market_cap_m"), 0.0)
    oi_mc_pct = to_float(res.get("oi_mc_pct"), 0.0)
    turn_mc_pct = to_float(res.get("turn_mc_pct"), 0.0)

    if mc_m >= 1.0:
        parts.append(f"시총 {_fmt_market_cap(mc_m)}")
        parts.append(f"Bybit OI/시총 {oi_mc_pct:.1f}% · 회전 {turn_mc_pct:.1f}%")

    ls_src = str(res.get("ls_source") or "NONE").upper()
    s_val = to_float(res.get("top_ls"), 0.0)
    t_val = to_float(res.get("retail_ls"), 0.0)
    div = to_float(res.get("ls_divergence"), 0.0)
    if div <= 0 and s_val > 0 and t_val > 0:
        div = round(s_val / max(t_val, 0.05), 2)

    src_lbl = {"BINANCE": "BN", "GATE": "GATE", "BITGET": "BG", "BYBIT": "BYBIT", "OKX": "OKX"}.get(ls_src, ls_src)

    if ls_src in ("BINANCE", "GATE", "BITGET") and s_val > 0 and t_val > 0:
        if s_val >= 1.30 and div >= 1.35:
            ls_badge = "🟢고래우위"
        elif (s_val <= 1.05 and t_val >= 2.20) or (s_val < 0.90 and t_val >= 1.80) or (t_val >= 3.00 and div <= 0.65):
            ls_badge = "🔴개미쏠림"
        elif s_val <= 1.10 and t_val >= 2.10 and div <= 0.60:
            ls_badge = "🟠개미편중"
        else:
            ls_badge = "⚪중립"
        parts.append(f"L/S({src_lbl}) 고래 {s_val:.2f} vs 개미 {t_val:.2f} ({div:.2f}x · {ls_badge})")
    elif ls_src in ("BINANCE", "GATE", "BITGET", "BYBIT", "OKX") and t_val > 0:
        ls_badge = "🟢숏쏠림" if t_val <= 0.75 else ("🔴롱과밀" if t_val >= 2.50 else "⚪중립")
        parts.append(f"L/S({src_lbl}) 리테일 {t_val:.2f} ({ls_badge})")

    return f"• 수급심층: {' | '.join(parts)}" if parts else ""


def _build_orderflow_line(res):
    of_data = res.get("orderflow")
    if not isinstance(of_data, dict) or not of_data.get("data_ok"):
        return ""
    parts = []
    fb = of_data.get("fut_taker_buy_pct")
    sb = of_data.get("spot_taker_buy_pct")
    badge = str(of_data.get("summary_badge") or "⚪중립")
    if fb is not None and sb is not None:
        parts.append(f"선물 매수 {to_float(fb):.0f}% / 현물 매수 {to_float(sb):.0f}%({badge})")
    elif fb is not None:
        parts.append(f"선물 매수 {to_float(fb):.0f}%({badge})")
    elif sb is not None:
        parts.append(f"현물 매수 {to_float(sb):.0f}%({badge})")

    oi_q_chg = of_data.get("oi_15m_qty_chg_pct")
    oi_ts = str(of_data.get("oi_ts_kst") or "")
    if oi_q_chg is not None:
        ts_sfx = f"({oi_ts})" if oi_ts else ""
        parts.append(f"15m OI수량 {to_float(oi_q_chg):+.1f}%{ts_sfx}")

    st_u = str(of_data.get("state") or "NEUTRAL").upper()
    short_lvl = "🔴높음" if st_u == "STRONG_SHORT_ATTACK" else ("🟠주의" if st_u in ("CROWDED_LONG_TRAP", "SPOT_DISTRIBUTION") else "🟢낮음")
    parts.append(f"숏압력 {short_lvl}")
    return f"• 오더플로우: {' | '.join(parts)}" if parts else ""


def build_briefing_message(res, now_str=""):
    base = res.get("base_coin") or res.get("base") or ""
    symbol = res.get("symbol", "")
    is_long = bool(res.get("is_long_term") or res.get("track_type") == "TRACK_D")
    title = res.get("track_title", "🐋 [장기 포지션 · 세력 대시세 매집 초입]" if is_long else "🚀 [타점 포착]")
    horizon = res.get("position_horizon", "장기 포지션 (1개월 이상 홀딩 예상)" if is_long else "단기·스윙 포지션")
    score = res.get("score", 88)
    price = to_float(res.get("price"))
    chg = to_float(res.get("change_24h"))
    turn_m = to_float(res.get("turnover_m"))
    oi_m = to_float(res.get("oi_m"))
    oi_ratio = to_float(res.get("oi_ratio"))
    fund = to_float(res.get("funding_pct"))
    htf = res.get("htf_status", "1H 중심선지지")
    rsi15 = to_float(res.get("rsi6_15m"))
    kdj15 = to_float(res.get("kdj_j_15m"))
    ppo15 = res.get("ppo_15m")
    ppo_str = f" · PPO {to_float(ppo15):+.2f}%" if ppo15 is not None else ""

    e_low = to_float(res.get("entry_low"), price * 0.9970)
    e_high = to_float(res.get("entry_high"), price * 1.0015)
    sl_p = to_float(res.get("stop_price"))
    sl_pct = int(round(to_float(res.get("sl_pct"), LONGTERM_SL_PCT if is_long else FIXED_SL_PCT)))
    sl_note = res.get("sl_note", f"장기 고정손절(-{sl_pct}%)" if is_long else f"고정손절(-{sl_pct}%)")

    tps, tp_pcts, tp_labels = _safe_tp_triplet(res.get("tps"), res.get("tp_pcts"), price, res.get("tp_labels"))
    reasons = res.get("reasons") or []
    default_trail = 12.0 if is_long else 5.5
    trail_drop = to_float(res.get("trail_drop_pct"), default_trail)
    trail_str = f"{trail_drop:g}"
    tp3_part = int(round(to_float(res.get("tp3_partial_pct"), 35)))
    rem_part = 100 - tp3_part
    macro_reg_u = str(res.get("macro_regime") or "BTC_NEUTRAL_MACRO").upper()
    regime_label = (
        "1단 BEAR(방어)"
        if macro_reg_u == "BTC_BEAR_MACRO"
        else ("3단 BULL(공격)" if macro_reg_u == "BTC_BULL_MACRO" else "2단 NEUTRAL(매집)")
    )
    tp1_rule = (
        "+18% 도달시 -5% 완충 → 안착·+25%시 본절+1.5%"
        if is_long
        else "터치시 -2% 완충(-3.5%비상) → 안착·+10.5%시 본절+0.5%"
    )

    f_iv_h = to_float(res.get("funding_interval_h"), 8.0)
    f_8h = to_float(
        res.get("funding_8h_pct"),
        round(fund * (8.0 / max(f_iv_h, 1.0)), 4) if f_iv_h > 0 else fund,
    )
    if 0.0 < f_iv_h < 8.0:
        fund_str = f"{fund:+.4f}%({f_iv_h:g}h·8H {f_8h:+.3f}%)"
    else:
        fund_str = f"{fund:+.4f}%"

    lines = [
        f"{title} ${base} ({symbol})",
        f"📌 포지션 구분: 【{horizon}】 | 종합점수: {score}점 | 레짐: {regime_label}",
        f"🕒 포착 시각: {now_str}",
        f"• 현재가: {fmt_price(price)} USDT (24h {chg:+.2f}%)",
        f"• 수급: 거래대금 {turn_m:.1f}M | OI {oi_m:.1f}M (비중 {oi_ratio:.0f}%) | 펀딩 {fund_str}",
    ]
    overlay_line = _build_supply_overlay_line(res)
    if overlay_line:
        lines.append(overlay_line)
    of_line = _build_orderflow_line(res)
    if of_line:
        lines.append(of_line)

    if bool(getattr(cfg, "USE_SIMPLE_TRAILING_100", True)):
        default_cb = float(
            getattr(cfg, "LONG_TRAILING_CALLBACK_PCT", 15.0)
            if is_long
            else getattr(cfg, "SHORT_TRAILING_CALLBACK_PCT", 10.0)
        )
        cb_raw = to_float(res.get("trailing_callback_pct"), 0.0)
        cb_pct = cb_raw if cb_raw > 0.0 else default_cb
        cb_basis = str(res.get("trailing_callback_basis") or "").strip()
        tp1_drop_dist = round(tps[0] * (cb_pct / 100.0), 6)
        arm_stop_px = max(sl_p, tps[0] * (1.0 - cb_pct / 100.0))
        arm_stop_pct = round(((arm_stop_px - price) / max(price, 1e-8)) * 100.0, 1)
        guide_lines = [
            f"• 멀티프레임: {htf} | 15m RSI6 {rsi15:.1f} · J {kdj15:.1f}{ppo_str}",
            "",
            f"🎯 [{'장기 포지션 매매 전략 가이드' if is_long else '매매 전략 가이드'}]",
            f"• 진입 구간: {fmt_price(e_low)} ~ {fmt_price(e_high)} USDT",
            f"• 초기 손절가(SL): {fmt_price(sl_p)} USDT (-{sl_pct}% | Bybit SL 예약)",
            (
                f"• 100% 트레일링 스탑 (Bybit 예약): 발동가(TP1) {fmt_price(tps[0])} (+{to_float(tp_pcts[0]):.1f}%) | "
                f"콜백 {cb_pct:g}% (TP1 기준 폭 {fmt_price(tp1_drop_dist)} USDT · 발동 시 방어선 {arm_stop_pct:+.1f}%)"
            ),
        ]
        if cb_basis:
            guide_lines.append(f"• 콜백 산출 근거: {cb_basis}")
        guide_lines.append(
            f"• 참고 저항선: TP1 {fmt_price(tps[0])} (+{to_float(tp_pcts[0]):.1f}%) · TP2 {fmt_price(tps[1])} (+{to_float(tp_pcts[1]):.1f}%) · TP3 {fmt_price(tps[2])} (+{to_float(tp_pcts[2]):.1f}%)"
        )
        lines.extend(guide_lines)
    else:
        lines.extend([
            f"• 멀티프레임: {htf} | 15m RSI6 {rsi15:.1f} · J {kdj15:.1f}{ppo_str}",
            "",
            f"🎯 [{'장기 포지션 매매 전략 가이드' if is_long else '매매 전략 가이드'}]",
            f"• 진입 구간: {fmt_price(e_low)} ~ {fmt_price(e_high)} USDT",
            f"• 손절가(SL): {fmt_price(sl_p)} USDT (-{sl_pct}% | {sl_note})",
            f"• 1차 구간(TP1·2단계방어): {fmt_price(tps[0])} USDT (+{to_float(tp_pcts[0]):.1f}% | {tp_labels[0]} · {tp1_rule})",
            f"• 2차 구간(TP2·전량 홀딩): {fmt_price(tps[1])} USDT (+{to_float(tp_pcts[1]):.1f}% | {tp_labels[1]} · 돌파시 방어선 TP1({fmt_price(tps[0])}) 상향 고정)",
            f"• 3차 목표(TP3·{tp3_part}% 익절): {fmt_price(tps[2])} USDT (+{to_float(tp_pcts[2]):.1f}% | {tp_labels[2]} · 방어선 TP2 상향 & 잔여 {rem_part}% 고점 -{trail_str}% 트레일링)",
        ])
    if reasons:
        lines.append("\n🔍 [포착 근거]")
        for r in reasons:
            lines.append(f"• {r}")
    if is_long:
        lines.append("\n⚠️ [장기 진입 전 10초 체크]: 30일 내 대형 클리프 언락(Tokenomist) · 바이낸스 유의종목(Monitoring Tag) 여부 확인 권장")
    return "\n".join(lines)


def _pick_triplet(triplets, symbol):
    if not triplets:
        return "", "", ""
    seed = sum(ord(ch) for ch in str(symbol or "BTC"))
    return triplets[seed % len(triplets)]


def build_x_hook_triplet(res):
    """[36종 전략별 한·일·영 네이티브 훅(Hook) 1:1:1 매핑 엔진]"""
    symbol = str(res.get("symbol", ""))
    track_type = str(res.get("track_type", "TRACK_A")).upper()
    r_text = " ".join(str(x) for x in (res.get("reasons") or []))
    title_str = str(res.get("track_title", ""))

    if track_type == "TRACK_D" or res.get("is_long_term"):
        sub_s = str(res.get("sub_strategy", "")).upper()
        if "D6" in sub_s or "스프링" in sub_s:
            return _pick_triplet([
                ("신저가 개미털기(스프링) 후 다개월 바닥선 거래량 동반 재탈환 포착",
                 "安値更新のふるい落とし後、出来高を伴う底値ライン奪還シグナル",
                 "Wyckoff spring sweep below lows followed by high-volume floor reclaim"),
                ("공포 투매 물량 흡수 완료! 바닥선 강하게 재탈환하는 역발상 대시세 초입",
                 "パニック売りを吸収し、底値ラインを力強く奪還する逆張り初動シグナル",
                 "panic sell absorption and strong contrarian base reclaim"),
                ("개미 손절 털어낸 뒤 거래량 터지며 바닥 위로 올라탄 와이코프 스프링 포착",
                 "損切りを巻き込んだ直後に出来高急増で反発するワイコフスプリング",
                 "liquidity shakeout below support with surging volume recovery"),
            ], symbol)
        if "D1" in sub_s:
            return _pick_triplet([
                ("가격 횡보 속 세력 OI·OBV 선행 매집 포착! 조용히 물량 잠기는 대시세 초입",
                 "レンジ推移の中で大口の建玉とOBVが先行して積み上がる静かな仕込み初動",
                 "stealth whale OI and OBV accumulation inside a quiet base"),
                ("티 안 나게 세력 수급이 먼저 뚫린 스텔스 바닥 매집 구간 포착",
                 "目立たない形で大口需給が先行突破したステルス底値仕込みシグナル",
                 "early institutional OBV breakout during silent bottom accumulation"),
            ], symbol)
        if "D2" in sub_s:
            return _pick_triplet([
                ("세력 매집봉 출현 후 거래량 건조 눌림 마무리! 2차 대시세 출발 직전",
                 "大口の買い集め後に出来高が細る押し目を完了した上昇出発直前シグナル",
                 "accumulation candle followed by dry-volume pullback reversal"),
                ("매집봉 지지선 방어 후 거래량 말리며 반등 턴 나오는 세력 눌림목 포착",
                 "大口サポートを維持し、出来高減少から反発に転じた押し目シグナル",
                 "whale demand defense with volume dry-up rebound turn"),
            ], symbol)
        if "D3" in sub_s:
            return _pick_triplet([
                ("30일 장기 박스권 상단 거래량 폭발 첫 돌파! 큰 추세 파동 개시 포착",
                 "30日間の長期レンジ上限を出来高急増で初突破したトレンド開始シグナル",
                 "30-day macro range breakout backed by explosive volume"),
                ("한 달간 응축된 장기 박스권 저항을 거래량 싣고 뚫어낸 대시세 초입",
                 "1か月間凝縮された長期抵抗帯を出来高を伴って突破した大相場初動",
                 "month-long consolidation breakout kicking off a macro trend"),
            ], symbol)
        if "D4" in sub_s:
            return _pick_triplet([
                ("장기 하락추세 탈출 및 4H 50MA 거래량 돌파 안착! 추세 턴어라운드 초입",
                 "長期下落トレンドからの脱出と4時間足50MA突破定着の転換初動",
                 "long-term downtrend breakout above the 4H 50MA with strong volume"),
                ("이중바닥 완성 후 주요 추세선 돌파! 중장기 상승 1파동 시작점 포착",
                 "ダブルボトム完成後に主要トレンドラインを突破した上昇第1波の起点",
                 "double-bottom trendline breakout starting macro wave one"),
            ], symbol)
        if "D5" in sub_s:
            return _pick_triplet([
                ("바닥권 4H PPO·RSI·OBV 3중 강세 다이버전스 완성! 세력 바닥 흡수 포착",
                 "底値圏でのPPO・RSI・OBV三重強気ダイバージェンス完成シグナル",
                 "4H triple bullish divergence across PPO, RSI, and OBV at the bottom"),
                ("하락 에너지는 멈추고 세력 매수세는 유입되는 매크로 바닥 반전 초입",
                 "下落圧力が止まり大口の買いが流入するマクロ底値反転初動",
                 "exhausted selling pressure with macro bottom accumulation"),
            ], symbol)
        return _pick_triplet([
            ("세력 4H·1D 매집 후 대시세 1파동 초입 포착",
             "4時間足と日足での大口仕込み完了後の上昇第1波初動シグナル",
             "4H and daily institutional accumulation launching wave one"),
            ("상위 프레임 바닥 숙성 완료! 세력 수급 결집되는 중장기 대시세 초입",
             "上位足の底固めが完了し大口需給が集中する中長期上昇初動",
             "higher-timeframe base maturity with fresh smart-money inflows"),
        ], symbol)

    if "재진입" in title_str or "재탈환" in r_text:
        return _pick_triplet([
            ("개미털기 바닥 확인 후 거래량 실리며 V자 반등 시도중",
             "ふるい落としの底打ち確認後、出来高を伴うV字反発シグナル",
             "stop-hunt bottom confirmation with a V-shaped volume rebound"),
            ("스탑헌팅 악성 매물 소화 완료! 비과열 구간에서 V자 재탈환 시도중",
             "ストップ狩りの売りを消化し、非過熱圏からV字奪還を狙うシグナル",
             "post-shakeout V-recovery from a non-overheated zone"),
            ("밑꼬리 개미털기 후 매수세 재유입되며 단기 추세 재가동중",
             "下ヒゲのふるい落とし後に買いが再流入する短期トレンド再始動シグナル",
             "lower-wick liquidity flush with renewed buying momentum"),
        ], symbol)

    oi_mc_pct = to_float(res.get("oi_mc_pct"), 0.0)
    top_ls = to_float(res.get("top_ls"), 0.0)
    retail_ls = to_float(res.get("retail_ls"), 0.0)
    ls_div = to_float(res.get("ls_divergence"), 0.0)
    if top_ls >= 1.50 and 0 < retail_ls <= 1.05 and ls_div >= 1.60:
        return _pick_triplet([
            ("고래는 롱 매집, 개미는 숏 쏠림! 스마트머니 포지션 괴리 폭발 초입",
             "クジラはロング、個人はショート偏重のスマートマネー乖離シグナル",
             "whales loading longs against crowded retail shorts"),
            ("탑트레이더 롱 베팅 vs 일반투자자 숏 쏠림! 수급 비대칭 급등 후보 포착",
             "トップトレーダーのロング優位と個人ショート偏重の需給非対称シグナル",
             "smart-money long divergence versus heavy retail shorting"),
        ], symbol)
    if oi_mc_pct >= 15.0:
        return _pick_triplet([
            ("시총 대비 선물 OI 압축 임계치 도달! 레버리지 화약고 점화 초입 포착",
             "時価総額に対する先物建玉の圧縮が臨界点に達したレバレッジ点火初動",
             "high futures OI-to-market-cap compression nearing ignition"),
            ("과적재된 선물 OI에 매수 거래량 점화! 강한 변동성 분출 직전 타점",
             "積み上がった先物建玉に買い出来高が点火したボラティリティ噴出直前",
             "loaded futures open interest igniting with buy-side volume"),
        ], symbol)

    if track_type == "TRACK_H":
        return _pick_triplet([
            ("최근 급등 대장주 Top 5 발사 직전 DNA 패턴과 일치하는 초입 포착",
             "直近急騰トップ5銘柄の発射直前チャートDNAに一致した初動シグナル",
             "pre-breakout DNA matching recent top 5 gainer launches"),
            ("최근 시장을 주도한 급등주들의 발사 직전 차트 공식을 그대로 닮은 초입",
             "市場を牽引した急騰銘柄の発射直前パターンを再現した初動シグナル",
             "high-momentum launchpad pattern mirrored from market leaders"),
            ("급등주 역추적 알고리즘이 포착한 에너지 응축·거래량 점화 초입 타점",
             "急騰銘柄アルゴリズムが捉えたエネルギー凝縮と出来高点火の初動",
             "algorithmic compression and volume ignition launchpad setup"),
        ], symbol)
    if track_type == "TRACK_E":
        return _pick_triplet([
            ("24H 저점 유동성 스윕(개미털기) 직후 강한 반전 매수세 유입중",
             "24時間安値の流動性スイープ直後に強い反転買いが流入したシグナル",
             "24H low liquidity sweep followed by strong reversal buying"),
            ("전저점 스탑헌팅 아래꼬리 흡수 후 강세 다이버전스와 함께 급반전 시도중",
             "直近安値のストップ狩りを吸収し強気ダイバージェンスで反転するシグナル",
             "stop-hunt wick absorption with bullish divergence reversal"),
            ("저점 이탈 공포 물량을 세력이 받아먹고 지지선 탈환하는 SFP 반전 타점",
             "安値割れの投げ売りを大口が吸収しサポートを奪還するSFP反転シグナル",
             "swing failure pattern reclaiming key support after a flush"),
        ], symbol)
    if track_type == "TRACK_F":
        return _pick_triplet([
            ("비트코인 흔들림 속에서도 역행 강세 보이는 상대강도 대장주 포착",
             "ビットコイン調整局面でも逆行高を見せる相対強度リーダー銘柄シグナル",
             "strong relative strength outperforming Bitcoin weakness"),
            ("시장 조정장에서도 고점권 버티며 독주하는 상대강도(RS) 1티어 주도주",
             "相場全体の調整をものともせず高値圏を維持する相対強度トップ銘柄",
             "tier-1 relative strength leader holding near highs"),
            ("비트코인 약세를 무시하고 OBV 신고가와 함께 치고 나가는 역행 대장주",
             "ビットコイン弱含みを無視しOBV高値更新で上昇する逆行リーダー銘柄",
             "counter-trend leader breaking OBV highs despite BTC dip"),
        ], symbol)
    if track_type == "TRACK_G":
        return _pick_triplet([
            ("깊은 음수 펀딩비와 OI 집중 속 숏스퀴즈 강제청산 초입 포착",
             "深いマイナス金利と建玉集中によるショートスクイーズ初動シグナル",
             "deep negative funding and high OI triggering a short squeeze"),
            ("과도하게 쌓인 숏 포지션 위에 매수 폭발! 연쇄 숏스퀴즈 발사 직전",
             "積み上がったショートに買いが殺到する連鎖ショートスクイーズ直前",
             "crowded short positions facing an explosive liquidation squeeze"),
            ("음수 펀딩비 연료 가득 찬 상태에서 저항선 돌파하는 숏스퀴즈 초입 타점",
             "マイナス金利を燃料に抵抗線を突破するショートスクイーズ初動シグナル",
             "resistance breakout fueled by heavy negative funding shorts"),
        ], symbol)
    if track_type == "TRACK_C":
        if str(res.get("sub_strategy") or "").upper() == "C_ATR":
            return _pick_triplet([
                ("강한 1파 상승 후 20EMA 정석 눌림 지지! 추세 재가속 2파 초입 포착",
                 "力強い第1波上昇後の20EMA押し目サポートからの第2波反発初動シグナル",
                 "classic ATR-normalized pullback bouncing off the 20 EMA into wave two"),
                ("건강한 거래량 건조 눌림 마무리! 20EMA 위 반등 양봉으로 2차 파동 시동",
                 "健全な出来高減少の押し目を終え、20EMA上での反発陽線で第2波始動",
                 "healthy low-volume trend pullback reclaiming momentum above the 20 EMA"),
            ], symbol)
        return _pick_triplet([
            ("급등 대장주 핵심 눌림목 지지 후 2차 파동 시도중",
             "急騰リーダー銘柄の重要押し目サポートからの第2波上昇シグナル",
             "healthy leader pullback bouncing into a second upward wave"),
            ("1파 급등 후 거래량 건조 조정 마무리! 피보나치 핵심 지지선 반등 타점",
             "第1波急騰後の出来高減少調整を終えフィボナッチ支持線で反発するシグナル",
             "volume-dry Fibonacci retracement bounce after wave one"),
            ("대장주 건강한 눌림목 소화 완료! 5분봉 추세 전환과 함께 2차 상승 시동",
             "健全な押し目を消化し5分足トレンド転換とともに第2波へ移行するシグナル",
             "5m market structure shift launching wave two from support"),
        ], symbol)
    if track_type == "TRACK_B":
        if str(res.get("sub_strategy") or "").upper() == "B_HTF":
            return _pick_triplet([
                ("24H 전고점 직하 압착 · Higher Low 에너지 응축 돌파 선취매 포착",
                 "24時間高値直下での圧縮と安値切り上げからのブレイク先回りシグナル",
                 "tight coil beneath the 24H high with higher lows priming a breakout"),
                ("고점 매물대 바로 아래서 거래량 싣고 압착 중인 24H 돌파 선취매 타점",
                 "高値抵抗帯の直下で出来高を伴い圧縮する24時間高値先回りシグナル",
                 "high-tight flag coiling directly beneath 24H resistance with volume"),
            ], symbol)
        return _pick_triplet([
            ("거래량이 살아나면서 24H 전고점 돌파 시도중",
             "出来高の急増を伴う24時間高値ブレイクアウトシグナル",
             "24H structural high breakout backed by surging volume"),
            ("24시간 주요 저항선을 건전한 양봉과 거래량으로 뚫어낸 구조 돌파 초입",
             "24時間主要抵抗線を力強い陽線と出来高で突破した構造ブレイク初動",
             "clean bullish candle breaking key 24H resistance with volume"),
            ("돌파 후 지지 전환(S-R Flip) 확인! 매물벽 소화하고 상방 확장 시도중",
             "ブレイク後のロールリバーサルを確認し上値拡大を狙うシグナル",
             "confirmed support-resistance flip ready for upside expansion"),
        ], symbol)
    if track_type == "TRACK_A" or "응축" in r_text or "스퀴즈" in r_text:
        return _pick_triplet([
            ("박스권 에너지 응축 후 거래량 살아나며 추세 전환중",
             "レンジでのエネルギー凝縮後、出来高回復とともにトレンド転換するシグナル",
             "tight volatility squeeze firing upward with fresh volume"),
            ("볼린저·켈트너 초응축(TTM 스퀴즈) 상방 발사! 매수 델타 유입 초입",
             "TTMスクイーズの極限収縮から上放れし買いデルタが流入した初動",
             "TTM squeeze breakout with strong positive buy-side delta"),
            ("좁아진 변동성 박스를 거래량 싣고 뚫어내는 에너지 폭발 초입 포착",
             "狭まったボラティリティレンジを出来高を伴って上抜ける爆発初動",
             "compressed range breakout with expanding buy momentum"),
        ], symbol)
    if "음수 펀딩" in r_text:
        return (
            "숏 스퀴즈 수급 유입되며 단기 추세 반등 시도중",
            "ショートスクイーズ需給の流入による短期トレンド反発シグナル",
            "short-squeeze buying flow driving a bullish reversal",
        )
    return (
        "눌림목 거래량 건조 후 수급 살아나며 반등 시도중",
        "押し目での出来高減少後、需給回復とともに反発を狙うシグナル",
        "dry-volume pullback followed by fresh bullish demand",
    )


def build_x_hook_pair(res):
    ko, jp, _ = build_x_hook_triplet(res)
    return ko, jp


def build_x_hook_line(res):
    return build_x_hook_triplet(res)[0]


def build_x_post_message(res):
    """[X 포스팅 양식] 실시간 감지 중립화 양식 · 3안 일본어 헤더 · 감지가격/SL/참고저항구간(tp) · 강화 면책 문구"""
    base = str(res.get("base_coin") or res.get("base") or str(res.get("symbol", "")).replace("USDT", "")).upper()
    symbol = str(res.get("symbol", "")).upper()
    is_long = bool(res.get("is_long_term") or res.get("track_type") == "TRACK_D")
    price = to_float(res.get("price"))
    e_low = to_float(res.get("entry_low"), price * 0.9970)
    e_high = to_float(res.get("entry_high"), price * 1.0015)
    sl_p = to_float(res.get("stop_price"))

    tps, _, _ = _safe_tp_triplet(res.get("tps"), res.get("tp_pcts"), price)

    jp_header = "リアルタイムコインスキャナー検出銘柄📊\n#仮想通貨 #アルトコイン\n\n"
    footer_tags = f"#코인시황 #코인신호 #코인 #재테크 #{base}" if base else "#코인시황 #코인신호 #코인 #재테크"
    long_line = "【장기전략포착】\n" if is_long else ""

    return (
        f"{jp_header}"
        f"{long_line}"
        "🔺️실시간 코인 검색기에 포착된 종목😎\n\n"
        f"${base} ({symbol})\n\n"
        f"- 감지가격: {fmt_price(e_low)} ~ {fmt_price(e_high)} USDT\n"
        f"- SL: {fmt_price(sl_p)} (전략 무효화 기준)\n"
        "- 참고저항구간(tp)\n"
        f"- tp1: {fmt_price(tps[0])}\n"
        f"- tp2: {fmt_price(tps[1])}\n"
        f"- tp3: {fmt_price(tps[2])}\n\n"
        "여러분은 어떤 코인에 관심이 있으신가요?\n\n"
        f"{footer_tags}\n\n"
        f"{X_POST_DISCLAIMER}"
    )


def build_rumble_signal_post_message(res):
    """[럼블(Rumble) 포착 업로드용 1탭 복사 양식 — X 중립화 기준과 100% 통일]"""
    base = str(res.get("base_coin") or res.get("base") or str(res.get("symbol", "")).replace("USDT", "")).upper()
    symbol = str(res.get("symbol", "")).upper()
    is_long = bool(res.get("is_long_term") or res.get("track_type") == "TRACK_D")
    price = to_float(res.get("price"))
    e_low = to_float(res.get("entry_low"), price * 0.9970)
    e_high = to_float(res.get("entry_high"), price * 1.0015)
    sl_p = to_float(res.get("stop_price"))
    tps, _, _ = _safe_tp_triplet(res.get("tps"), res.get("tp_pcts"), price)

    long_prefix = "【Long-Term Strategy Captured】\n" if is_long else ""
    title_prefix = "[Long-Term] " if is_long else ""
    rumble_title = f"{title_prefix}${base} ({symbol}) {BRAND_FULL} Detection | Reference Resistance Levels"
    hashtags_en = f"#{base} #Crypto #Altcoin #CryptoScanner #ChartAnalysis #Bybit #BCS"
    rumble_desc = (
        f"{long_prefix}"
        f"🔺️Detected on the {BRAND_FULL} ({BRAND_NAME})😎\n\n"
        f"${base} ({symbol})\n\n"
        f"- Detected Price: {fmt_price(e_low)} ~ {fmt_price(e_high)} USDT\n"
        f"- SL: {fmt_price(sl_p)} (Strategy Invalidation)\n"
        "- Reference Resistance (TP)\n"
        f"- TP1: {fmt_price(tps[0])}\n"
        f"- TP2: {fmt_price(tps[1])}\n"
        f"- TP3: {fmt_price(tps[2])}\n\n"
        "Which coins are you interested in right now?\n\n"
        f"{hashtags_en}\n\n"
        f"{RUMBLE_DISCLAIMER_EN}"
    )

    return (
        f"<b>📺 [Rumble 영문 포착 복사 양식 · ${html.escape(base)}]</b>\n"
        f"🔗 업로드: https://rumble.com/upload.php\n\n"
        f"<b>1) Title (터치 복사)</b>\n<code>{html.escape(rumble_title)}</code>\n\n"
        f"<b>2) Description (해시태그 포함 · 터치 복사)</b>\n<pre>{html.escape(rumble_desc)}</pre>"
    )


def build_rumble_profit_post_message(vp):
    """[럼블(Rumble) 사후 추적 리플레이 업로드용 1탭 복사 양식 — 중립화 통일]"""
    base = str(vp.get("base_coin") or str(vp.get("symbol", "")).replace("USDT", "")).upper()
    symbol = str(vp.get("symbol", "")).upper()
    is_long = bool(vp.get("is_long_term") or vp.get("track_type") == "TRACK_D")
    entry_p = to_float(vp.get("entry_price"))
    exit_p = to_float(vp.get("exit_price"), entry_p)
    tot_pct = to_float(vp.get("realized_weighted_pct"))
    max_fav = to_float(vp.get("max_favorable_pct"), tot_pct)
    hold_en = _fmt_hold_duration(vp.get("hold_minutes", 60), lang="en")

    long_prefix = "【Long-Term Strategy】\n" if is_long else ""
    title_prefix = "[Long-Term] " if is_long else ""
    rumble_title = f"{title_prefix}${base} ({symbol}) +{tot_pct:.2f}% Tracking Replay | {BRAND_FULL}"
    hashtags_en = f"#{base} #Crypto #Altcoin #ChartReplay #CryptoScanner #Bybit #BCS"
    rumble_desc = (
        f"{long_prefix}"
        f"🎯 {BRAND_FULL} ({BRAND_NAME}) Chart Tracking Replay 😎\n\n"
        f"${base} ({symbol})\n"
        f"- Detected Price: {fmt_price(entry_p)} USDT\n"
        f"- End Price: {fmt_price(exit_p)} USDT\n"
        f"- Peak Move: +{max_fav:.1f}%\n"
        f"- Reference Move: +{tot_pct:.2f}% (Tracked {hold_en})\n\n"
        "Which coins are you watching right now?\n"
        "Follow and turn on notifications for real-time scanner alerts!\n\n"
        f"{hashtags_en}\n\n"
        f"{RUMBLE_DISCLAIMER_EN}"
    )

    return (
        f"<b>📺 [Rumble 영문 리플레이 복사 양식 · ${html.escape(base)}]</b>\n"
        f"🔗 업로드: https://rumble.com/upload.php\n\n"
        f"<b>1) Title (터치 복사)</b>\n<code>{html.escape(rumble_title)}</code>\n\n"
        f"<b>2) Description (해시태그 포함 · 터치 복사)</b>\n<pre>{html.escape(rumble_desc)}</pre>"
    )


def build_x_intent_reply_markup(x_post_text, button_label="🚀 X(트위터) 앱에 본문 자동 입력하기"):
    encoded_text = urllib.parse.quote(str(x_post_text or ""), safe="")
    intent_url = clean_url(f"{SCHEME}x.com/intent/post?text={encoded_text}")
    return {"inline_keyboard": [[{"text": button_label, "url": intent_url}]]}


def build_v2_x_post_message(res):
    """[V2 포착 전용 · 기존 스캐너 미연결] 영어 원문 + 해시태그 최대 2개."""
    from copy_master import build_v2_x_post_message as _v2_x

    return _v2_x(res)


def build_v2_rumble_signal_post_message(res):
    """[V2 포착 전용 · 기존 스캐너 미연결] Rumble 영문 원문 + 한국어 1탭 복사 안내."""
    from copy_master import build_v2_rumble_signal_post_message as _v2_rumble

    return _v2_rumble(res)


def build_v2_youtube_signal_post_message(res, display_tps=None, recipe_doc=None):
    """[V2 포착 전용 · 기존 스캐너 미연결] YouTube 영문 원문 + 한국어 1탭 복사 안내."""
    from copy_master import build_v2_youtube_signal_post_message as _v2_yt

    return _v2_yt(res, display_tps=display_tps, recipe_doc=recipe_doc)


def build_v2_telegram_signal_bundle(res, duration_sec=102.0, snapshot_path="", recipe_path="", display_tps=None, recipe_doc=None):
    """[V2 포착 전용 · 기존 스캐너 미연결] 텔레그램 한국어 관리 알림 패키지."""
    from copy_master import build_v2_telegram_signal_bundle as _v2_tg

    return _v2_tg(
        res,
        duration_sec=duration_sec,
        snapshot_path=snapshot_path,
        recipe_path=recipe_path,
        display_tps=display_tps,
        recipe_doc=recipe_doc,
    )


# =============================================================================
# 2. 공통 자막 스펙 (B.C.S · 포착된 전략사유 예고 훅 · 팔로우 · Rumble 채널방문)
# =============================================================================
def _unified_opening_spec(lang="kr_jp", step_str="1 / 5"):
    if lang == "en":
        return {
            "step": step_str, "tag": "INTRO",
            "l1": f"Hello, this is {BRAND_NAME} 👋",
            "l2": f"{WATERMARK_HANDLE} Output Simulation",
            "sub": "",
            "tts_text": "Hello, this is B C S.",
        }
    return {
        "step": step_str, "tag": "INTRO",
        "l1": f"안녕하세요, {BRAND_NAME}입니다 👋",
        "l2": f"X · {WATERMARK_HANDLE} 결과값 시물레이션",
        "sub": f"こんにちは、{BRAND_NAME}です！X · {WATERMARK_HANDLE} 結果シミュレーション",
        "tts_text": "こんにちは、ビーシーエスです。",
    }


def _unified_hook_spec(base, is_profit=False, lang="kr_jp", step_str="2 / 5"):
    """오프닝 직후 시청 지속시간(리텐션) 극대화 자막 ('포착된 전략사유' 통일)"""
    if lang == "en":
        l2_en = f"${base} detection complete!" if is_profit else f"${base} has been detected!"
        return {
            "step": step_str, "tag": "HOOK",
            "l1": "The detected strategy reason is revealed at the end — stay tuned! 👀",
            "l2": l2_en,
            "sub": "",
            "tts_text": "The detected strategy reason is revealed at the end of this video, so make sure to watch until the finish.",
        }
    l2_kr = f"${base} 감지 완료!" if is_profit else f"${base} 감지되었습니다!"
    sub_jp = f"${base} 検出完了！動画の最後に検出された戦略理由が出ます！"
    return {
        "step": step_str, "tag": "HOOK",
        "l1": "영상 끝에 포착된 전략사유가 나오니 꼭 확인하세요 👀",
        "l2": l2_kr,
        "sub": sub_jp,
        "tts_text": "動画の最後に検出された戦略理由が出ますので、ぜひ最後までご確認ください。",
    }


def _unified_follow_spec(lang="kr_jp", step_str="4 / 5"):
    if lang == "en":
        return {
            "step": step_str, "tag": "FOLLOW",
            "l1": "Follow to receive real-time alerts! 🔔",
            "l2": f"{WATERMARK_HANDLE} Real-Time Crypto Scanner Alerts",
            "sub": "",
            "tts_text": "Follow to receive real-time alerts!",
        }
    return {
        "step": step_str, "tag": "FOLLOW",
        "l1": "팔로우 하시면 실시간 알림을 받을 수 있습니다! 🔔",
        "l2": f"X · {WATERMARK_HANDLE} 실시간 코인 스캐너 알림",
        "sub": f"フォローするとリアルタイム通知を受け取れます！ · {WATERMARK_HANDLE}",
        "tts_text": "フォローするとリアルタイム通知を受け取れます！よろしくお願いします！",
    }


def _rumble_en_channel_cta_spec(step_str="5 / 6"):
    return {
        "step": step_str, "tag": "CHANNEL",
        "l1": "Visit our channel to watch real-time chart videos!",
        "l2": f"Live Chart Alerts · {WATERMARK_HANDLE}",
        "sub": "",
        "tts_text": "Visit our channel to watch real-time chart videos.",
    }
# === END OF FILE ===
