"""
B.C.S 중앙 문구 · 로케일 마스터 사전 (Single Source of Truth).

목적:
1. X · Rumble · YouTube 공용 영문 차트 마스터(1종)의 시네마 자막, 9개 활성 로케일(+한국어 기준/선택) TTS 대본,
   X 영어 원문(해시태그 최대 2개), Rumble 영어 원문, YouTube 9개국 메타데이터, 텔레그램 한국어 관리 알림을
   한곳에서 관리합니다.
2. 한국어 기준 문구(ko)를 중심으로 모든 외국어 문구가 대조·정리되어 있어,
   한국어로 문구/자막/알림을 쉽게 검토·수정할 수 있습니다.
3. 팁/후원/Rumble Wallet 문구 0% 원칙 및 zh-TW 간체자 혼입 금지 원칙을 자동 검증합니다.
"""

import base64
import html
import json
import os
import re

from config import FIXED_SL_PCT, LONGTERM_SL_PCT, to_float
from video_assets_3d import BRAND_FULL, BRAND_NAME, WATERMARK_HANDLE

UPLOAD_TITLE_MAX_LEN = 100
X_PROFILE_URL = "https://x.com/bcs_scn"
YOUTUBE_CHANNEL_URL = "https://www.youtube.com/@bcs_scn"
FREE_TELEGRAM_URL = (
    os.getenv("FREE_CHANNEL_URL", "").strip()
    or "https://t.me/bcs_scn_247"
)
FREE_TRIAL_EVENT_LINE = "Free trial event is now live."
YOUTUBE_SOCIAL_LINKS_EN = f"Telegram Free Review Channel: {FREE_TELEGRAM_URL}\n{FREE_TRIAL_EVENT_LINE}"
RUMBLE_SOCIAL_LINKS_EN = YOUTUBE_SOCIAL_LINKS_EN
COPY_PAGE_BASE_URL = os.getenv("BCS_COPY_PAGE_URL", "").strip()
COUNTRY_BUTTON_LABELS = {
    "ja": "🇯🇵 일본어",
    "de": "🇩🇪 독일어",
    "zh_tw": "🇹🇼 대만(번체)",
    "es": "🇪🇸 스페인어",
    "ar": "🇸🇦 아랍어",
    "fr": "🇫🇷 프랑스어",
    "ru": "🇷🇺 러시아어",
    "pt_br": "🇧🇷 포르투갈어",
}


# =============================================================================
# 1. 표준 유튜브 다국어 오디오 · 메타데이터 로케일 테이블
#    - Tier 0 (원본 고정): en-US
#    - Tier 1 (핵심 우선): ja-JP, de-DE, zh-TW  (ko-KR은 활성 더빙군에서 제외, 관리/편집 기준 보관)
#    - Tier 2 (고단가 확장): es-419 (TTS: es-MX), ar-XA (TTS: ar-SA), fr-FR
#    - Tier 3 (트래픽 확장): ru-RU, pt-BR
# =============================================================================
YOUTUBE_LOCALE_SPECS = [
    {
        "key": "en",
        "tier": 0,
        "name": "English",
        "name_ko": "영어 (원본 고정)",
        "locale": "en-US",
        "tts_locale": "en-US",
        "yt_code": "en",
        "file_suffix": "en",
        "active": True,
        "is_original": True,
        "rtl": False,
        "coverage": "미국·영국·캐나다·호주·싱가포르·글로벌",
    },
    {
        "key": "ja",
        "tier": 1,
        "name": "Japanese",
        "name_ko": "일본어",
        "locale": "ja-JP",
        "tts_locale": "ja-JP",
        "yt_code": "ja",
        "file_suffix": "ja",
        "active": True,
        "is_original": False,
        "rtl": False,
        "coverage": "일본",
    },
    {
        "key": "de",
        "tier": 1,
        "name": "German",
        "name_ko": "독일어",
        "locale": "de-DE",
        "tts_locale": "de-DE",
        "yt_code": "de",
        "file_suffix": "de",
        "active": True,
        "is_original": False,
        "rtl": False,
        "coverage": "독일·스위스·오스트리아 (DACH)",
    },
    {
        "key": "zh_tw",
        "tier": 1,
        "name": "Chinese (Traditional)",
        "name_ko": "번체 중국어",
        "locale": "zh-TW",
        "tts_locale": "zh-TW",
        "yt_code": "zh-TW",
        "file_suffix": "zh_tw",
        "active": True,
        "is_original": False,
        "rtl": False,
        "coverage": "대만·홍콩·싱가포르·해외 화교 (간체 제외)",
    },
    {
        "key": "es",
        "tier": 2,
        "name": "Spanish (LatAm/US)",
        "name_ko": "스페인어 (중립 라틴/멕시코)",
        "locale": "es-419",
        "tts_locale": "es-MX",
        "yt_code": "es-419",
        "file_suffix": "es",
        "active": True,
        "is_original": False,
        "rtl": False,
        "coverage": "미국 히스패닉·중남미·스페인",
    },
    {
        "key": "ar",
        "tier": 2,
        "name": "Arabic (MSA)",
        "name_ko": "아랍어 (표준 MSA/사우디)",
        "locale": "ar-XA",
        "tts_locale": "ar-SA",
        "yt_code": "ar",
        "file_suffix": "ar",
        "active": True,
        "is_original": False,
        "rtl": True,
        "coverage": "UAE·사우디·카타르·쿠웨이트 등 중동 전역",
    },
    {
        "key": "fr",
        "tier": 2,
        "name": "French",
        "name_ko": "프랑스어",
        "locale": "fr-FR",
        "tts_locale": "fr-FR",
        "yt_code": "fr",
        "file_suffix": "fr",
        "active": True,
        "is_original": False,
        "rtl": False,
        "coverage": "프랑스·스위스·벨기에·캐나다(퀘벡)",
    },
    {
        "key": "ru",
        "tier": 3,
        "name": "Russian",
        "name_ko": "러시아어",
        "locale": "ru-RU",
        "tts_locale": "ru-RU",
        "yt_code": "ru",
        "file_suffix": "ru",
        "active": True,
        "is_original": False,
        "rtl": False,
        "coverage": "카자흐스탄·우크라이나·CIS·두바이 거주권",
    },
    {
        "key": "pt_br",
        "tier": 3,
        "name": "Portuguese (Brazil)",
        "name_ko": "포르투갈어 (브라질)",
        "locale": "pt-BR",
        "tts_locale": "pt-BR",
        "yt_code": "pt-BR",
        "file_suffix": "pt_br",
        "active": True,
        "is_original": False,
        "rtl": False,
        "coverage": "브라질·포르투갈",
    },
    {
        "key": "ko",
        "tier": 1,
        "name": "Korean",
        "name_ko": "한국어 (검토·수정 기준 · 더빙 1군 제외)",
        "locale": "ko-KR",
        "tts_locale": "ko-KR",
        "yt_code": "ko",
        "file_suffix": "ko",
        "active": False,
        "is_original": False,
        "rtl": False,
        "coverage": "한국어 검토·대조 및 선택 생성용 (1군 자동 더빙 제외)",
    },
]

LOCALE_SPEC_BY_KEY = {row["key"]: row for row in YOUTUBE_LOCALE_SPECS}
SIGNAL_YOUTUBE_ACTIVE_LANGS = tuple(row["key"] for row in YOUTUBE_LOCALE_SPECS if row["active"])
SIGNAL_MLA_DUB_LANGS = tuple(row["key"] for row in YOUTUBE_LOCALE_SPECS if row["active"] and not row["is_original"])
ALL_KNOWN_LOCALE_KEYS = tuple(row["key"] for row in YOUTUBE_LOCALE_SPECS)

# =============================================================================
# 1-B. YouTube Data API v3 무인 업로드 단일 진실 원천 (한국어 전면 차단 · 자동 더빙 대응)
# =============================================================================
YT_DEFAULT_LANGUAGE = "en"
YT_DEFAULT_AUDIO_LANGUAGE = "en"
YT_BLOCKED_LOCALES = {"ko", "ko-kr", "ko_kr"}

# 자막(.srt) API 업로드 고정 3개국 (일일 공용 할당량 400 x 3 = 1,200유닛 최적화)
YT_SUBTITLE_LOCALES = ["es", "pt-BR", "ja"]

# 제목·설명(localizations) 등록 대상 (영어 원본 자동 더빙 공식 지원 언어 기준, 추가 0유닛)
YT_LOCALIZATION_LOCALES_REVENUE = ["es", "pt-BR", "ja", "de", "fr", "it", "nl", "pl", "ar"]
YT_LOCALIZATION_LOCALES_GROWTH = [
    "es", "pt-BR", "ja", "de", "fr", "it", "nl", "pl", "ar",
    "id", "hi", "ru", "uk", "bn",
]

# YouTube BCP-47 코드 <-> 내부 키 명시적 양방향 매핑
YT_BCP47_TO_INTERNAL_KEY = {
    "en": "en",
    "es": "es",
    "pt-br": "pt_br",
    "pt_br": "pt_br",
    "pt": "pt_br",
    "ja": "ja",
    "de": "de",
    "fr": "fr",
    "it": "it",
    "nl": "nl",
    "pl": "pl",
    "ar": "ar",
    "id": "id",
    "hi": "hi",
    "ru": "ru",
    "uk": "uk",
    "bn": "bn",
    "zh-tw": "zh_tw",
    "zh_tw": "zh_tw",
    "ko": "ko",
    "ko-kr": "ko",
    "ko_kr": "ko",
}

INTERNAL_KEY_TO_YT_BCP47 = {
    "en": "en",
    "es": "es",
    "pt_br": "pt-BR",
    "ja": "ja",
    "de": "de",
    "fr": "fr",
    "it": "it",
    "nl": "nl",
    "pl": "pl",
    "ar": "ar",
    "id": "id",
    "hi": "hi",
    "ru": "ru",
    "uk": "uk",
    "bn": "bn",
    "zh_tw": "zh-TW",
    "ko": "ko",
}


def is_blocked_yt_locale(code):
    """한국어(ko, ko-KR, ko_KR) 등 차단 대상 로케일 여부(대소문자 무시)."""
    norm = str(code or "").strip().lower().replace("_", "-")
    if not norm:
        return False
    return (
        norm in {x.lower().replace("_", "-") for x in YT_BLOCKED_LOCALES}
        or norm == "ko"
        or norm.startswith("ko-")
    )


def normalize_yt_bcp47_code(code):
    """임의 로케일 키를 YouTube Data API v3 표준 BCP-47 코드로 정규화 (예: pt_br -> pt-BR)."""
    raw = str(code or "").strip()
    if not raw:
        return ""
    low = raw.lower()
    if is_blocked_yt_locale(low):
        return "ko"
    internal = YT_BCP47_TO_INTERNAL_KEY.get(low) or YT_BCP47_TO_INTERNAL_KEY.get(low.replace("-", "_"))
    if internal and internal in INTERNAL_KEY_TO_YT_BCP47:
        return INTERNAL_KEY_TO_YT_BCP47[internal]
    return raw


def yt_bcp47_to_internal_key(code):
    """YouTube BCP-47 코드 -> copy_master 내부 키 변환 (예: pt-BR -> pt_br)."""
    low = str(code or "").strip().lower()
    return YT_BCP47_TO_INTERNAL_KEY.get(low) or YT_BCP47_TO_INTERNAL_KEY.get(low.replace("-", "_")) or low.replace("-", "_")


def get_active_yt_localization_locales(mode=None):
    """YT_LOCALE_MODE('growth' 14개국 기본 / 'revenue' 9개국)에 따른 활성 YouTube localizations 목록 반환."""
    m = str(mode if mode is not None else os.getenv("YT_LOCALE_MODE", "growth") or "growth").strip().lower()
    raw_list = list(YT_LOCALIZATION_LOCALES_REVENUE if m == "revenue" else YT_LOCALIZATION_LOCALES_GROWTH)
    cleaned = []
    seen = set()
    # 정합성 규칙: YT_SUBTITLE_LOCALES 전 언어는 반드시 활성 localizations에 포함
    for c in list(YT_SUBTITLE_LOCALES) + raw_list:
        if is_blocked_yt_locale(c):
            print(f"[YT 언어 가드 경고] 차단 로케일({c}) 자동 제거")
            continue
        bcp = normalize_yt_bcp47_code(c)
        if not bcp or is_blocked_yt_locale(bcp) or bcp in seen:
            continue
        seen.add(bcp)
        cleaned.append(bcp)
    return cleaned


def export_youtube_locale_json_array(include_inactive=False):
    """IDE/설정 복붙용 표준 로케일 배열 반환."""
    rows = []
    for row in YOUTUBE_LOCALE_SPECS:
        if not include_inactive and not row["active"]:
            continue
        rows.append({
            "tier": row["tier"],
            "name": row["name"],
            "locale": row["locale"],
            "tts_locale": row["tts_locale"],
            "yt_code": row["yt_code"],
            "file_suffix": row["file_suffix"],
        })
    return rows


# =============================================================================
# 2. 문구 안전성 검증 (팁/후원 0% · zh-TW 간체자 금지 · 해시태그 상한)
# =============================================================================
FORBIDDEN_TIP_PATTERNS = (
    r"\btip\s+jar\b",
    r"\btip\s+button\b",
    r"wallet\.rumble\.com/tip",
    r"\bsend\s+(?:a\s+)?tip\b",
    r"\brumble\s+wallet\b",
    r"\bdonat(?:e|ion)\b",
    r"\bbuy\s+me\s+(?:a\s+)?coffee\b",
    r"\bcup\s+of\s+coffee\b",
    r"\bserver\s+(?:fee|costs?)\b",
    r"후원",
    r"팁\s*보내기",
    r"커피값",
    r"커피\s*한\s*잔",
    r"서버비",
    r"寄付",
    r"投げ銭",
    r"サーバー代",
    r"ご支援",
    r"Spende",
    r"Trinkgeld",
    r"贊助",
    r"打賞",
    r"小費",
    r"propina",
    r"donaci[oó]n",
    r"تبرع",
    r"بقشيش",
    r"pourboire",
    r"\bfaire\s+un\s+don\b",
    r"донат",
    r"чаевые",
    r"gorjeta",
    r"doaç[aã]o",
)

SIMPLIFIED_CN_FORBIDDEN_CHARS = set("扫测条开侦标复盘与档遗损训频订阅钟观战顾选错币龙涨额仅议费区撑无结胜线价图势资风险仓亏发实战弹总关铃")

RUMBLE_DISCLAIMER_EN_COPY = (
    "Detected Price, SL, and Reference Resistance (R1–R5) on this account are merely algorithmic scanner outputs "
    "based on detected strategy criteria and do not constitute a recommendation to buy or sell any specific asset, "
    "nor do they guarantee returns. Digital assets carry risk of principal loss, and you are solely responsible for all investment decisions."
)


def sanitize_resistance_copy(text):
    """Enforce zero TP / Take Profit terminology across video overlays, TTS voiceover, subtitles, and metadata."""
    s = str(text or "")
    s = re.sub(r"\bTP\s*1\s*[-–~〜]\s*TP\s*5\b", "R1–R5", s, flags=re.IGNORECASE)
    s = re.sub(r"\bTP\s*([1-5])\b", r"R\1", s, flags=re.IGNORECASE)
    s = re.sub(r"\(\s*TP\s*\)", "(R1–R5)", s, flags=re.IGNORECASE)
    s = re.sub(r"\bTP-Referenzwerte\b", "R1–R5 Referenzwerte", s, flags=re.IGNORECASE)
    s = re.sub(r"\bTP-niveaus\b", "R1–R5 niveaus", s, flags=re.IGNORECASE)
    s = re.sub(r"\bTP\b", "R1–R5", s, flags=re.IGNORECASE)
    s = re.sub(r"\btake[\s-]*profit\b", "resistance level", s, flags=re.IGNORECASE)
    return s

X_DISCLAIMER_EN_COPY = (
    "Algorithmic scanner outputs only — not investment advice or return guarantee (NFA). DYOR."
)


def clamp_upload_title(title, max_len=UPLOAD_TITLE_MAX_LEN):
    """Rumble / YouTube 제목 100자 하드 캡 보장 (브랜드 꼬리표 | B.C.S 보존 우선 압축)."""
    s = re.sub(r"\s+", " ", str(title or "")).strip()
    limit = max(20, int(max_len or UPLOAD_TITLE_MAX_LEN))
    if len(s) <= limit:
        return s

    # 1단계: 의미 보존 축약 (핵심 키워드 First Revealed 최대한 유지)
    for old, new in (
        (f" | {BRAND_FULL}", f" | {BRAND_NAME}"),
        (f" {BRAND_FULL} ", " "),
        ("Winners (", "("),
        (" | $", ", $"),
        (" · Scanner Conditions First Revealed", " · Conditions First Revealed"),
        (" · Scanner Conditions Revealed", " · Conditions Revealed"),
        (" & 2 Regret Stops ", " & 2 Regret SL "),
        (" & 2 Regret SL ", " & 2 SL "),
        (" · Conditions First Revealed", " · First Revealed"),
        (" · Conditions Revealed", " · Reasons Revealed"),
    ):
        if len(s) <= limit:
            break
        s = s.replace(old, new)

    # 2단계: 소수점 % 정수화 (+48.2% -> +48%)
    if len(s) > limit:
        s = re.sub(r"([+-]\d+)\.\d%", r"\1%", s)

    # 3단계: 날짜 연도 축약 (2026-12-10 -> 12-10)
    if len(s) > limit:
        s = re.sub(r"\(20\d{2}-(\d{2}-\d{2})\)", r"(\1)", s)

    if len(s) <= limit:
        return s

    # 4단계: 최종 하드 클램핑 (| B.C.S 꼬리 유지)
    suffix = f" | {BRAND_NAME}"
    if s.endswith(suffix) and limit > len(suffix) + 6:
        head = s[: -len(suffix)][: limit - len(suffix) - 1].rstrip(" ·|-,(/")
        return f"{head}…{suffix}"
    return s[: limit - 1].rstrip(" ·|-,(/") + "…"


def encode_copy_page_payload(payload_dict):
    """GitHub Pages 정적 다국어 복사 페이지용 초경량 Base64URL 해시 인코더."""
    raw = json.dumps(payload_dict or {}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def build_multilang_copy_reply_markup(payload_dict, langs=SIGNAL_MLA_DUB_LANGS, base_url=None):
    """텔레그램 통합 영문 복사 메시지 하단 버튼: 8개국 복사 페이지(1개) + YouTube 스튜디오 삼성 브라우저 이동(1개)."""
    url_base = str(base_url or COPY_PAGE_BASE_URL or "").strip()
    if not url_base:
        return None
    encoded = encode_copy_page_payload(payload_dict)
    first_lang = (list(langs or SIGNAL_MLA_DUB_LANGS) or ["ja"])[0]
    yt_launcher_url = url_base.rsplit("/", 1)[0] + "/yt.html" if "/" in url_base else "https://studio.youtube.com"
    rows = [
        [{"text": "🌍 8개국 다국어 제목·설명·태그 복사하기", "url": f"{url_base}#{first_lang}.{encoded}"}],
        [{"text": "▶️ YouTube 스튜디오 열기 (삼성 브라우저)", "url": yt_launcher_url}],
    ]
    return {"inline_keyboard": rows}


def build_signal_copy_payload(res, display_tps=None, chapters=None):
    """포착영상 V2용 GitHub Pages 8개국 복사 페이지 경량 페이로드 생성."""
    base = _base_coin(res.get("base_coin") or res.get("base") or res.get("symbol"))
    symbol = str(res.get("symbol") or f"{base}USDT").upper()
    is_long = bool(res.get("is_long_term") or str(res.get("track_type", "")).upper() == "TRACK_D")
    price = to_float(res.get("price"), 1.0)
    e_low = to_float(res.get("entry_low"), price * 0.9970)
    e_high = to_float(res.get("entry_high"), price * 1.0015)
    tp5_pct, tp5_px_str = _resolve_tp5_summary(res, display_tps=display_tps)
    ch_compact = [
        [int(round(to_float(c.get("t"), 0.0))), str(c.get("label_en") or "")[:64]]
        for c in (chapters or [])
        if isinstance(c, dict)
    ]
    return {
        "m": "sig",
        "s": symbol,
        "b": base,
        "lt": 1 if is_long else 0,
        "el": _fmt_price_local(e_low),
        "eh": _fmt_price_local(e_high),
        "t5": round(float(tp5_pct), 1),
        "t5p": str(tp5_px_str),
        "c": ch_compact,
    }


def build_report_copy_payload(mode, bundle):
    """TOP 4 / 월요 주간리포트용 GitHub Pages 8개국 복사 페이지 경량 페이로드 생성."""
    m = str(mode or (bundle or {}).get("mode") or "top3").strip().lower()
    date_str = str((bundle or {}).get("date_str") or "")
    ch_compact = [
        [int(round(to_float(c.get("t"), 0.0))), str(c.get("label_en") or "")[:64]]
        for c in ((bundle or {}).get("chapters") or [])
        if isinstance(c, dict)
    ]
    if m in ("top3", "top4"):
        picks = [
            [_base_coin(p.get("base_coin") or p.get("symbol")), round(to_float(p.get("peak_pct", p.get("max_favorable_pct")), 0.0), 1)]
            for p in ((bundle or {}).get("picks") or [])[:4]
        ]
        return {"m": "top3", "d": date_str, "p": picks, "c": ch_compact}
    t2 = [
        [_base_coin(p.get("base_coin") or p.get("symbol")), round(to_float(p.get("peak_pct", p.get("max_favorable_pct")), 0.0), 1)]
        for p in ((bundle or {}).get("top2") or [])[:2]
    ]
    m2 = [
        [_base_coin(p.get("base_coin") or p.get("symbol")), round(to_float(p.get("sl_pct", p.get("actual_sl_pct")), -6.0), 1)]
        for p in ((bundle or {}).get("missed2") or [])[:2]
    ]
    return {"m": "mon", "d": date_str, "t2": t2, "m2": m2, "c": ch_compact}


def assert_zero_tip_text(text):
    s = str(text or "")
    for pat in FORBIDDEN_TIP_PATTERNS:
        if re.search(pat, s, flags=re.IGNORECASE):
            raise ValueError(f"Forbidden tip/donation wording detected: {pat}")
    return s


def contains_simplified_cn(text):
    return any(ch in SIMPLIFIED_CN_FORBIDDEN_CHARS for ch in str(text or ""))


def count_hashtags(text):
    return len(re.findall(r"(?<!\S)#[^\s#]+", str(text or "")))


def _fmt_price_local(price):
    val = to_float(price, 0.0)
    if val >= 1000:
        return f"{val:,.2f}"
    if val >= 10:
        return f"{val:.3f}"
    if val >= 1:
        return f"{val:.4f}"
    if val >= 0.01:
        return f"{val:.5f}"
    return f"{val:.6f}"


def _base_coin(symbol_or_base):
    raw = str(symbol_or_base or "").upper().strip()
    if raw.endswith("USDT"):
        raw = raw[:-4]
    return raw or "ALT"


def _fmt_usd_compact(v):
    val = to_float(v, 0.0)
    if val >= 1e9:
        return f"${val / 1e9:.2f}B"
    if val >= 1e6:
        return f"${val / 1e6:.1f}M"
    if val >= 1e3:
        return f"${val / 1e3:.0f}K"
    return "N/A"


def _fmt_timestamp(sec):
    s = max(0, int(round(to_float(sec, 0.0))))
    return f"{s // 60:02d}:{s % 60:02d}"


def _resolve_tp5_summary(res, display_tps=None):
    """res 또는 display_tps에서 TP5 참고 가격/도달률(%)을 일관 추출."""
    tps_list = list(display_tps or res.get("display_tps") or [])
    price = max(to_float(res.get("price"), 1.0), 1e-8)
    is_long = bool(res.get("is_long_term") or str(res.get("track_type", "")).upper() == "TRACK_D")
    if len(tps_list) >= 5 and isinstance(tps_list[4], dict):
        p5 = round(to_float(tps_list[4].get("pct"), 0.0), 1)
        px5 = to_float(tps_list[4].get("price"), price * (1.0 + p5 / 100.0))
        px5_str = str(tps_list[4].get("price_str") or _fmt_price_local(px5))
        return p5, px5_str
    raw_pcts = list(res.get("tp_pcts") or [])
    raw_tps = list(res.get("tps") or [])
    if len(raw_pcts) >= 3:
        p3 = to_float(raw_pcts[2], 20.0)
    elif len(raw_tps) >= 3 and to_float(raw_tps[2], 0.0) > price:
        p3 = ((to_float(raw_tps[2]) - price) / price) * 100.0
    else:
        p3 = 45.0 if is_long else 20.0
    p5_est = round(max(220.0 if is_long else 75.0, min(400.0 if is_long else 140.0, p3 * (4.2 if is_long else 3.8))), 1)
    px5_est = price * (1.0 + p5_est / 100.0)
    return p5_est, _fmt_price_local(px5_est)


# =============================================================================
# 3. 한국어 마스터 자막 · 다국어 TTS 사전 (포착영상 V2 — 확정 한국어 반영)
# =============================================================================
def build_signal_v2_tp_copy_bundle(tier, px_str, pct, rr, is_long=False):
    """TP1~TP5 단계별 우측 해설(영문/국문 대조) + 10개 로케일 TTS 문구 생성."""
    rr_s = f"{rr:.1f}"
    p_s = f"{pct:.1f}"
    if tier == 1:
        exp_en = f"15m/1H swing ceiling ({px_str}, {rr_s}R liquidity shelf)"
        exp_ko = f"15m·1H 직전 스윙 상단({px_str}) · {rr_s}R 첫 매물대 돌파"
        tts = {
            "en": f"Resistance R1 reached at plus {p_s} percent, {px_str}. Detected at our {rr_s}R intraday liquidity shelf above the recent 15-minute and 1-hour swing ceiling.",
            "ko": f"1차 저항 R1 도달, 감지 후 플러스 {p_s}퍼센트, {px_str}입니다. 손절 대비 {rr_s}배 거리의 15분·1시간 직전 스윙 상단 첫 매물대 돌파 구간으로 감지되었습니다.",
            "ja": f"第1レジスタンスR1に到達、検出からプラス{p_s}パーセント、{px_str}。リスク比{rr_s}倍の直近15分・1時間足スイング供給帯として検出されました。",
            "de": f"Widerstand R1 erreicht bei plus {p_s} Prozent und {px_str}: erkannt an der ersten {rr_s}R Liquiditätszone des 15m- und 1H-Swinghochs.",
            "zh_tw": f"抵達第一阻力 R1，偵測後上漲正 {p_s}%、價位 {px_str}，偵測為 {rr_s} 倍風報比的 15 分鐘與 1 小時前高籌碼壓力區。",
            "es": f"Resistencia R1 alcanzada en más {p_s} por ciento, {px_str}. Detectado en nuestro primer nivel de liquidez de {rr_s}R sobre el techo de 15m y 1H.",
            "ar": f"تم الوصول إلى المقاومة الأولى R1 بنسبة موجب {p_s} بالمئة عند {px_str}، وقد رُصد كأول مستوى سيولة بعائد {rr_s} ضعف.",
            "fr": f"Résistance R1 atteinte à plus {p_s} pour cent, {px_str}. Détecté comme premier seuil de liquidité {rr_s}R sur 15m et 1H.",
            "ru": f"Сопротивление R1 достигнуто на плюс {p_s} процента, {px_str}: зафиксирован как первая полка ликвидности {rr_s}R на 15m и 1H.",
            "pt_br": f"Resistência R1 atingida em mais {p_s} por cento, {px_str}. Detectado na primeira faixa de liquidez de {rr_s}R em 15 minutos e 1 hora.",
        }
    elif tier == 2:
        exp_en = f"1H high-volume node & pivot ({px_str}, {rr_s}R acceleration gate)"
        exp_ko = f"1H 거래량 밀집 구조벽({px_str}) · {rr_s}R 추세 가속 분기점"
        tts = {
            "en": f"Resistance R2 arrived at plus {p_s} percent, {px_str}. Detected at the core {rr_s}R 1-hour high-volume node and acceleration pivot.",
            "ko": f"2차 저항 R2 도달, 감지 후 플러스 {p_s}퍼센트, {px_str}입니다. {rr_s}배 거리의 1시간봉 핵심 거래량 밀집 매물대이자 추세 가속 분기점으로 감지되었습니다.",
            "ja": f"第2レジスタンスR2に到達、プラス{p_s}パーセント、{px_str}。{rr_s}倍距離の1時間足出来高集中ノード突破分岐点として検出されました。",
            "de": f"Widerstand R2 erreicht bei plus {p_s} Prozent und {px_str}: erkannt am zentralen {rr_s}R Volumenknoten im Stundenchart.",
            "zh_tw": f"抵達第二阻力 R2，偵測後距離正 {p_s}%、價位 {px_str}，偵測為 {rr_s} 倍風報比的 1 小時圖高成交密集壓力帶。",
            "es": f"Resistencia R2 alcanzada en más {p_s} por ciento, {px_str}. Detectado en la zona clave de alto volumen de 1 hora ({rr_s}R).",
            "ar": f"تم بلوغ المقاومة الثانية R2 بنسبة موجب {p_s} بالمئة عند {px_str}، وقد رُصد عند عقدة السيولة الرئيسية على إطار الساعة.",
            "fr": f"Résistance R2 atteinte à plus {p_s} pour cent, {px_str}. Détecté sur le nœud de volume majeur 1 heure avec ratio {rr_s}R.",
            "ru": f"Сопротивление R2 достигнуто на плюс {p_s} процента, {px_str}: определён как ключевой объёмный узел часового графика ({rr_s}R).",
            "pt_br": f"Resistência R2 atingida em mais {p_s} por cento, {px_str}. Detectado na zona central de alto volume de 1 hora ({rr_s}R).",
        }
    elif tier == 3:
        exp_en = f"4H Fibonacci 1.618 impulse zone ({px_str}, {rr_s}R wave peak)"
        exp_ko = f"4H 추세 확장 Fib 1.618 저항({px_str}) · {rr_s}R 3파동 완성선"
        tts = {
            "en": f"Resistance R3 reached at plus {p_s} percent, {px_str}. Detected at the {rr_s}R 4-hour Fibonacci 1.618 three-wave impulse completion zone.",
            "ko": f"3차 저항 R3 도달, 감지 후 플러스 {p_s}퍼센트, {px_str}입니다. {rr_s}배 거리의 4시간봉 추세 확장 피보나치 1.618 임펄스 완성 구간으로 감지되었습니다.",
            "ja": f"第3レジスタンスR3に到達、プラス{p_s}パーセント、{px_str}。{rr_s}倍距離の4時間足フィボナッチ1.618拡張ゾーンとして検出されました。",
            "de": f"Widerstand R3 erreicht bei plus {p_s} Prozent und {px_str}: erkannt als {rr_s}R Zone der 4H-Fibonacci-1.618-Erweiterung.",
            "zh_tw": f"抵達第三阻力 R3，偵測後距離正 {p_s}%、價位 {px_str}，偵測為 4 小時趨勢延伸黃金比例 1.618 阻力位。",
            "es": f"Resistencia R3 alcanzada en más {p_s} por ciento, {px_str}. Detectado en la extensión Fibonacci 1.618 de 4 horas ({rr_s}R).",
            "ar": f"تم الوصول إلى المقاومة الثالثة R3 بنسبة موجب {p_s} بالمئة عند {px_str}، وقد رُصد عند امتداد فيبوناتشي 1.618 على الأربع ساعات.",
            "fr": f"Résistance R3 atteinte à plus {p_s} pour cent, {px_str}. Détecté comme extension Fibonacci 1.618 en 4 heures ({rr_s}R).",
            "ru": f"Сопротивление R3 достигнуто на плюс {p_s} процента, {px_str}: зафиксирован как зона Фибоначчи 1.618 на 4H-графике ({rr_s}R).",
            "pt_br": f"Resistência R3 atingida em mais {p_s} por cento, {px_str}. Detectado na zona Fibonacci 1.618 em 4 horas ({rr_s}R).",
        }
    elif tier == 4:
        exp_en = f"Daily swing ceiling & Fib 2.618 ({px_str}, {rr_s}R macro pivot)"
        exp_ko = f"일봉(1D) 중기 매물대 · Fib 2.618 ({px_str}) · {rr_s}R 전환 구간"
        tts = {
            "en": f"Resistance R4 arrived at plus {p_s} percent, {px_str}. Detected at this {rr_s}R daily chart supply ceiling and Fibonacci 2.618 pivot.",
            "ko": f"차트 확장 4차 저항 R4 도달, 감지 후 플러스 {p_s}퍼센트, {px_str}입니다. {rr_s}배 거리의 일봉 중기 매물대 상단과 피보나치 2.618 전환선으로 감지되었습니다.",
            "ja": f"スケール拡大でR4レジスタンス到達、プラス{p_s}パーセント、{px_str}。{rr_s}倍距離の日足中期サプライ帯・フィボナッチ2.618節目として検出されました。",
            "de": f"Zoom-Out auf Widerstand R4 bei plus {p_s} Prozent und {px_str}: erkannt am {rr_s}R Tages-Fibonacci-2.618-Pivot.",
            "zh_tw": f"放大格局抵達 R4 阻力，偵測後距離正 {p_s}%、價位 {px_str}，偵測為日線級別中期壓力區與費波納奇 2.618 轉折位。",
            "es": f"Resistencia R4 alcanzada en más {p_s} por ciento, {px_str}. Detectado en el techo diario y pivote Fibonacci 2.618 ({rr_s}R).",
            "ar": f"تم الوصول إلى المقاومة الرابعة R4 بنسبة موجب {p_s} بالمئة عند {px_str}، وقد رُصد عند مقاومة الإطار اليومي ومحور فيبوناتشي 2.618.",
            "fr": f"Résistance R4 atteinte à plus {p_s} pour cent, {px_str}. Détecté sur la zone journalière et pivot Fibonacci 2.618 ({rr_s}R).",
            "ru": f"Сопротивление R4 достигнуто на плюс {p_s} процента, {px_str}: выявлен на дневной зоне предложения и уровне 2.618 ({rr_s}R).",
            "pt_br": f"Resistência R4 atingida em mais {p_s} por cento, {px_str}. Detectado na resistência diária e pivô Fibonacci 2.618 ({rr_s}R).",
        }
    else:
        exp_en = f"Weekly breakout band & Fib 3.618 ({px_str}, {rr_s}R max extension)"
        exp_ko = f"주봉(1W) 대시세 유동성 밴드 · Fib 3.618 ({px_str}) · {rr_s}R 최대 거리"
        tts = {
            "en": f"Extended resistance R5 reached at plus {p_s} percent, {px_str}. Detected along the {rr_s}R weekly Fibonacci 3.618 macro extension band.",
            "ko": f"최종 5차 확장 저항 R5 도달, 감지 후 최대 거리 플러스 {p_s}퍼센트, {px_str}입니다. {rr_s}배 거리의 주봉 대시세 유동성 확장 구간으로 감지되었습니다.",
            "ja": f"最終第5レジスタンスR5到達、最大距離プラス{p_s}パーセント、{px_str}。{rr_s}倍距離の週足フィボナッチ3.618大相場拡張帯として検出されました。",
            "de": f"Erweiterter Widerstand R5 bei plus {p_s} Prozent und {px_str} erreicht: erkannt als {rr_s}R Wochen-Ausbruchszone.",
            "zh_tw": f"抵達終極延伸阻力 R5，偵測後最大距離正 {p_s}%、價位 {px_str}，偵測為週線級別 {rr_s} 倍完整擴展阻力帶。",
            "es": f"Resistencia extendida R5 alcanzada en más {p_s} por ciento, {px_str}. Detectado como extensión semanal completa de {rr_s}R.",
            "ar": f"تم بلوغ المقاومة الممتدة R5 بنسبة موجب {p_s} بالمئة عند {px_str}، وقد رُصد كامتداد أسبوعي كامل بعائد {rr_s}R.",
            "fr": f"Résistance étendue R5 atteinte à plus {p_s} pour cent, {px_str}. Détecté comme extension hebdomadaire complète ({rr_s}R).",
            "ru": f"Расширенное сопротивление R5 достигнуто на плюс {p_s} процента, {px_str}: определена как недельная зона расширения {rr_s}R.",
            "pt_br": f"Resistência estendida R5 atingida em mais {p_s} por cento, {px_str}. Detectado como extensão semanal completa de {rr_s}R.",
        }

    for k_lang, val_txt in list(tts.items()):
        clean_v = sanitize_resistance_copy(val_txt)
        assert_zero_tip_text(clean_v)
        tts[k_lang] = clean_v
    if contains_simplified_cn(tts["zh_tw"]):
        raise ValueError(f"Simplified Chinese detected in TP{tier} zh_tw TTS copy")

    out = {"explanation_en": exp_en, "explanation_ko": exp_ko}
    for k_lang, val_txt in tts.items():
        out[f"tts_{k_lang}"] = val_txt
    return out


def build_signal_v2_segment_items(base, hz_en, hz_ko, sector, mc_str, vol_str, entry_str, sl_str, display_tps):
    """포착영상 V2 전체 11단계 자막(영문 마스터/한국어 대조) + 10개 로케일 TTS 항목 생성."""
    tp1, tp2, tp3, tp4, tp5 = display_tps[0], display_tps[1], display_tps[2], display_tps[3], display_tps[4]
    items = [
        {
            "key": "hook",
            "sub_en": f"B.C.S AI Scanner · ${base} ({hz_en}) · Scanning 15m Chart",
            "sub_ko_jp": f"${base} ({hz_ko}) 15분봉 차트 스캔 중...",
            "ko_meaning": f"[도입] ${base} ({hz_ko}) 15분봉 차트 스캔 중...",
            "tts_en": f"Bullish Coin Scanner active! Scanning {base} on the live 15-minute chart right now.",
            "tts_ko": f"비씨에스 스캐너 가동중! {base} 종목의 15분봉 실시간 차트 흐름을 스캔하고 있습니다.",
            "tts_ja": f"ビーシーエス・スキャナー稼働中！{base}の15分足リアルタイムチャートをスキャンしています。",
            "tts_de": f"Bullish Coin Scanner aktiv! Live-Scan für {base} im 15-Minuten-Chart.",
            "tts_zh_tw": f"B.C.S 掃描器運作中！正在即時掃描 {base} 15分鐘線圖表走勢。",
            "tts_es": f"¡Bullish Coin Scanner activo! Escaneando el gráfico de 15 minutos de {base} en tiempo real.",
            "tts_ar": f"ماسح بوليش كوين قيد التشغيل! نقوم الآن بفحص شارت الخمس عشرة دقيقة لعملة {base}.",
            "tts_fr": f"Bullish Coin Scanner actif ! Analyse du graphique 15 minutes de {base} en temps réel.",
            "tts_ru": f"Bullish Coin Scanner работает! Сканируем 15-минутный график {base} в реальном времени.",
            "tts_pt_br": f"Bullish Coin Scanner ativo! Escaneando o gráfico de 15 minutos de {base} em tempo real.",
        },
        {
            "key": "profile",
            "sub_en": f"Sector: {sector} · MC: {mc_str} · 24H Vol: {vol_str}",
            "sub_ko_jp": f"섹터: {sector} · 시총 {mc_str} · 24H 거래대금 {vol_str}",
            "ko_meaning": f"[종목 정보] 섹터 {sector} · 시총 {mc_str} · 24시간 거래대금 {vol_str}",
            "tts_en": f"{base} trades in the {sector} sector with {mc_str} market cap and {vol_str} 24-hour volume. Now running neural telemetry scan.",
            "tts_ko": f"{base}는 {sector} 섹터 코인으로 시가총액 {mc_str}, 24시간 거래대금 {vol_str} 규모입니다. 10대 실시간 지표를 스캔합니다.",
            "tts_ja": f"{base}は{sector}セクター、時価総額{mc_str}、24時間出来高{vol_str}。ニューラルテレメトリーを実行します。",
            "tts_de": f"{base} aus dem Sektor {sector} mit {mc_str} Marktkapitalisierung und {vol_str} Volumen.",
            "tts_zh_tw": f"{base} 屬於 {sector} 賽道，市值 {mc_str}，24小時成交額 {vol_str}，正在掃描核心數據。",
            "tts_es": f"{base} pertenece al sector {sector} con {mc_str} de capitalización y {vol_str} de volumen en 24 horas.",
            "tts_ar": f"تتداول {base} في قطاع {sector} بقيمة سوقية {mc_str} وحجم تداول {vol_str} خلال 24 ساعة.",
            "tts_fr": f"{base} évolue dans le secteur {sector} avec {mc_str} de capitalisation et {vol_str} de volume sur 24 heures.",
            "tts_ru": f"{base} относится к сектору {sector} с капитализацией {mc_str} и суточным объёмом {vol_str}.",
            "tts_pt_br": f"{base} atua no setor {sector} com valor de mercado de {mc_str} e volume de {vol_str} em 24 horas.",
        },
        {
            "key": "zone",
            "sub_en": f"Detected {entry_str} · Strategy Invalidation {sl_str}",
            "sub_ko_jp": f"감지가격 {entry_str} 확정 · 하단 전략 무효화(SL) {sl_str}",
            "ko_meaning": f"[감지·SL] 감지가격 {entry_str} 확정 · 하단 전략 무효화(SL) {sl_str}",
            "tts_en": f"Scan locked at {entry_str}! Strategy Invalidation floor is fixed at {sl_str}. Now tracking resistance levels step by step.",
            "tts_ko": f"감지가격 {entry_str} 스캔 완료! 하단 전략 무효화 기준선 {sl_str} 고정 후 1차 저항선부터 순서대로 추적합니다.",
            "tts_ja": f"検出確定 {entry_str}！戦略無効化ライン{sl_str}を固定し、各レジスタンス帯を順に確認します。",
            "tts_de": f"Erkennung bestätigt bei {entry_str}, Invalidierung bei {sl_str}.",
            "tts_zh_tw": f"確認偵測價位 {entry_str}！下方策略失效止損線鎖定於 {sl_str}，依序追蹤上方阻力目標。",
            "tts_es": f"¡Escaneo confirmado en {entry_str}! Nivel de invalidación fijado en {sl_str}. Ahora trazamos las resistencias.",
            "tts_ar": f"تم تأكيد الرصد عند {entry_str}! وتم تثبيت خط الإبطال الاستراتيجي عند {sl_str}.",
            "tts_fr": f"Scan verrouillé à {entry_str} ! Seuil d'invalidation fixé à {sl_str}. Traçage des résistances en cours.",
            "tts_ru": f"Сканирование завершено на {entry_str}! Уровень инвалидации зафиксирован на {sl_str}.",
            "tts_pt_br": f"Escaneamento travado em {entry_str}! Linha de invalidação fixada em {sl_str}. Mapeando resistências agora.",
        },
    ]

    for idx_t, lv in enumerate((tp1, tp2, tp3, tp4, tp5), start=1):
        sub_prefix = f"R{idx_t} Resistance · +{lv['pct']:.1f}% Max Distance ({lv['price_str']})" if idx_t == 5 else f"R{idx_t} Resistance · +{lv['pct']:.1f}% Distance ({lv['price_str']})"
        ko_tag = "차트 확장 4차 저항" if idx_t == 4 else ("5차 확장 저항" if idx_t == 5 else f"{idx_t}차 저항")
        tp_item = {
            "key": f"tp{idx_t}",
            "tier": idx_t,
            "sub_en": f"{sub_prefix} · {lv['explanation_en']}",
            "sub_ko_jp": f"{ko_tag} R{idx_t} 도달 +{lv['pct']:.1f}% ({lv['price_str']}) · {lv['explanation_ko']}",
            "ko_meaning": f"[{ko_tag} 도달] +{lv['pct']:.1f}% ({lv['price_str']}) · {lv['explanation_ko']}",
        }
        for k_lang in ALL_KNOWN_LOCALE_KEYS:
            tp_item[f"tts_{k_lang}"] = lv.get(f"tts_{k_lang}") or lv["tts_en"]
        items.append(tp_item)

    items.extend([
        {
            "key": "summary",
            "sub_en": f"R1–R5 Resistance Map · {entry_str} -> {tp5['price_str']} (+{tp5['pct']:.1f}%)",
            "sub_ko_jp": f"감지 후 R1~R5 저항선 지도 · {entry_str} -> {tp5['price_str']} (+{tp5['pct']:.1f}%)",
            "ko_meaning": f"[저항선 지도] 감지 후 R1~R5 저항선 결과값 ({entry_str} -> {tp5['price_str']}, +{tp5['pct']:.1f}%)",
            "tts_en": f"Here are the scanner output levels for {base}, reaching up to plus {tp5['pct']:.1f} percent after detection.",
            "tts_ko": f"{base} 종목의 감지 후 플러스 {tp5['pct']:.1f}퍼센트까지 스캐너 결과값 데이터 입니다.",
            "tts_ja": f"{base}の検出後プラス{tp5['pct']:.1f}パーセントまでのスキャナー結果データです。",
            "tts_de": f"Hier sind die Scanner-Ergebniswerte für {base} bis plus {tp5['pct']:.1f} Prozent nach Erkennung.",
            "tts_zh_tw": f"以上為 {base} 偵測後延伸至正 {tp5['pct']:.1f}% 的掃描器結果參考數據。",
            "tts_es": f"Estos son los resultados del escáner para {base}, hasta más {tp5['pct']:.1f} por ciento tras la detección.",
            "tts_ar": f"هذه هي مخرجات الماسح لعملة {base} والتي تصل إلى موجب {tp5['pct']:.1f} بالمئة بعد الرصد.",
            "tts_fr": f"Voici les résultats du scanner pour {base}, atteignant plus {tp5['pct']:.1f} pour cent après détection.",
            "tts_ru": f"Таковы расчётные ориентиры сканера по {base} вплоть до плюс {tp5['pct']:.1f} процента от точки обнаружения.",
            "tts_pt_br": f"Estes são os dados de resultado do scanner para {base}, chegando a mais {tp5['pct']:.1f} por cento após a detecção.",
        },
        {
            "key": "teaser",
            "sub_en": "The scanner conditions that detected this coin will be revealed in our upcoming result video! 🔒 Subscribe & Turn on Notifications 🔔",
            "sub_ko_jp": "이 종목이 스캐너에 감지된 조건은 추후 영상으로 업로드 예정입니다! 🔒 팔로우 + 알림설정 해주세요 🔔",
            "ko_meaning": "[조건 비공개 예고] 감지 조건은 추후 결과 영상에서 최초 공개! 구독·팔로우 + 알림설정 유도",
            "tts_en": f"The exact scanner conditions that spotted {base} will be revealed in our upcoming result video! Subscribe and turn on notifications!",
            "tts_ko": f"이 종목이 스캐너에 감지된 정확한 조건은 추후 결과 영상에서 최초 공개 예정입니다! 팔로우와 알림 설정 잊지 마세요!",
            "tts_ja": f"この銘柄が検出された正確な条件は、今後の結果動画で初公開予定です！フォローと通知オンをお忘れなく！",
            "tts_de": f"Die genauen Scanner-Bedingungen werden in unserem kommenden Ergebnisvideo enthüllt! Abonnieren und Glocke aktivieren!",
            "tts_zh_tw": f"這個幣種被掃描器偵測到的關鍵條件，將在後續成果影片中首度公開！記得訂閱並開啟小鈴鐺！",
            "tts_es": f"¡Las condiciones exactas que detectaron a {base} se revelarán en nuestro próximo video de resultados! Suscríbete y activa la campanita.",
            "tts_ar": f"سيتم الكشف عن شروط الرصد الدقيقة لعملة {base} في فيديو النتائج القادم! اشترك وفعّل جرس التنبيهات.",
            "tts_fr": f"Les conditions exactes qui ont détecté {base} seront révélées dans notre prochaine vidéo de résultats ! Abonnez-vous.",
            "tts_ru": f"Точные условия сканера, нашедшие {base}, будут раскрыты в следующем итоговом видео! Подпишитесь и включите уведомления.",
            "tts_pt_br": f"As condições exatas que detectaram {base} serão reveladas no próximo vídeo de resultados! Inscreva-se e ative o sininho.",
        },
        {
            "key": "exit",
            "sub_en": f"{BRAND_FULL} ({WATERMARK_HANDLE}) · Scanner Data Output Simulation (NFA)",
            "sub_ko_jp": f"{BRAND_FULL} ({WATERMARK_HANDLE}) · 스캐너 데이터 결과값 시뮬레이션 (NFA)",
            "ko_meaning": "[아웃트로] 스캐너 데이터 결과값 시뮬레이션 안내 (투자 권유 아님 · NFA)",
            "tts_en": "Bullish Coin Scanner. See you on the next breakout.",
            "tts_ko": "비씨에스 스캐너! 다음 실시간 포착 브리핑으로 돌아오겠습니다.",
            "tts_ja": "ビーシーエス・スキャナー！次のブレイクアウト速報をお楽しみに。",
            "tts_de": "Bullish Coin Scanner. Bis zum nächsten Breakout!",
            "tts_zh_tw": "B.C.S 牛市掃描器，我們下次突破見！",
            "tts_es": "Bullish Coin Scanner. Nos vemos en la próxima ruptura.",
            "tts_ar": "ماسح بوليش كوين. نراكم في الاختراق القادم.",
            "tts_fr": "Bullish Coin Scanner. À très vite pour la prochaine cassure.",
            "tts_ru": "Bullish Coin Scanner. До встречи на следующем пробое.",
            "tts_pt_br": "Bullish Coin Scanner. Até o próximo rompimento.",
        },
    ])

    for it in items:
        assert_zero_tip_text(it["sub_en"])
        assert_zero_tip_text(it["sub_ko_jp"])
        for k_lang in ALL_KNOWN_LOCALE_KEYS:
            assert_zero_tip_text(it[f"tts_{k_lang}"])
        if contains_simplified_cn(it["tts_zh_tw"]):
            raise ValueError(f"Simplified Chinese detected in {it['key']} zh_tw script")
    return items


# =============================================================================
# 4. X (영어 원문 · 해시태그 최대 2개) · Rumble (영어 원문) · 텔레그램 한국어 관리 양식
# =============================================================================
def _normalize_hashtag_token(base_coin):
    cleaned = re.sub(r"[^A-Za-z0-9]", "", str(base_coin or "").upper())
    if not cleaned or cleaned[0].isdigit():
        return "#Altcoin"
    return f"#{cleaned}"


def build_v2_x_post_message(res, display_tps=None):
    """
    [V2 X 포스팅 원문 — A3 통일안]
    - 감지가격 + 최대 결과값 TP5(%) + 영상 확인 + 해시태그 최대 2개
    - 팁/후원 0% · 조건 스포일러 없음 · 순수 영어
    """
    base = _base_coin(res.get("base_coin") or res.get("base") or res.get("symbol"))
    symbol = str(res.get("symbol") or f"{base}USDT").upper()
    is_long = bool(res.get("is_long_term") or str(res.get("track_type", "")).upper() == "TRACK_D")
    price = to_float(res.get("price"))
    e_low = to_float(res.get("entry_low"), price * 0.9970)
    e_high = to_float(res.get("entry_high"), price * 1.0015)
    tp5_pct, tp5_px_str = _resolve_tp5_summary(res, display_tps=display_tps)

    prefix = "[Long-Term Strategy] " if is_long else ""
    primary_tag = _normalize_hashtag_token(base)
    hashtags = f"{primary_tag} #Crypto" if primary_tag != "#Crypto" else "#Crypto #Altcoin"

    msg = (
        f"🔺 {prefix}${base} ({symbol}) | {BRAND_FULL} Live Detection\n\n"
        f"- Detected Price: {_fmt_price_local(e_low)} ~ {_fmt_price_local(e_high)} USDT\n"
        f"- Max Reference Result (TP5): +{tp5_pct:.1f}% ({tp5_px_str})\n\n"
        "Check the full details in the video!\n"
        "Did you find these scanner outputs helpful?\n\n"
        f"{hashtags}\n\n"
        f"{X_DISCLAIMER_EN_COPY}"
    )
    assert_zero_tip_text(msg)
    if count_hashtags(msg) > 2:
        raise ValueError(f"X post hashtag limit exceeded (>2): {count_hashtags(msg)}")
    return msg


def build_v2_x_pack_post_message(res_list, display_tps_list=None):
    """
    [V2 X 2종목+ 합본 포스팅 원문 — X 프리미엄 풀타임 합본 전용]
    - 각 종목의 감지가격 + 최대 참고 결과값 TP5(%)만 노출 (점수·감지사유·오더플로우·트레일링 비노출)
    - 해시태그 최대 2개 · 팁/후원 0% · 순수 영어
    """
    items = [dict(r) for r in (res_list or []) if isinstance(r, dict)]
    if not items:
        raise ValueError("build_v2_x_pack_post_message requires at least one item")
    tps_all = list(display_tps_list or [])
    if len(items) == 1:
        dt0 = tps_all[0] if len(tps_all) > 0 else None
        return build_v2_x_post_message(items[0], display_tps=dt0)

    bases = []
    coin_blocks = []
    for idx, res in enumerate(items, start=1):
        base = _base_coin(res.get("base_coin") or res.get("base") or res.get("symbol"))
        symbol = str(res.get("symbol") or f"{base}USDT").upper()
        is_long = bool(res.get("is_long_term") or str(res.get("track_type", "")).upper() == "TRACK_D")
        price = to_float(res.get("price") or res.get("entry_price"))
        res_eff = dict(res)
        if price > 0 and to_float(res_eff.get("price"), 0.0) <= 0:
            res_eff["price"] = price
        e_low = to_float(res_eff.get("entry_low"), price * 0.9970)
        e_high = to_float(res_eff.get("entry_high"), price * 1.0015)
        dt_i = tps_all[idx - 1] if (idx - 1) < len(tps_all) else None
        tp5_pct, tp5_px_str = _resolve_tp5_summary(res_eff, display_tps=dt_i)
        lt_tag = "[Long-Term] " if is_long else ""
        bases.append(base)
        coin_blocks.append(
            f"{idx}) {lt_tag}${base} ({symbol})\n"
            f"- Detected Price: {_fmt_price_local(e_low)} ~ {_fmt_price_local(e_high)} USDT\n"
            f"- Max Reference Result (TP5): +{tp5_pct:.1f}% ({tp5_px_str})"
        )

    tickers_hdr = " · ".join(f"${b}" for b in bases)
    primary_tag = _normalize_hashtag_token(bases[0])
    if primary_tag in ("#Crypto", "#Altcoin") and len(bases) > 1:
        for b_alt in bases[1:]:
            cand = _normalize_hashtag_token(b_alt)
            if cand not in ("#Crypto", "#Altcoin"):
                primary_tag = cand
                break
    hashtags = f"{primary_tag} #Crypto" if primary_tag != "#Crypto" else "#Crypto #Altcoin"

    body = "\n\n".join(coin_blocks)
    msg = (
        f"🔺 {tickers_hdr} | {BRAND_FULL} Live Detections ({len(items)}-Coin Pack)\n\n"
        f"{body}\n\n"
        "Check the full details in the video!\n"
        "Did you find these scanner outputs helpful?\n\n"
        f"{hashtags}\n\n"
        f"{X_DISCLAIMER_EN_COPY}"
    )
    assert_zero_tip_text(msg)
    if count_hashtags(msg) > 2:
        raise ValueError(f"X pack post hashtag limit exceeded (>2): {count_hashtags(msg)}")
    return msg


def _resolve_signal_meta_inputs(res, display_tps=None, recipe_doc=None, chapters=None):
    rec = dict(recipe_doc) if isinstance(recipe_doc, dict) else {}
    base = _base_coin(rec.get("base_coin") or res.get("base_coin") or res.get("base") or res.get("symbol"))
    symbol = str(rec.get("symbol") or res.get("symbol") or f"{base}USDT").upper()
    is_long = bool(
        rec.get("is_long_term")
        or res.get("is_long_term")
        or str(rec.get("track_type") or res.get("track_type") or "").upper() == "TRACK_D"
    )
    price = to_float(rec.get("price") or res.get("price"), 1.0)
    e_low = to_float(rec.get("entry_low") or res.get("entry_low"), price * 0.9970)
    e_high = to_float(rec.get("entry_high") or res.get("entry_high"), price * 1.0015)

    eff_tps = list(display_tps or rec.get("display_tps") or res.get("display_tps") or [])
    if len(eff_tps) < 5:
        tp5_pct, tp5_px_str = _resolve_tp5_summary(res, display_tps=display_tps)
        while len(eff_tps) < 4:
            eff_tps.append({"pct": 0.0, "price_str": _fmt_price_local(price)})
        eff_tps.append({"pct": tp5_pct, "price_str": tp5_px_str})

    eff_chapters = list(chapters or rec.get("chapters") or [])
    if not eff_chapters:
        eff_chapters = [
            {"t": 0.0, "label_en": f"Cover · ${base}"},
            {"t": 2.0, "label_en": f"15m Live Candle Scan · ${base}"},
            {"t": 18.0, "label_en": "AI Neural Engine & 10-Node Telemetry"},
            {"t": 23.6, "label_en": "Detection Zone & Strategy Invalidation"},
            {"t": 38.0, "label_en": "TP1-TP5 Arrival & Reason Breakdown"},
            {"t": 86.0, "label_en": "Full Map & Secret Reveal Teaser"},
        ]

    return {
        "symbol": symbol,
        "base_coin": base,
        "is_long_term": is_long,
        "price": price,
        "entry_low": e_low,
        "entry_high": e_high,
        "display_tps": eff_tps,
        "chapters": eff_chapters,
    }


def _to_rumble_description_with_links(desc_text):
    """텔레그램 럼블 복붙용 본문에 X · YouTube 프로필 링크 블록 삽입(중복 방지)."""
    s = str(desc_text or "")
    if YOUTUBE_CHANNEL_URL in s and X_PROFILE_URL in s:
        return s
    if YOUTUBE_SOCIAL_LINKS_EN in s:
        return s.replace(YOUTUBE_SOCIAL_LINKS_EN, RUMBLE_SOCIAL_LINKS_EN, 1)
    if "\n#" in s:
        head, tail = s.split("\n#", 1)
        return f"{head.rstrip()}\n\n{RUMBLE_SOCIAL_LINKS_EN}\n\n#{tail}"
    return f"{s.rstrip()}\n\n{RUMBLE_SOCIAL_LINKS_EN}"


def build_v2_unified_signal_post_message(res, display_tps=None, recipe_doc=None, chapters=None):
    """[V2 Rumble · YouTube 공용 영문 업로드 1탭 복사 양식 + 하단 8개국 복사 버튼]"""
    meta_in = _resolve_signal_meta_inputs(res, display_tps=display_tps, recipe_doc=recipe_doc, chapters=chapters)
    base = meta_in["base_coin"]
    en_meta = build_signal_youtube_meta_dict(meta_in, langs=("en",))["en"]
    uni_title = clamp_upload_title(en_meta["title"], UPLOAD_TITLE_MAX_LEN)
    uni_desc = _to_rumble_description_with_links(en_meta["description"])
    assert_zero_tip_text(uni_title)
    assert_zero_tip_text(uni_desc)

    payload = build_signal_copy_payload(meta_in, display_tps=meta_in["display_tps"], chapters=meta_in["chapters"])
    reply_markup = build_multilang_copy_reply_markup(payload)

    telegram_html = (
        f"<b>📺▶️ [Rumble · YouTube 공용 영문 업로드 1탭 복사 · ${html.escape(base)}]</b>\n"
        f"• 공용 영상: X·럼블·유튜브 영문차트 마스터 (제목 {len(uni_title)}/100자)\n\n"
        f"<b>1) 공용 제목 (터치 복사)</b>\n<code>{html.escape(uni_title)}</code>\n\n"
        f"<b>2) 공용 본문 설명 (터치 복사)</b>\n<pre>{html.escape(uni_desc[:2900])}</pre>"
    )
    return {
        "title_en": uni_title,
        "description_en": uni_desc,
        "tags": list(en_meta.get("tags") or []),
        "telegram_html": telegram_html,
        "reply_markup": reply_markup,
        "copy_payload": payload,
    }


def build_v2_rumble_signal_post_message(res, display_tps=None, recipe_doc=None, chapters=None):
    """[V2 Rumble/YouTube 통합 호환 래퍼] 제목(<=100자)·본문 완전 통합."""
    uni = build_v2_unified_signal_post_message(res, display_tps=display_tps, recipe_doc=recipe_doc, chapters=chapters)
    return {
        "title_en": uni["title_en"],
        "description_en": uni["description_en"],
        "telegram_html": uni["telegram_html"],
        "reply_markup": uni["reply_markup"],
    }


def build_v2_youtube_signal_post_message(res, display_tps=None, recipe_doc=None, chapters=None):
    """[V2 YouTube/Rumble 통합 호환 래퍼] 제목(<=100자)·본문 완전 통합."""
    return build_v2_unified_signal_post_message(res, display_tps=display_tps, recipe_doc=recipe_doc, chapters=chapters)


def build_v2_telegram_signal_bundle(
    res, duration_sec=104.0, snapshot_path="", recipe_path="", display_tps=None, recipe_doc=None
):
    """텔레그램 관리자 알림(100% 한국어 안내 + X 버튼 + Rumble·YouTube 공용 영문 복사 + 8개국 버튼)."""
    rec_loaded = dict(recipe_doc) if isinstance(recipe_doc, dict) else None
    if rec_loaded is None and recipe_path:
        try:
            with open(recipe_path, "r", encoding="utf-8") as rf:
                loaded_obj = json.load(rf)
            if isinstance(loaded_obj, dict):
                rec_loaded = loaded_obj
        except Exception:
            rec_loaded = None

    base = _base_coin(res.get("base_coin") or res.get("base") or res.get("symbol"))
    symbol = str(res.get("symbol") or f"{base}USDT").upper()
    x_en_text = build_v2_x_post_message(res, display_tps=display_tps)
    unified_pack = build_v2_unified_signal_post_message(res, display_tps=display_tps, recipe_doc=rec_loaded)
    dur_s = round(to_float(duration_sec, 104.0), 1)
    lang_summary = ", ".join(LOCALE_SPEC_BY_KEY[k]["yt_code"] for k in SIGNAL_YOUTUBE_ACTIVE_LANGS)

    video_caption_ko = (
        f"🎬 [포착영상 V2 · 공용 영문차트 마스터] ${base} ({symbol})\n"
        f"• 공용 용도: X / Rumble / YouTube 원본 (1920x1080 · {dur_s:.1f}s · 썸네일 2초 인트로 · en-US)\n"
        f"• 유튜브 다국어 오디오/메타(9종): {lang_summary} (썸네일 영문 1종 통일 · 하트 황소봇)"
    )
    x_guide_ko = (
        f"🐦 <b>[X 영문 포스팅 원문 · ${html.escape(base)}]</b>\n"
        f"• 규칙 적용: 영어 원문 + 감지가격/최대 TP5% + 해시태그 {count_hashtags(x_en_text)}개(최대 2개 제한)\n"
        f"<pre>{html.escape(x_en_text)}</pre>"
    )
    meta_paths_note = ""
    if snapshot_path or recipe_path:
        meta_paths_note = f"\n• 스냅샷/레시피: {snapshot_path} | {recipe_path}"
    return {
        "video_caption_ko": video_caption_ko + meta_paths_note,
        "x_post_en": x_en_text,
        "x_guide_ko_html": x_guide_ko,
        "unified_title_en": unified_pack["title_en"],
        "unified_description_en": unified_pack["description_en"],
        "unified_guide_ko_html": unified_pack["telegram_html"],
        "multilang_reply_markup": unified_pack["reply_markup"],
        "rumble_title_en": unified_pack["title_en"],
        "rumble_description_en": unified_pack["description_en"],
        "rumble_guide_ko_html": unified_pack["telegram_html"],
        "youtube_title_en": unified_pack["title_en"],
        "youtube_description_en": unified_pack["description_en"],
        "youtube_guide_ko_html": unified_pack["telegram_html"],
    }


def build_v2_telegram_pack_bundle(res_list, duration_sec=208.0, chapters=None, display_tps_list=None):
    """X 2종목+ 풀타임 합본 텔레그램 관리자 알림 패키지 (X 영문 원문 + 캡션 + Rumble·YouTube 공용 1탭 복사)."""
    items = [dict(r) for r in (res_list or []) if isinstance(r, dict)]
    if not items:
        raise ValueError("build_v2_telegram_pack_bundle requires at least one item")
    tps_all = list(display_tps_list or [])
    if len(items) == 1:
        dt0 = tps_all[0] if len(tps_all) > 0 else items[0].get("display_tps")
        return build_v2_telegram_signal_bundle(
            items[0],
            duration_sec=duration_sec,
            display_tps=dt0,
            recipe_doc={"chapters": list(chapters or [])} if chapters else None,
        )

    pack_items = []
    bases = []
    symbols = []
    for idx, res in enumerate(items):
        it = dict(res)
        base = _base_coin(it.get("base_coin") or it.get("base") or it.get("symbol"))
        sym = str(it.get("symbol") or f"{base}USDT").upper()
        it["base_coin"] = base
        it["symbol"] = sym
        if to_float(it.get("price"), 0.0) <= 0 and to_float(it.get("entry_price"), 0.0) > 0:
            it["price"] = to_float(it.get("entry_price"))
        if idx < len(tps_all) and tps_all[idx]:
            it["display_tps"] = list(tps_all[idx])
        bases.append(base)
        symbols.append(sym)
        pack_items.append(it)

    n = len(pack_items)
    x_en_text = build_v2_x_pack_post_message(pack_items, display_tps_list=[it.get("display_tps") for it in pack_items])
    en_meta = build_capture_pack_youtube_meta_dict(pack_items, list(chapters or []), langs=("en",))["en"]
    uni_title = clamp_upload_title(str(en_meta.get("title") or ""), UPLOAD_TITLE_MAX_LEN)
    uni_desc = _to_rumble_description_with_links(str(en_meta.get("description") or ""))
    assert_zero_tip_text(uni_title)
    assert_zero_tip_text(uni_desc)

    tickers_lbl = " · ".join(f"${b}" for b in bases)
    syms_lbl = ", ".join(symbols)
    dur_s = round(to_float(duration_sec, 208.0), 1)
    video_caption_ko = (
        f"🎬 [X 포착영상 V2 · {n}종목 풀타임 합본] {tickers_lbl}\n"
        f"• 포함 종목({n}종): {syms_lbl}\n"
        f"• 공용 용도: X(프리미엄 풀타임) / Rumble 영문차트 합본 (1920x1080 · {dur_s:.1f}s · en-US)"
    )
    unified_guide_ko_html = (
        f"<b>📺▶️ [Rumble · YouTube 공용 영문 업로드 1탭 복사 · {n}종목 합본 ({html.escape(tickers_lbl)})]</b>\n"
        f"• 공용 영상: {n}종목 풀타임 영문차트 합본 (제목 {len(uni_title)}/100자)\n\n"
        f"<b>1) 공용 제목 (터치 복사)</b>\n<code>{html.escape(uni_title)}</code>\n\n"
        f"<b>2) 공용 본문 설명 (터치 복사)</b>\n<pre>{html.escape(uni_desc[:2900])}</pre>"
    )
    return {
        "video_caption_ko": video_caption_ko,
        "x_post_en": x_en_text,
        "unified_title_en": uni_title,
        "unified_description_en": uni_desc,
        "unified_guide_ko_html": unified_guide_ko_html,
        "rumble_title_en": uni_title,
        "rumble_description_en": uni_desc,
        "rumble_guide_ko_html": unified_guide_ko_html,
    }


# =============================================================================
# 5. 통합 영문 썸네일 카피 (포착 · 3종목 · 탑2) & 유튜브 9개 활성 로케일 메타
#    - 썸네일은 A2/사용자 확정: 3종 모두 영문 1장 통일 + AI 황소봇(heart 표정)
# =============================================================================
def get_signal_thumbnail_copy(lang_key="en", tp5_pct=0.0):
    """포착영상 썸네일 영문 통일 카피 (티커 + R5 저항 + 하트 황소봇 + 블리쉬 코인 스캐너 문구)."""
    tp5_pct_f = to_float(tp5_pct, 0.0)
    has_pct = tp5_pct_f > 0
    return {
        "kicker": "BULLISH COIN SCANNER",
        "tp_line": f"R5 RESISTANCE +{tp5_pct_f:.0f}%" if has_pct else "R1–R5 RESISTANCE MAP",
        "mystery": "Detection Conditions Revealed Next Video!",
        "ko_note": "블리쉬 코인 스캐너 (감지 조건 추후 결과 영상 공개)",
        "bull_mood": "heart",
        "rtl": False,
    }


def build_signal_youtube_meta_dict(recipe_doc, langs=SIGNAL_YOUTUBE_ACTIVE_LANGS):
    """포착영상 V2용 Rumble·YouTube 통합 다국어 메타 (사용자 확정 문구 · 제목 <=100자 · 팁 0% · 번체 zh-TW)."""
    base = _base_coin(recipe_doc.get("base_coin") or recipe_doc.get("symbol"))
    symbol = str(recipe_doc.get("symbol") or f"{base}USDT").upper()
    is_long = bool(recipe_doc.get("is_long_term") or str(recipe_doc.get("track_type", "")).upper() == "TRACK_D")
    price = to_float(recipe_doc.get("price"), 1.0)
    e_low = to_float(recipe_doc.get("entry_low"), price * 0.9970)
    e_high = to_float(recipe_doc.get("entry_high"), price * 1.0015)
    e_low_s, e_high_s = _fmt_price_local(e_low), _fmt_price_local(e_high)
    tps = list(recipe_doc.get("display_tps") or [])
    tp5_pct = to_float(tps[4].get("pct"), 0.0) if len(tps) >= 5 else 0.0
    tp5_px_s = str(tps[4].get("price_str") or _fmt_price_local(price * (1.0 + tp5_pct / 100.0))) if len(tps) >= 5 else _fmt_price_local(price)
    chapters = list(recipe_doc.get("chapters") or [])
    ts_lines = "\n".join(f"{_fmt_timestamp(c.get('t', 0))} {c.get('label_en', '')}" for c in chapters)
    ch_block_en = f"Chapters:\n{ts_lines}\n\n" if ts_lines else ""
    hashtags_en = f"#{base} #Crypto #Altcoin #Bybit #CryptoScanner #ChartAnalysis #BCS"
    lt_t_en = "[Long-Term] " if is_long else ""
    lt_b_en = "[Long-Term Strategy Detected]\n" if is_long else ""
    lt_t_ja = "[長期] " if is_long else ""
    lt_t_de = "[Langfrist] " if is_long else ""
    lt_t_zh = "[長線] " if is_long else ""
    lt_t_es = "[Largo Plazo] " if is_long else ""
    lt_t_ar = "[طويل المدى] " if is_long else ""
    lt_t_fr = "[Long Terme] " if is_long else ""
    lt_t_ru = "[Долгосрок] " if is_long else ""
    lt_t_pt = "[Longo Prazo] " if is_long else ""
    lt_t_ko = "[장기] " if is_long else ""

    all_meta = {
        "en": {
            "locale": "en-US",
            "yt_code": "en",
            "title": f"{lt_t_en}${base} ({symbol}) Live Detection · Max TP5 +{tp5_pct:.1f}% Result | {BRAND_NAME}",
            "description": (
                f"{lt_b_en}🔺 Live Scanner Detection on {BRAND_FULL} ({BRAND_NAME})\n\n"
                f"${base} ({symbol})\n"
                f"- Detected Price: {e_low_s} ~ {e_high_s} USDT\n"
                f"- Max Reference Result (TP5): +{tp5_pct:.1f}% ({tp5_px_s})\n\n"
                f"Check the exact details inside this video!\n"
                f"- Subscribe and turn on notifications to watch live videos in real time.\n\n"
                f"{ch_block_en}"
                f"{YOUTUBE_SOCIAL_LINKS_EN}\n\n"
                f"{hashtags_en}\n\n"
                f"{RUMBLE_DISCLAIMER_EN_COPY} (NFA) Follow {WATERMARK_HANDLE}."
            ),
            "tags": [base, symbol, "Crypto", "Bybit", "Futures", "Altcoin", "CryptoScanner", BRAND_NAME],
            "ko_summary": f"${base} 영문 공용 (감지가격 + 최대 TP5 +{tp5_pct:.1f}% 결과값)",
        },
        "ja": {
            "locale": "ja-JP",
            "yt_code": "ja",
            "title": f"{lt_t_ja}${base} ({symbol}) スキャナー検出 · 最大TP5 +{tp5_pct:.1f}% 結果値 | {BRAND_NAME}",
            "description": (
                f"🔺 {BRAND_FULL} ({BRAND_NAME}) リアルタイムスキャナー検出\n\n"
                f"${base} ({symbol})\n"
                f"- 検出価格帯: {e_low_s} ~ {e_high_s} USDT\n"
                f"- 最大参考結果値 (TP5): +{tp5_pct:.1f}% ({tp5_px_s})\n\n"
                f"正確な内容は動画本編でご確認ください！\n"
                f"- チャンネル登録と通知オンでリアルタイム動画をすぐにご覧いただけます。\n\n"
                + (f"チャプター:\n{ts_lines}\n\n" if ts_lines else "")
                + f"#{base} #仮想通貨 #バイビット #アルトコイン #チャート分析 #BCS\n\n"
                f"本アカウントの検出価格・SL・参考抵抗線(TP)はスキャナーのアルゴリズム出力結果であり、特定資産の売買推奨や収益保証ではありません(NFA)。{WATERMARK_HANDLE}"
            ),
            "tags": [base, symbol, "仮想通貨", "バイビット", "アルトコイン", "テクニカル分析", BRAND_NAME],
            "ko_summary": f"${base} 일본어 (ja-JP · 1군)",
        },
        "de": {
            "locale": "de-DE",
            "yt_code": "de",
            "title": f"{lt_t_de}${base} ({symbol}) Scanner-Signal · Max TP5 +{tp5_pct:.1f}% Ergebnis | {BRAND_NAME}",
            "description": (
                f"🔺 Live-Scanner-Erkennung auf {BRAND_FULL} ({BRAND_NAME})\n\n"
                f"${base} ({symbol})\n"
                f"- Erkannter Preis: {e_low_s} ~ {e_high_s} USDT\n"
                f"- Maximaler Referenzwert (TP5): +{tp5_pct:.1f}% ({tp5_px_s})\n\n"
                f"Sieh dir alle genauen Details direkt im Video an!\n"
                f"- Abonniere den Kanal und aktiviere die Glocke, um Live-Videos in Echtzeit zu sehen.\n\n"
                + (f"Kapitel:\n{ts_lines}\n\n" if ts_lines else "")
                + f"#{base} #Krypto #Altcoin #Bybit #Chartanalyse #BCS\n\n"
                f"Erkannter Preis, SL und TP-Referenzwerte sind reine Scanner-Datenausgaben und keine Anlageberatung oder Gewinngarantie (NFA). {WATERMARK_HANDLE}"
            ),
            "tags": [base, symbol, "Krypto", "Bybit", "Futures", "Chartanalyse", "Altcoin", BRAND_NAME],
            "ko_summary": f"${base} 독일어 (de-DE · 1군)",
        },
        "zh_tw": {
            "locale": "zh-TW",
            "yt_code": "zh-TW",
            "title": f"{lt_t_zh}${base} ({symbol}) 掃描器即時偵測 · 最大 TP5 +{tp5_pct:.1f}% 結果值 | {BRAND_NAME}",
            "description": (
                f"🔺 {BRAND_FULL} ({BRAND_NAME}) 即時掃描器偵測\n\n"
                f"${base} ({symbol})\n"
                f"- 偵測價位區間：{e_low_s} ~ {e_high_s} USDT\n"
                f"- 最大參考結果值 (TP5)：+{tp5_pct:.1f}% ({tp5_px_s})\n\n"
                f"詳細內容請直接觀看完整影片！\n"
                f"- 訂閱頻道並開啟小鈴鐺，即可第一時間收看即時影片。\n\n"
                + (f"章節時間軸：\n{ts_lines}\n\n" if ts_lines else "")
                + f"#{base} #加密貨幣 #Bybit #山寨幣 #技術分析 #BCS\n\n"
                f"本帳號標示之偵測價、止損與參考阻力位(TP)僅為演算法掃描器輸出結果，不構成任何投資建議或收益保證，數位資產具本金虧損風險，請審慎評估(NFA)。{WATERMARK_HANDLE}"
            ),
            "tags": [base, symbol, "加密貨幣", "Bybit", "合約交易", "技術分析", "山寨幣", BRAND_NAME],
            "ko_summary": f"${base} 번체 중국어 (zh-TW · 1군 · 간체 금지)",
        },
        "es": {
            "locale": "es-419",
            "yt_code": "es-419",
            "title": f"{lt_t_es}${base} ({symbol}) Detección en Vivo · Máx TP5 +{tp5_pct:.1f}% | {BRAND_NAME}",
            "description": (
                f"🔺 Detección en tiempo real en {BRAND_FULL} ({BRAND_NAME})\n\n"
                f"${base} ({symbol})\n"
                f"- Precio detectado: {e_low_s} ~ {e_high_s} USDT\n"
                f"- Resultado máximo de referencia (TP5): +{tp5_pct:.1f}% ({tp5_px_s})\n\n"
                f"¡Consulta los detalles exactos dentro de este video!\n"
                f"- Suscríbete y activa las notificaciones para ver los videos en tiempo real.\n\n"
                + (f"Capítulos:\n{ts_lines}\n\n" if ts_lines else "")
                + f"#{base} #Cripto #Altcoin #Bybit #AnalisisTecnico #BCS\n\n"
                f"El precio detectado, SL y niveles TP son únicamente salidas algorítmicas del escáner y no constituyen asesoramiento financiero ni garantía de rendimientos (NFA). {WATERMARK_HANDLE}"
            ),
            "tags": [base, symbol, "Cripto", "Bybit", "Futuros", "AnalisisTecnico", "Altcoins", BRAND_NAME],
            "ko_summary": f"${base} 스페인어 (es-419 / es-MX · 2군)",
        },
        "ar": {
            "locale": "ar-XA",
            "yt_code": "ar",
            "title": f"{lt_t_ar}${base} ({symbol}) رصد مباشر · أقصى نتيجة TP5 +{tp5_pct:.1f}% | {BRAND_NAME}",
            "description": (
                f"🔺 رصد مباشر عبر ماسح {BRAND_FULL} ({BRAND_NAME})\n\n"
                f"${base} ({symbol})\n"
                f"- سعر الرصد: {e_low_s} ~ {e_high_s} USDT\n"
                f"- أقصى نتيجة مرجعية (TP5): +{tp5_pct:.1f}% ({tp5_px_s})\n\n"
                f"شاهد التفاصيل الدقيقة بالكامل داخل هذا الفيديو!\n"
                f"- اشترك وفعّل جرس التنبيهات لمشاهدة الفيديوهات المباشرة فور صدورها.\n\n"
                + (f"الفصول:\n{ts_lines}\n\n" if ts_lines else "")
                + f"#{base} #كريبتو #عملات_رقمية #بايبت #تحليل_فني #BCS\n\n"
                f"أسعار الرصد ووقف الخسارة ومستويات المقاومة المرجعية (TP) هي مخرجات خوارزمية فقط ولا تعد نصيحة استثمارية أو ضماناً للأرباح (NFA). {WATERMARK_HANDLE}"
            ),
            "tags": [base, symbol, "كريبتو", "عملات_رقمية", "بايبت", "تحليل_فني", BRAND_NAME],
            "ko_summary": f"${base} 아랍어 (ar-XA / ar-SA · 2군)",
        },
        "fr": {
            "locale": "fr-FR",
            "yt_code": "fr",
            "title": f"{lt_t_fr}${base} ({symbol}) Détection Live · Max TP5 +{tp5_pct:.1f}% | {BRAND_NAME}",
            "description": (
                f"🔺 Détection en direct sur {BRAND_FULL} ({BRAND_NAME})\n\n"
                f"${base} ({symbol})\n"
                f"- Prix détecté : {e_low_s} ~ {e_high_s} USDT\n"
                f"- Résultat maximal de référence (TP5) : +{tp5_pct:.1f}% ({tp5_px_s})\n\n"
                f"Découvrez tous les détails exacts dans cette vidéo !\n"
                f"- Abonnez-vous et activez les notifications pour voir les vidéos en temps réel.\n\n"
                + (f"Chapitres:\n{ts_lines}\n\n" if ts_lines else "")
                + f"#{base} #Crypto #Altcoin #Bybit #AnalyseTechnique #BCS\n\n"
                f"Le prix détecté, le SL et les niveaux TP sont uniquement des sorties algorithmiques du scanner et ne constituent ni un conseil financier ni une garantie de gain (NFA). {WATERMARK_HANDLE}"
            ),
            "tags": [base, symbol, "Crypto", "Bybit", "Futures", "AnalyseTechnique", "Altcoin", BRAND_NAME],
            "ko_summary": f"${base} 프랑스어 (fr-FR · 2군)",
        },
        "ru": {
            "locale": "ru-RU",
            "yt_code": "ru",
            "title": f"{lt_t_ru}${base} ({symbol}) Сигнал сканера · Макс TP5 +{tp5_pct:.1f}% | {BRAND_NAME}",
            "description": (
                f"🔺 Живое обнаружение на {BRAND_FULL} ({BRAND_NAME})\n\n"
                f"${base} ({symbol})\n"
                f"- Цена обнаружения: {e_low_s} ~ {e_high_s} USDT\n"
                f"- Максимальный ориентир (TP5): +{tp5_pct:.1f}% ({tp5_px_s})\n\n"
                f"Смотрите точные подробности внутри этого видео!\n"
                f"- Подпишитесь и включите уведомления, чтобы смотреть видео в реальном времени.\n\n"
                + (f"Таймкоды:\n{ts_lines}\n\n" if ts_lines else "")
                + f"#{base} #Крипто #Альткоины #Bybit #Теханализ #BCS\n\n"
                f"Указанные цены обнаружения, SL и уровни TP являются алгоритмическими данными сканера и не являются финансовой рекомендацией или гарантией дохода (NFA). {WATERMARK_HANDLE}"
            ),
            "tags": [base, symbol, "Крипто", "Bybit", "Фьючерсы", "Теханализ", "Альткоины", BRAND_NAME],
            "ko_summary": f"${base} 러시아어 (ru-RU · 3군)",
        },
        "pt_br": {
            "locale": "pt-BR",
            "yt_code": "pt-BR",
            "title": f"{lt_t_pt}${base} ({symbol}) Detecção ao Vivo · Máx TP5 +{tp5_pct:.1f}% | {BRAND_NAME}",
            "description": (
                f"🔺 Detecção em tempo real no {BRAND_FULL} ({BRAND_NAME})\n\n"
                f"${base} ({symbol})\n"
                f"- Preço detectado: {e_low_s} ~ {e_high_s} USDT\n"
                f"- Resultado máximo de referência (TP5): +{tp5_pct:.1f}% ({tp5_px_s})\n\n"
                f"Confira todos os detalhes exatos dentro deste vídeo!\n"
                f"- Inscreva-se e ative as notificações para assistir aos vídeos em tempo real.\n\n"
                + (f"Capítulos:\n{ts_lines}\n\n" if ts_lines else "")
                + f"#{base} #Cripto #Altcoins #Bybit #AnaliseTecnica #BCS\n\n"
                f"Preço detectado, SL e níveis de resistência (TP) são apenas saídas algorítmicas do scanner e não constituem recomendação de investimento nem garantia de retorno (NFA). {WATERMARK_HANDLE}"
            ),
            "tags": [base, symbol, "Cripto", "Bybit", "Futuros", "AnaliseTecnica", "Altcoins", BRAND_NAME],
            "ko_summary": f"${base} 포르투갈어 브라질 (pt-BR · 3군)",
        },
        "ko": {
            "locale": "ko-KR",
            "yt_code": "ko",
            "title": f"{lt_t_ko}${base} ({symbol}) 스캐너 감지 · 최대 TP5 +{tp5_pct:.1f}% 결과값 | {BRAND_NAME}",
            "description": (
                f"🔺 {BRAND_FULL}({BRAND_NAME}) 실시간 스캐너 포착\n\n"
                f"${base} ({symbol})\n"
                f"- 감지가격: {e_low_s} ~ {e_high_s} USDT\n"
                f"- 최대 참고 결과값 (TP5): +{tp5_pct:.1f}% ({tp5_px_s})\n\n"
                f"영상에서 정확한 내용을 확인하세요!\n"
                f"- 구독과 알림 설정을 하시면 실시간 영상을 확인할 수 있습니다.\n\n"
                + (f"타임라인:\n{ts_lines}\n\n" if ts_lines else "")
                + f"#{base} #바이비트 #알트코인 #선물차트 #스캐너 #BCS\n\n"
                f"본 계정의 감지가격·SL·참고 저항선(TP)은 알고리즘 스캐너 출력 결과이며 특정 자산 매매 권유나 수익 보장이 아닙니다(NFA). {WATERMARK_HANDLE}"
            ),
            "tags": [base, symbol, "바이비트", "알트코인", "선물차트", "스캐너", BRAND_NAME],
            "ko_summary": f"${base} 한국어 기준",
        },
        "it": {
            "locale": "it-IT",
            "yt_code": "it",
            "title": f"{'[Lungo Termine] ' if is_long else ''}${base} ({symbol}) Rilevamento Live · Max TP5 +{tp5_pct:.1f}% | {BRAND_NAME}",
            "description": (
                f"🔺 Rilevamento scanner in tempo reale su {BRAND_FULL} ({BRAND_NAME})\n\n"
                f"${base} ({symbol})\n"
                f"- Prezzo rilevato: {e_low_s} ~ {e_high_s} USDT\n"
                f"- Risultato massimo di riferimento (TP5): +{tp5_pct:.1f}% ({tp5_px_s})\n\n"
                f"Guarda tutti i dettagli esatti all'interno di questo video!\n"
                f"- Iscriviti e attiva la campanella per guardare i video live in tempo reale.\n\n"
                + (f"Capitoli:\n{ts_lines}\n\n" if ts_lines else "")
                + f"#{base} #Crypto #Altcoin #Bybit #AnalisiTecnica #BCS\n\n"
                f"I prezzi rilevati, SL e livelli TP sono solo output algoritmici dello scanner e non costituiscono consulenza finanziaria o garanzia di profitto (NFA). {WATERMARK_HANDLE}"
            ),
            "tags": [base, symbol, "Crypto", "Bybit", "Altcoin", "AnalisiTecnica", BRAND_NAME],
            "ko_summary": f"${base} 이탈리아어 (it-IT)",
        },
        "nl": {
            "locale": "nl-NL",
            "yt_code": "nl",
            "title": f"{'[Lange Termijn] ' if is_long else ''}${base} ({symbol}) Live Scanner · Max TP5 +{tp5_pct:.1f}% | {BRAND_NAME}",
            "description": (
                f"🔺 Live scannerdetectie op {BRAND_FULL} ({BRAND_NAME})\n\n"
                f"${base} ({symbol})\n"
                f"- Gedetecteerde prijs: {e_low_s} ~ {e_high_s} USDT\n"
                f"- Maximaal referentieresultaat (TP5): +{tp5_pct:.1f}% ({tp5_px_s})\n\n"
                f"Bekijk de exacte details direct in deze video!\n"
                f"- Abonneer je en zet meldingen aan om live video's direct te bekijken.\n\n"
                + (f"Hoofdstukken:\n{ts_lines}\n\n" if ts_lines else "")
                + f"#{base} #Crypto #Altcoin #Bybit #TechnischeAnalyse #BCS\n\n"
                f"Gedetecteerde prijzen, SL en TP-niveaus zijn uitsluitend algoritmische scanneruitvoer en geen financieel advies of winstgarantie (NFA). {WATERMARK_HANDLE}"
            ),
            "tags": [base, symbol, "Crypto", "Bybit", "Altcoin", "TechnischeAnalyse", BRAND_NAME],
            "ko_summary": f"${base} 네덜란드어 (nl-NL)",
        },
        "pl": {
            "locale": "pl-PL",
            "yt_code": "pl",
            "title": f"{'[Długi Termin] ' if is_long else ''}${base} ({symbol}) Wykrycie Live · Max TP5 +{tp5_pct:.1f}% | {BRAND_NAME}",
            "description": (
                f"🔺 Wykrycie skanera na żywo w {BRAND_FULL} ({BRAND_NAME})\n\n"
                f"${base} ({symbol})\n"
                f"- Wykryta cena: {e_low_s} ~ {e_high_s} USDT\n"
                f"- Maksymalny wynik referencyjny (TP5): +{tp5_pct:.1f}% ({tp5_px_s})\n\n"
                f"Sprawdź dokładne szczegóły w tym materiale wideo!\n"
                f"- Zasubskrybuj i włącz powiadomienia, aby oglądać sygnały na żywo.\n\n"
                + (f"Rozdziały:\n{ts_lines}\n\n" if ts_lines else "")
                + f"#{base} #Krypto #Altcoin #Bybit #AnalizaTechniczna #BCS\n\n"
                f"Wykryte ceny, poziomy SL i TP są wyłącznie danymi algorytmicznymi skanera i nie stanowią porady inwestycyjnej ani gwarancji zysku (NFA). {WATERMARK_HANDLE}"
            ),
            "tags": [base, symbol, "Krypto", "Bybit", "Altcoin", "AnalizaTechniczna", BRAND_NAME],
            "ko_summary": f"${base} 폴란드어 (pl-PL)",
        },
        "id": {
            "locale": "id-ID",
            "yt_code": "id",
            "title": f"{'[Jangka Panjang] ' if is_long else ''}${base} ({symbol}) Deteksi Live · Maks TP5 +{tp5_pct:.1f}% | {BRAND_NAME}",
            "description": (
                f"🔺 Deteksi pemindai real-time di {BRAND_FULL} ({BRAND_NAME})\n\n"
                f"${base} ({symbol})\n"
                f"- Harga terdeteksi: {e_low_s} ~ {e_high_s} USDT\n"
                f"- Hasil referensi maksimum (TP5): +{tp5_pct:.1f}% ({tp5_px_s})\n\n"
                f"Lihat detail lengkapnya langsung di dalam video ini!\n"
                f"- Subscribe dan aktifkan notifikasi untuk menonton video live secara real-time.\n\n"
                + (f"Bab:\n{ts_lines}\n\n" if ts_lines else "")
                + f"#{base} #Kripto #Altcoin #Bybit #AnalisisTeknikal #BCS\n\n"
                f"Harga deteksi, SL, dan level TP hanya merupakan data keluaran algoritma pemindai dan bukan saran keuangan atau jaminan keuntungan (NFA). {WATERMARK_HANDLE}"
            ),
            "tags": [base, symbol, "Kripto", "Bybit", "Altcoin", "AnalisisTeknikal", BRAND_NAME],
            "ko_summary": f"${base} 인도네시아어 (id-ID)",
        },
        "hi": {
            "locale": "hi-IN",
            "yt_code": "hi",
            "title": f"{'[लॉन्ग-टर्म] ' if is_long else ''}${base} ({symbol}) लाइव स्कैनर · अधिकतम TP5 +{tp5_pct:.1f}% | {BRAND_NAME}",
            "description": (
                f"🔺 {BRAND_FULL} ({BRAND_NAME}) पर लाइव स्कैनर डिटेक्शन\n\n"
                f"${base} ({symbol})\n"
                f"- डिटेक्ट कीमत: {e_low_s} ~ {e_high_s} USDT\n"
                f"- अधिकतम रेफरेंस परिणाम (TP5): +{tp5_pct:.1f}% ({tp5_px_s})\n\n"
                f"सटीक चार्ट विवरण इस वीडियो के अंदर देखें!\n"
                f"- लाइव वीडियो तुरंत देखने के लिए सब्सक्राइब करें और नोटिफिकेशन चालू करें।\n\n"
                + (f"अध्याय:\n{ts_lines}\n\n" if ts_lines else "")
                + f"#{base} #Crypto #Altcoin #Bybit #ChartAnalysis #BCS\n\n"
                f"डिटेक्ट की गई कीमत, SL और TP स्तर केवल एल्गोरिदमिक स्कैनर डेटा आउटपुट हैं और यह वित्तीय सलाह या लाभ की गारंटी नहीं है (NFA)। {WATERMARK_HANDLE}"
            ),
            "tags": [base, symbol, "Crypto", "Bybit", "Altcoin", "ChartAnalysis", BRAND_NAME],
            "ko_summary": f"${base} 힌디어 (hi-IN)",
        },
        "uk": {
            "locale": "uk-UA",
            "yt_code": "uk",
            "title": f"{'[Довгострок] ' if is_long else ''}${base} ({symbol}) Сигнал сканера · Макс TP5 +{tp5_pct:.1f}% | {BRAND_NAME}",
            "description": (
                f"🔺 Виявлення сканером у реальному часі на {BRAND_FULL} ({BRAND_NAME})\n\n"
                f"${base} ({symbol})\n"
                f"- Ціна виявлення: {e_low_s} ~ {e_high_s} USDT\n"
                f"- Максимальний орієнтир (TP5): +{tp5_pct:.1f}% ({tp5_px_s})\n\n"
                f"Дивіться точні деталі графіка всередині цього відео!\n"
                f"- Підпишіться та увімкніть сповіщення, щоб переглядати відео наживо.\n\n"
                + (f"Розділи:\n{ts_lines}\n\n" if ts_lines else "")
                + f"#{base} #Крипто #Альткоїни #Bybit #Теханаліз #BCS\n\n"
                f"Зазначені ціни виявлення, SL та рівні TP є лише алгоритмічними даними сканера і не є фінансовою порадою чи гарантією прибутку (NFA). {WATERMARK_HANDLE}"
            ),
            "tags": [base, symbol, "Крипто", "Bybit", "Альткоїни", "Теханаліз", BRAND_NAME],
            "ko_summary": f"${base} 우크라이나어 (uk-UA)",
        },
        "bn": {
            "locale": "bn-BD",
            "yt_code": "bn",
            "title": f"{'[দীর্ঘমেয়াদী] ' if is_long else ''}${base} ({symbol}) লাইভ স্ক্যানার · সর্বোচ্চ TP5 +{tp5_pct:.1f}% | {BRAND_NAME}",
            "description": (
                f"🔺 {BRAND_FULL} ({BRAND_NAME}) লাইভ স্ক্যানার শনাক্তকরণ\n\n"
                f"${base} ({symbol})\n"
                f"- শনাক্তকৃত মূল্য: {e_low_s} ~ {e_high_s} USDT\n"
                f"- সর্বোচ্চ রেফারেন্স ফলাফল (TP5): +{tp5_pct:.1f}% ({tp5_px_s})\n\n"
                f"সম্পূর্ণ চার্ট বিবরণ সরাসরি এই ভিডিওতে দেখুন!\n"
                f"- লাইভ ভিডিও তাৎক্ষণিক দেখতে সাবস্ক্রাইব করুন এবং নোটিফিকেশন চালু করুন।\n\n"
                + (f"অধ্যায়:\n{ts_lines}\n\n" if ts_lines else "")
                + f"#{base} #Crypto #Altcoin #Bybit #ChartAnalysis #BCS\n\n"
                f"শনাক্তকৃত মূল্য, SL এবং TP স্তর শুধুমাত্র অ্যালগরিদমিক স্ক্যানার ডেটা আউটপুট এবং কোনো আর্থিক পরামর্শ বা মুনাফার নিশ্চয়তা নয় (NFA)। {WATERMARK_HANDLE}"
            ),
            "tags": [base, symbol, "Crypto", "Bybit", "Altcoin", "ChartAnalysis", BRAND_NAME],
            "ko_summary": f"${base} 벵골어 (bn-BD)",
        },
    }

    selected = {}
    for lang_key in langs:
        norm_k = yt_bcp47_to_internal_key(lang_key)
        blk = dict(all_meta.get(norm_k) or all_meta.get(lang_key) or all_meta["en"])
        blk["title"] = clamp_upload_title(sanitize_resistance_copy(blk["title"]), UPLOAD_TITLE_MAX_LEN)
        desc_s = sanitize_resistance_copy(blk["description"])
        if FREE_TELEGRAM_URL not in desc_s:
            desc_s = f"{desc_s}\n\n{YOUTUBE_SOCIAL_LINKS_EN}"
        blk["description"] = desc_s
        assert_zero_tip_text(blk["title"])
        assert_zero_tip_text(blk["description"])
        if norm_k == "zh_tw" and contains_simplified_cn(blk["title"] + blk["description"]):
            raise ValueError("Simplified Chinese character detected in zh_tw metadata")
        selected[lang_key] = blk
    return selected


# =============================================================================
# 6. 주간 3종목(TOP 3) · 탑2(Monday) 다국어 더빙 / X / Rumble / YouTube 메타 빌더
# =============================================================================
def _weekly_multi_tts_fill(sg, mode, date_str="", sym_txt="", base="", peak=0.0, sl_p=0.0, mfe=0.0, post_hi=0.0, score=90, c_track="", btc_1h=0.0, lesson_en="", atype="", tp_stage=3):
    """주간 TOP4 / Monday 세그먼트에 2·3군 다국어(es/ar/fr/ru/pt_br) TTS 문구 확장 주입 (실제 TP 도달 단계 반영)."""
    key = str(sg.get("key") or "")
    out = dict(sg)
    stage_i = int(tp_stage) if tp_stage is not None else 3
    if mode in ("top3", "top4"):
        if key == "intro":
            extra = {
                "es": f"¡TOP 4 de Bullish Coin Scanner: {sym_txt}! Hoy revisamos los picos reales y las condiciones del escáner.",
                "ar": f"أفضل أربع عملات في ماسح بوليش كوين: {sym_txt}! نستعرض اليوم القمم المحققة وشروط الرصد.",
                "fr": f"TOP 4 de Bullish Coin Scanner : {sym_txt} ! Découvrons les pics réels et les conditions du scanner.",
                "ru": f"Топ-4 лучших сигналов Bullish Coin Scanner: {sym_txt}! Разбираем реальные пики и условия сканера.",
                "pt_br": f"TOP 4 do Bullish Coin Scanner: {sym_txt}! Hoje revisamos os picos reais e as condições do scanner.",
            }
        elif key.endswith("_before"):
            extra = {
                "es": f"{base}, alcanzando un pico de más {peak:.1f} por ciento. Aquí está la captura Before original.",
                "ar": f"عملة {base} التي حققت قمة موجب {peak:.1f} بالمئة، وهذه هي لقطة ما قبل الانطلاق.",
                "fr": f"{base}, avec un pic à plus {peak:.1f} pour cent. Voici le graphique initial avant détection.",
                "ru": f"{base}, показавший пик плюс {peak:.1f} процента. Исходный график в момент срабатывания сканера.",
                "pt_br": f"{base}, alcançando pico de mais {peak:.1f} por cento. Veja o gráfico original no momento da detecção.",
            }
        elif key.endswith("_replay"):
            if stage_i >= 3:
                extra = {
                    "es": f"Repetición real de velas de {base}, superando R1, R2 y R3 hasta más {peak:.1f} por ciento.",
                    "ar": f"إعادة عرض الشموع الحية لعملة {base} وتجاوز R1 وR2 وR3 حتى موجب {peak:.1f} بالمئة.",
                    "fr": f"Replay réel des bougies sur {base}, franchissant R1, R2 et R3 jusqu'à plus {peak:.1f} pour cent.",
                    "ru": f"Реальный повтор свечей {base}: пробой R1, R2 и R3 вплоть до плюс {peak:.1f} процента.",
                    "pt_br": f"Replay real dos candles de {base}, rompendo R1, R2 e R3 até mais {peak:.1f} por cento.",
                }
            elif stage_i == 2:
                extra = {
                    "es": f"Repetición real de velas de {base}, superando R1 y R2 hasta un pico de más {peak:.1f} por ciento.",
                    "ar": f"إعادة عرض الشموع الحية لعملة {base} وتجاوز R1 وR2 حتى قمة موجب {peak:.1f} بالمئة.",
                    "fr": f"Replay réel des bougies sur {base}, franchissant R1 et R2 jusqu'à un pic de plus {peak:.1f} pour cent.",
                    "ru": f"Реальный повтор свечей {base}: пробой R1 и R2 до пика плюс {peak:.1f} процента.",
                    "pt_br": f"Replay real dos candles de {base}, rompendo R1 e R2 até pico de mais {peak:.1f} por cento.",
                }
            elif stage_i == 1:
                extra = {
                    "es": f"Repetición real de velas de {base}, alcanzando R1 y un pico de más {peak:.1f} por ciento.",
                    "ar": f"إعادة عرض الشموع الحية لعملة {base} وبلوغ R1 مع قمة موجب {peak:.1f} بالمئة.",
                    "fr": f"Replay réel des bougies sur {base}, atteignant R1 avec un pic à plus {peak:.1f} pour cent.",
                    "ru": f"Реальный повтор свечей {base}: достижение R1 и пика плюс {peak:.1f} процента.",
                    "pt_br": f"Replay real dos candles de {base}, atingindo R1 e pico de mais {peak:.1f} por cento.",
                }
            else:
                extra = {
                    "es": f"Replay real de {base}: alcanzó un pico de más {peak:.1f} por ciento y cerró la estrategia sin tocar R1.",
                    "ar": f"إعادة عرض {base}: وصلت القمة إلى موجب {peak:.1f} بالمئة وانتهت الاستراتيجية قبل بلوغ R1.",
                    "fr": f"Replay réel sur {base} : le cours a atteint plus {peak:.1f} pour cent, puis la stratégie s'est clôturée avant R1.",
                    "ru": f"Повтор свечей {base}: достигнут пик плюс {peak:.1f} процента, и стратегия завершилась до касания R1.",
                    "pt_br": f"Replay real de {base}: atingiu pico de mais {peak:.1f} por cento e encerrou a estratégia antes de R1.",
                }
        elif key.endswith("_reveal"):
            if stage_i >= 3:
                extra = {
                    "es": f"¡R3 alcanzado, condiciones reveladas! {base} activó {c_track} con puntuación {score}.",
                    "ar": f"تم بلوغ R3 وكشف الشروط! عملة {base} رُصدت عبر {c_track} بدرجة {score}.",
                    "fr": f"R3 atteint, conditions dévoilées ! {base} déclenché via {c_track} avec un score de {score}.",
                    "ru": f"R3 достигнут, условия раскрыты! {base} сработал по {c_track} с рейтингом {score}.",
                    "pt_br": f"R3 atingido, condições reveladas! {base} disparou via {c_track} com pontuação {score}.",
                }
            elif stage_i >= 1:
                r_lbl = f"R{stage_i}"
                extra = {
                    "es": f"¡{r_lbl} alcanzado con pico de más {peak:.1f} por ciento! {base} activó {c_track} con puntuación {score}.",
                    "ar": f"تم بلوغ {r_lbl} بقمة موجب {peak:.1f} بالمئة! عملة {base} رُصدت عبر {c_track} بدرجة {score}.",
                    "fr": f"{r_lbl} atteint avec un pic à plus {peak:.1f} pour cent ! {base} déclenché via {c_track} avec un score de {score}.",
                    "ru": f"{r_lbl} достигнут с пиком плюс {peak:.1f} процента! {base} сработал по {c_track} с рейтингом {score}.",
                    "pt_br": f"{r_lbl} atingido com pico de mais {peak:.1f} por cento! {base} disparou via {c_track} com pontuação {score}.",
                }
            else:
                extra = {
                    "es": f"Pico de más {peak:.1f} por ciento antes de R1. Condiciones detectadas en {base}: {c_track} con puntuación {score}.",
                    "ar": f"قمة موجب {peak:.1f} بالمئة وانتهت الاستراتيجية قبل R1. شروط رصد {base}: {c_track} بدرجة {score}.",
                    "fr": f"Pic à plus {peak:.1f} pour cent clôturé avant R1. Conditions sur {base} : {c_track}, score {score}.",
                    "ru": f"Пик плюс {peak:.1f} процента с завершением до R1. Условия сканера для {base}: {c_track}, рейтинг {score}.",
                    "pt_br": f"Pico de mais {peak:.1f} por cento encerrado antes de R1. Condições em {base}: {c_track}, pontuação {score}.",
                }
        else:
            extra = {
                "es": "Estos fueron los 4 mejores resultados del ciclo. Suscríbete y activa las alertas para el próximo aviso.",
                "ar": "كانت هذه أفضل أربع نتائج لهذا الأسبوع. اشترك وفعّل التنبيهات لمتابعة الإشارة القادمة.",
                "fr": "Voici nos 4 meilleures performances du cycle. Abonnez-vous et activez les alertes.",
                "ru": "Это был разбор топ-4 монет цикла. Подпишитесь и включите уведомления перед следующим сигналом.",
                "pt_br": "Estes foram os 4 maiores destaques do ciclo. Inscreva-se e ative o sino para os próximos alertas.",
            }
    else:
        if key == "intro":
            extra = {
                "es": f"Resumen semanal del lunes ({date_str}): TOP 2 ganadores y 2 lecciones de gestión.",
                "ar": f"المراجعة الأسبوعية ليوم الاثنين ({date_str}): أفضل عملتين ودرسان في إدارة المخاطر.",
                "fr": f"Revue hebdomadaire du lundi ({date_str}) : TOP 2 gagnants et 2 leçons d'invalidation.",
                "ru": f"Понедельный обзор ({date_str}): топ-2 лидера роста и 2 разбора стоп-лоссов.",
                "pt_br": f"Resumo semanal de segunda ({date_str}): TOP 2 vencedoras e 2 lições de gerenciamento.",
            }
        elif "_top_" in key and key.endswith("_before"):
            extra = {
                "es": f"TOP semanal: {base} subiendo más {peak:.1f} por ciento. Captura original Before.",
                "ar": f"من أفضل عملتين: {base} بصعود موجب {peak:.1f} بالمئة، وهذه لقطة الرصد الأولية.",
                "fr": f"TOP hebdomadaire : {base} à plus {peak:.1f} pour cent. Capture initiale avant mouvement.",
                "ru": f"Топ недели: {base}, рост плюс {peak:.1f} процента. Исходная картина до импульса.",
                "pt_br": f"TOP da semana: {base} subindo mais {peak:.1f} por cento. Gráfico original antes da alta.",
            }
        elif "_top_" in key and key.endswith("_replay"):
            if stage_i >= 3:
                extra = {
                    "es": f"Replay real de {base} superando R1, R2 y R3 hasta más {peak:.1f} por ciento.",
                    "ar": f"إعادة مسار {base} وتجاوز R1 وR2 وR3 نحو موجب {peak:.1f} بالمئة.",
                    "fr": f"Replay réel de {base} à travers R1, R2 et R3 jusqu'à plus {peak:.1f} pour cent.",
                    "ru": f"Реальный проход {base} через R1, R2 и R3 до плюс {peak:.1f} процента.",
                    "pt_br": f"Replay real de {base} rompendo R1, R2 e R3 até mais {peak:.1f} por cento.",
                }
            elif stage_i == 2:
                extra = {
                    "es": f"Replay real de {base} superando R1 y R2 hasta un pico de más {peak:.1f} por ciento.",
                    "ar": f"إعادة مسار {base} وتجاوز R1 وR2 نحو قمة موجب {peak:.1f} بالمئة.",
                    "fr": f"Replay réel de {base} franchissant R1 et R2 jusqu'à plus {peak:.1f} pour cent.",
                    "ru": f"Реальный проход {base} через R1 и R2 до плюс {peak:.1f} процента.",
                    "pt_br": f"Replay real de {base} rompendo R1 e R2 até mais {peak:.1f} por cento.",
                }
            elif stage_i == 1:
                extra = {
                    "es": f"Replay real de {base} superando R1 hasta un pico de más {peak:.1f} por ciento.",
                    "ar": f"إعادة مسار {base} وبلوغ R1 حتى قمة موجب {peak:.1f} بالمئة.",
                    "fr": f"Replay réel de {base} atteignant R1 jusqu'à plus {peak:.1f} pour cent.",
                    "ru": f"Реальный проход {base} через R1 до пика плюс {peak:.1f} процента.",
                    "pt_br": f"Replay real de {base} atingindo R1 até mais {peak:.1f} por cento.",
                }
            else:
                extra = {
                    "es": f"Replay real de {base}: alcanzó más {peak:.1f} por ciento pero cerró la estrategia antes de R1.",
                    "ar": f"إعادة مسار {base}: حققت قمة موجب {peak:.1f} بالمئة لكنها أغلقت قبل بلوغ R1.",
                    "fr": f"Replay réel de {base} : pic à plus {peak:.1f} pour cent mais clôture avant R1.",
                    "ru": f"Повтор {base}: пик плюс {peak:.1f} процента, стратегия завершилась до R1.",
                    "pt_br": f"Replay real de {base}: atingiu mais {peak:.1f} por cento, mas encerrou antes de R1.",
                }
        elif "_top_" in key and key.endswith("_reveal"):
            if stage_i >= 3:
                extra = {
                    "es": f"Condición revelada en R3: {base} mediante {c_track} con {score} puntos.",
                    "ar": f"تم كشف شرط R3 لعملة {base} عبر {c_track} بدرجة {score}.",
                    "fr": f"Condition révélée sur R3 : {base} sur {c_track} avec {score} points.",
                    "ru": f"Условие по достижении R3: {base} через {c_track}, рейтинг {score}.",
                    "pt_br": f"Condição revelada no R3: {base} via {c_track} com {score} pontos.",
                }
            elif stage_i >= 1:
                r_lbl = f"R{stage_i}"
                extra = {
                    "es": f"Condición revelada ({r_lbl}): {base} mediante {c_track} con {score} puntos.",
                    "ar": f"تم كشف الشروط ({r_lbl}) لعملة {base} عبر {c_track} بدرجة {score}.",
                    "fr": f"Condition révélée ({r_lbl}) : {base} sur {c_track} avec {score} points.",
                    "ru": f"Условие ({r_lbl}): {base} через {c_track}, рейтинг {score}.",
                    "pt_br": f"Condição revelada ({r_lbl}): {base} via {c_track} com {score} pontos.",
                }
            else:
                extra = {
                    "es": f"Estrategia cerrada antes de R1 con pico de más {peak:.1f}%: {base} vía {c_track} ({score} pts).",
                    "ar": f"انتهت الاستراتيجية قبل R1 بقمة موجب {peak:.1f}%: {base} عبر {c_track} ({score}).",
                    "fr": f"Stratégie clôturée avant R1 avec pic de plus {peak:.1f}% : {base} via {c_track} ({score} pts).",
                    "ru": f"Стратегия закрыта до R1 на пике +{peak:.1f}%: {base} по {c_track} ({score} баллов).",
                    "pt_br": f"Estratégia encerrada antes de R1 com pico de +{peak:.1f}%: {base} via {c_track} ({score} pts).",
                }
        elif "_missed_" in key and key.endswith("_replay"):
            extra = {
                "es": f"Caso {base}: stop en {sl_p:.1f} por ciento tras +{mfe:.1f}% y rebote posterior de +{post_hi:.1f}%.",
                "ar": f"مراجعة {base}: توقف عند {sl_p:.1f}% ثم ارتداد لاحق خلال 24 ساعة حتى +{post_hi:.1f}%.",
                "fr": f"Cas {base} : stop à {sl_p:.1f}% suivi d'un rebond de +{post_hi:.1f}% sous 24 heures.",
                "ru": f"Разбор {base}: стоп {sl_p:.1f}% после +{mfe:.1f}% и последующий отскок +{post_hi:.1f}% за 24 часа.",
                "pt_br": f"Caso {base}: stop em {sl_p:.1f}% seguido de recuperação de +{post_hi:.1f}% em 24 horas.",
            }
        elif "_missed_" in key and key.endswith("_card"):
            extra = {
                "es": f"Diagnóstico postmortem {atype}, BTC 1H en {btc_1h:+.1f}%: {lesson_en}",
                "ar": f"نتيجة الفحص {atype} مع حركة بيتكوين {btc_1h:+.1f}%: {lesson_en}",
                "fr": f"Verdict postmortem {atype}, BTC 1H à {btc_1h:+.1f}% : {lesson_en}",
                "ru": f"Вывод разбора {atype} при BTC {btc_1h:+.1f}%: {lesson_en}",
                "pt_br": f"Diagnóstico {atype} com BTC em {btc_1h:+.1f}%: {lesson_en}",
            }
        else:
            extra = {
                "es": "Concluimos el resumen semanal de 4 monedas. Suscríbete para no perder el próximo escaneo.",
                "ar": "نختتم التقرير الأسبوعي لأربع عملات. اشترك لمتابعة عمليات المسح القادمة.",
                "fr": "Fin de notre bilan hebdomadaire sur 4 actifs. Abonnez-vous pour les prochains signaux.",
                "ru": "На этом недельный разбор 4 монет завершён. Подпишитесь на следующие сигналы.",
                "pt_br": "Encerramos o placar semanal de 4 moedas. Inscreva-se para os próximos alertas.",
            }
    for k_l, val_l in extra.items():
        if not out.get(f"tts_{k_l}"):
            out[f"tts_{k_l}"] = val_l
    out.setdefault("ko_meaning", str(out.get("sub_ko_jp") or out.get("tts_ko") or ""))
    return out


def build_report_x_copy_v2(mode, bundle):
    """TOP4 / Monday 공용 X 원문: 순수 영어 + 해시태그 최대 2개 + 팁 0%."""
    m = str(mode or "top3").strip().lower()
    if m in ("top3", "top4"):
        picks = list(bundle.get("picks") or [])[:4]
        p_txt = " | ".join(f"${_base_coin(p.get('base_coin') or p.get('symbol'))} +{to_float(p.get('peak_pct')):.1f}%" for p in picks) or "$ALT"
        first_tag = _normalize_hashtag_token(picks[0].get("base_coin") or picks[0].get("symbol")) if picks else "#Altcoins"
        x_en = (
            f"🏆 TOP 4 PEAK Runners: {p_txt}\n\n"
            "Exact scanner detection reasons are revealed in the full video!\n"
            "Did you find these scanner outputs helpful?\n\n"
            f"{first_tag} #Crypto\n\n"
            f"{X_DISCLAIMER_EN_COPY}"
        )
    else:
        t2_list = list(bundle.get("top2") or [])[:2]
        m2_list = list(bundle.get("missed2") or [])[:2]
        t2 = " | ".join(f"${_base_coin(p.get('base_coin') or p.get('symbol'))} +{to_float(p.get('peak_pct')):.1f}%" for p in t2_list)
        m2 = " | ".join(f"${_base_coin(p.get('base_coin') or p.get('symbol'))} {to_float(p.get('sl_pct')):.1f}%" for p in m2_list)
        x_en = (
            f"📊 Monday Review — TOP 2 ({t2}) & 2 Regret Stops ({m2})\n\n"
            "Live candle replay, exact scanner detection reasons & 24H postmortem path inside!\n"
            "Did you find these scanner outputs helpful?\n\n"
            "#Crypto #Altcoin\n\n"
            f"{X_DISCLAIMER_EN_COPY}"
        )
    assert_zero_tip_text(x_en)
    if count_hashtags(x_en) > 2:
        raise ValueError(f"Report X post exceeded 2 hashtags: {count_hashtags(x_en)}")
    return {"en": x_en}


def build_report_unified_copy_v2(mode, bundle, meta_i18n=None):
    """TOP3 / Monday 공용 Rumble · YouTube 통합 영문 복사 + 8개국 개별 버튼."""
    m = str(mode or (bundle or {}).get("mode") or "top3").strip().lower()
    en_meta = dict((meta_i18n or {}).get("en") or {})
    if not en_meta.get("title") or not en_meta.get("description"):
        en_meta = build_report_youtube_meta_dict(bundle or {}, mode=m, langs=("en",))["en"]
    title_en = clamp_upload_title(str(en_meta.get("title") or ""), UPLOAD_TITLE_MAX_LEN)
    desc_en = _to_rumble_description_with_links(str(en_meta.get("description") or ""))
    assert_zero_tip_text(title_en)
    assert_zero_tip_text(desc_en)
    payload = build_report_copy_payload(m, bundle or {})
    reply_markup = build_multilang_copy_reply_markup(payload)
    mode_tag = "4종목 TOP 4" if m in ("top3", "top4") else "주간 TOP2+아쉬운2"
    tg_html = (
        f"<b>📺▶️ [Rumble · YouTube 공용 영문 업로드 1탭 복사 · {mode_tag}]</b>\n"
        f"• 공용 영상: X·럼블·유튜브 영문차트 마스터 (제목 {len(title_en)}/100자)\n\n"
        f"<b>1) 공용 제목 (터치 복사)</b>\n<code>{html.escape(title_en)}</code>\n\n"
        f"<b>2) 공용 본문 설명 (터치 복사)</b>\n<pre>{html.escape(desc_en[:2900])}</pre>"
    )
    return {
        "title_en": title_en,
        "description_en": desc_en,
        "tags": list(en_meta.get("tags") or []),
        "telegram_html": tg_html,
        "reply_markup": reply_markup,
        "copy_payload": payload,
    }


def build_report_rumble_copy_v2(mode, bundle, meta_i18n=None):
    """TOP3 / Monday 공용 Rumble·YouTube 통합 호환 래퍼."""
    return build_report_unified_copy_v2(mode, bundle, meta_i18n=meta_i18n)


def build_report_youtube_copy_v2(mode, bundle, meta_i18n=None):
    """TOP3 / Monday 공용 YouTube·Rumble 통합 호환 래퍼."""
    return build_report_unified_copy_v2(mode, bundle, meta_i18n=meta_i18n)


def build_report_youtube_meta_dict(report_bundle, mode="top3", langs=SIGNAL_YOUTUBE_ACTIVE_LANGS):
    """TOP3 / Monday 공용 Rumble·YouTube 통합 9개 활성 로케일(+선택 ko) 메타 (제목 <=100자 · 팁 0% · 번체 zh-TW)."""
    m = str(mode or report_bundle.get("mode") or "top3").strip().lower()
    date_str = str(report_bundle.get("date_str") or "")
    chapters = list(report_bundle.get("chapters") or [])
    ts_lines = "\n".join(f"{_fmt_timestamp(c.get('t', 0))} {c.get('label_en', '')}" for c in chapters)

    if m in ("top3", "top4"):
        picks = list(report_bundle.get("picks") or [])[:4]
        syms_pct_int_raw = " | ".join(
            f"${_base_coin(p.get('base_coin') or p.get('symbol'))} +{to_float(p.get('peak_pct', p.get('max_favorable_pct'))):.0f}%"
            for p in picks
        ) or "$ALT"
        syms_pct_int_compact = " | ".join(
            f"${_strip_ticker_multiplier_prefix(_base_coin(p.get('base_coin') or p.get('symbol')))} +{to_float(p.get('peak_pct', p.get('max_favorable_pct'))):.0f}%"
            for p in picks
        ) or "$ALT"
        syms_pct_int = syms_pct_int_compact if len(syms_pct_int_raw) > 40 else syms_pct_int_raw
        syms_pct_full = " | ".join(
            f"${_base_coin(p.get('base_coin') or p.get('symbol'))} +{to_float(p.get('peak_pct', p.get('max_favorable_pct'))):.1f}%"
            for p in picks
        ) or "$ALT"
        all_meta = {
            "en": {
                "locale": "en-US", "yt_code": "en",
                "title": f"TOP 4 PEAK Winners ({syms_pct_int}) · Scanner Conditions First Revealed | {BRAND_NAME}",
                "description": (
                    f"🏆 {BRAND_FULL} — TOP 4 PEAK Showcase ({date_str})\n"
                    f"{syms_pct_full}\n\n"
                    f"Watch the live Bybit candle replay and exact scanner detection reasons revealed in the full video!\n"
                    f"Did you find these scanner outputs helpful? Subscribe and turn on notifications for the next breakout scan.\n\n"
                    + (f"Chapters:\n{ts_lines}\n\n" if ts_lines else "")
                    + f"{YOUTUBE_SOCIAL_LINKS_EN}\n\n"
                    + "#Crypto #Altcoins #Bybit #CryptoScanner #ChartReplay #BCS\n\n"
                    f"{RUMBLE_DISCLAIMER_EN_COPY} (NFA) Follow {WATERMARK_HANDLE}."
                ),
                "tags": ["Crypto", "Bybit", "Top4", "Altcoins", "QuantScanner", BRAND_NAME],
            },
            "ko": {
                "locale": "ko-KR", "yt_code": "ko",
                "title": f"TOP 4 최고점 달성 ({syms_pct_int}) · 스캐너 감지 사유 공개 | {BRAND_NAME}",
                "description": (
                    f"🏆 {BRAND_FULL} — 실전 TOP 4 최고점 달성 ({date_str})\n"
                    f"{syms_pct_full}\n\n"
                    f"실전 바이비트 캔들 리플레이와 정확한 스캐너 감지 사유가 영상에서 공개됩니다!\n"
                    f"이 스캐너 출력이 도움이 되셨나요? 구독과 알림 설정으로 다음 실시간 스캔을 받아보세요.\n\n"
                    + (f"타임라인:\n{ts_lines}\n\n" if ts_lines else "")
                    + "#바이비트 #알트코인 #TOP4 #퀀트스캐너 #실전복기 #BCS\n\n"
                    f"본 계정의 감지가격·SL·참고 저항선(R1–R5)은 알고리즘 스캐너 출력 결과이며 투자 권유나 수익 보장이 아닙니다(NFA). {WATERMARK_HANDLE}"
                ),
                "tags": ["바이비트", "알트코인", "TOP4", "퀀트스캐너", "실전복기", BRAND_NAME],
            },
            "ja": {
                "locale": "ja-JP", "yt_code": "ja",
                "title": f"TOP 4 最高値達成 ({syms_pct_int}) · スキャナー検出理由を公開 | {BRAND_NAME}",
                "description": (
                    f"🏆 {BRAND_FULL} — 実績 TOP 4 ハイライト ({date_str})\n"
                    f"{syms_pct_full}\n\n"
                    f"実戦バイビット足リプレイと正確なスキャナー検出理由を動画で公開しています！\n"
                    f"このスキャナー出力は役に立ちましたか？チャンネル登録と通知オンで次のブレイクアウト検出をお見逃しなく。\n\n"
                    + (f"チャプター:\n{ts_lines}\n\n" if ts_lines else "")
                    + "#仮想通貨 #バイビット #アルトコイン #TOP4 #チャート分析 #BCS\n\n"
                    f"本アカウントの検出価格・SL・参考抵抗線(R1–R5)はアルゴリズム出力データであり投資助言や収益保証ではありません(NFA)。{WATERMARK_HANDLE}"
                ),
                "tags": ["仮想通貨", "バイビット", "アルトコイン", "チャート分析", BRAND_NAME],
            },
            "de": {
                "locale": "de-DE", "yt_code": "de",
                "title": f"TOP 4 PEAK ({syms_pct_int}) · Scanner-Gründe enthüllt | {BRAND_NAME}",
                "description": (
                    f"🏆 {BRAND_FULL} — TOP 4 PEAK Showcase ({date_str})\n"
                    f"{syms_pct_full}\n\n"
                    f"Sieh dir das Live-Bybit-Kerzen-Replay und die genauen Scanner-Erkennungsgründe im vollständigen Video an!\n"
                    f"Fandest du diese Scanner-Ausgaben hilfreich? Abonniere und aktiviere die Glocke für den nächsten Scan.\n\n"
                    + (f"Kapitel:\n{ts_lines}\n\n" if ts_lines else "")
                    + "#Krypto #Altcoins #Bybit #Top4 #ChartReplay #BCS\n\n"
                    f"Alle Angaben sind reine Scanner-Datenausgaben und keine Anlageberatung oder Gewinngarantie (NFA). {WATERMARK_HANDLE}"
                ),
                "tags": ["Krypto", "Bybit", "Top4", "Futures", "Scanner", BRAND_NAME],
            },
            "zh_tw": {
                "locale": "zh-TW", "yt_code": "zh-TW",
                "title": f"TOP 4 飆漲高點 ({syms_pct_int}) · 掃描器偵測原因公開 | {BRAND_NAME}",
                "description": (
                    f"🏆 {BRAND_FULL} — 實戰 TOP 4 高點精選 ({date_str})\n"
                    f"{syms_pct_full}\n\n"
                    f"完整觀看 Bybit 即時 K 線回放，影片中將公開精準的掃描器偵測原因！\n"
                    f"這份掃描器輸出對您有幫助嗎？訂閱頻道並開啟小鈴鐺，第一時間追蹤下次突破掃描。\n\n"
                    + (f"章節時間軸：\n{ts_lines}\n\n" if ts_lines else "")
                    + "#加密貨幣 #Bybit #山寨幣 #TOP4 #量化復盤 #BCS\n\n"
                    f"本帳號標示之偵測價、止損與參考目標僅為演算法輸出數據，不構成任何投資建議或收益保證(NFA)。{WATERMARK_HANDLE}"
                ),
                "tags": ["加密貨幣", "Bybit", "山寨幣", "量化復盤", "技術分析", BRAND_NAME],
            },
            "es": {
                "locale": "es-419", "yt_code": "es-419",
                "title": f"TOP 4 Máximos ({syms_pct_int}) · Razones del Escáner | {BRAND_NAME}",
                "description": (
                    f"🏆 {BRAND_FULL} — TOP 4 PEAK ({date_str})\n"
                    f"{syms_pct_full}\n\n"
                    f"¡Mira el replay real de velas de Bybit y las razones exactas de detección del escáner reveladas en el video!\n"
                    f"¿Te resultaron útiles estas salidas del escáner? Suscríbete y activa las notificaciones.\n\n"
                    + (f"Capítulos:\n{ts_lines}\n\n" if ts_lines else "")
                    + "#Cripto #Altcoins #Bybit #Top4 #ChartReplay #BCS\n\n"
                    f"Los niveles mostrados son salidas algorítmicas del escáner únicamente y no constituyen asesoramiento financiero ni garantía de retorno (NFA). {WATERMARK_HANDLE}"
                ),
                "tags": ["Cripto", "Bybit", "Top4", "Altcoins", BRAND_NAME],
            },
            "ar": {
                "locale": "ar-XA", "yt_code": "ar",
                "title": f"أفضل 4 قمم ({syms_pct_int}) · كشف أسباب الرصد | {BRAND_NAME}",
                "description": (
                    f"🏆 {BRAND_FULL} — استعراض أفضل 4 عملات ({date_str})\n"
                    f"{syms_pct_full}\n\n"
                    f"شاهد إعادة عرض شموع بايبت المباشرة مع الكشف عن أسباب الرصد الدقيقة للماسح داخل الفيديو!\n"
                    f"هل كانت مخرجات الماسح مفيدة لك؟ اشترك وفعّل جرس التنبيهات لمتابعة الاختراق القادم.\n\n"
                    + (f"الفصول:\n{ts_lines}\n\n" if ts_lines else "")
                    + "#كريبتو #بايبت #عملات_رقمية #BCS\n\n"
                    f"البيانات المعروضة هي مخرجات خوارزمية للمراجعة فقط وليست نصيحة استثمارية أو ضماناً للأرباح (NFA). {WATERMARK_HANDLE}"
                ),
                "tags": ["كريبتو", "بايبت", "عملات_رقمية", BRAND_NAME],
            },
            "fr": {
                "locale": "fr-FR", "yt_code": "fr",
                "title": f"TOP 4 Sommets ({syms_pct_int}) · Raisons du Scanner | {BRAND_NAME}",
                "description": (
                    f"🏆 {BRAND_FULL} — Sélection TOP 4 PEAK ({date_str})\n"
                    f"{syms_pct_full}\n\n"
                    f"Regardez le replay réel des bougies Bybit et les raisons exactes de détection du scanner révélées dans la vidéo !\n"
                    f"Ces résultats du scanner vous ont-ils été utiles ? Abonnez-vous et activez les notifications.\n\n"
                    + (f"Chapitres:\n{ts_lines}\n\n" if ts_lines else "")
                    + "#Crypto #Altcoins #Bybit #Top4 #BCS\n\n"
                    f"Les niveaux affichés sont uniquement des sorties algorithmiques du scanner et ne constituent pas un conseil financier (NFA). {WATERMARK_HANDLE}"
                ),
                "tags": ["Crypto", "Bybit", "Top4", "Altcoin", BRAND_NAME],
            },
            "ru": {
                "locale": "ru-RU", "yt_code": "ru",
                "title": f"Топ-4 роста ({syms_pct_int}) · Причины сканера | {BRAND_NAME}",
                "description": (
                    f"🏆 {BRAND_FULL} — Разбор Топ-4 монет ({date_str})\n"
                    f"{syms_pct_full}\n\n"
                    f"Смотрите реальный повтор свечей Bybit и точные причины срабатывания сканера, раскрытые в полном видео!\n"
                    f"Были ли полезны эти сигналы сканера? Подпишитесь и включите уведомления.\n\n"
                    + (f"Таймкоды:\n{ts_lines}\n\n" if ts_lines else "")
                    + "#Крипто #Альткоины #Bybit #Топ4 #BCS\n\n"
                    f"Данные являются алгоритмическими результатами сканера и не являются финансовой рекомендацией или гарантией прибыли (NFA). {WATERMARK_HANDLE}"
                ),
                "tags": ["Крипто", "Bybit", "Топ4", "Альткоины", BRAND_NAME],
            },
            "pt_br": {
                "locale": "pt-BR", "yt_code": "pt-BR",
                "title": f"TOP 4 Altas ({syms_pct_int}) · Motivos do Scanner | {BRAND_NAME}",
                "description": (
                    f"🏆 {BRAND_FULL} — Destaques TOP 4 PEAK ({date_str})\n"
                    f"{syms_pct_full}\n\n"
                    f"Assista ao replay real dos candles na Bybit e aos motivos exatos de detecção do scanner revelados no vídeo!\n"
                    f"Essas saídas do scanner foram úteis para você? Inscreva-se e ative as notificações.\n\n"
                    + (f"Capítulos:\n{ts_lines}\n\n" if ts_lines else "")
                    + "#Cripto #Altcoins #Bybit #Top4 #BCS\n\n"
                    f"Os níveis exibidos são apenas saídas algorítmicas do scanner e não constituem recomendação financeira nem garantia de lucro (NFA). {WATERMARK_HANDLE}"
                ),
                "tags": ["Cripto", "Bybit", "Top4", "Altcoins", BRAND_NAME],
            },
            "it": {
                "locale": "it-IT", "yt_code": "it",
                "title": f"TOP 4 Picchi ({syms_pct_int}) · Motivi dello Scanner | {BRAND_NAME}",
                "description": (
                    f"🏆 {BRAND_FULL} — TOP 4 PEAK ({date_str})\n{syms_pct_full}\n\n"
                    f"Guarda il replay reale delle candele Bybit e i motivi esatti di rilevamento dello scanner rivelati nel video!\n"
                    f"Questi output dello scanner ti sono stati utili? Iscriviti e attiva le notifiche.\n\n"
                    + (f"Capitoli:\n{ts_lines}\n\n" if ts_lines else "")
                    + "#Crypto #Altcoin #Bybit #Top4 #BCS\n\n"
                    f"I livelli mostrati sono solo output algoritmici dello scanner e non costituiscono consulenza finanziaria (NFA). {WATERMARK_HANDLE}"
                ),
                "tags": ["Crypto", "Bybit", "Top4", "Altcoin", BRAND_NAME],
            },
            "nl": {
                "locale": "nl-NL", "yt_code": "nl",
                "title": f"TOP 4 Pieken ({syms_pct_int}) · Scannerredenen Onthuld | {BRAND_NAME}",
                "description": (
                    f"🏆 {BRAND_FULL} — TOP 4 PEAK ({date_str})\n{syms_pct_full}\n\n"
                    f"Bekijk de echte Bybit-candlereplay en de exacte detectieredenen van de scanner in de volledige video!\n"
                    f"Vond je deze scanneruitvoer nuttig? Abonneer je en zet meldingen aan.\n\n"
                    + (f"Hoofdstukken:\n{ts_lines}\n\n" if ts_lines else "")
                    + "#Crypto #Altcoin #Bybit #Top4 #BCS\n\n"
                    f"Alle niveaus zijn uitsluitend algoritmische scanneruitvoer en geen financieel advies (NFA). {WATERMARK_HANDLE}"
                ),
                "tags": ["Crypto", "Bybit", "Top4", "Altcoin", BRAND_NAME],
            },
            "pl": {
                "locale": "pl-PL", "yt_code": "pl",
                "title": f"TOP 4 Szczyty ({syms_pct_int}) · Powody Skanera | {BRAND_NAME}",
                "description": (
                    f"🏆 {BRAND_FULL} — TOP 4 PEAK ({date_str})\n{syms_pct_full}\n\n"
                    f"Zobacz powtórkę świec Bybit oraz dokładne powody wykrycia skanera ujawnione w pełnym wideo!\n"
                    f"Czy te wyniki skanera były pomocne? Zasubskrybuj i włącz powiadomienia.\n\n"
                    + (f"Rozdziały:\n{ts_lines}\n\n" if ts_lines else "")
                    + "#Krypto #Altcoin #Bybit #Top4 #BCS\n\n"
                    f"Prezentowane poziomy to wyłącznie dane algorytmiczne skanera, nie porada inwestycyjna (NFA). {WATERMARK_HANDLE}"
                ),
                "tags": ["Krypto", "Bybit", "Top4", "Altcoin", BRAND_NAME],
            },
            "id": {
                "locale": "id-ID", "yt_code": "id",
                "title": f"TOP 4 Puncak ({syms_pct_int}) · Alasan Pemindai | {BRAND_NAME}",
                "description": (
                    f"🏆 {BRAND_FULL} — TOP 4 PEAK ({date_str})\n{syms_pct_full}\n\n"
                    f"Tonton tayangan ulang candle Bybit serta alasan deteksi pemindai yang diungkap dalam video lengkap!\n"
                    f"Apakah hasil pemindai ini bermanfaat? Subscribe dan aktifkan notifikasi.\n\n"
                    + (f"Bab:\n{ts_lines}\n\n" if ts_lines else "")
                    + "#Kripto #Altcoin #Bybit #Top4 #BCS\n\n"
                    f"Level yang ditampilkan hanya keluaran algoritma pemindai dan bukan saran keuangan (NFA). {WATERMARK_HANDLE}"
                ),
                "tags": ["Kripto", "Bybit", "Top4", "Altcoin", BRAND_NAME],
            },
            "hi": {
                "locale": "hi-IN", "yt_code": "hi",
                "title": f"TOP 4 पीक ({syms_pct_int}) · स्कैनर कारण प्रकट | {BRAND_NAME}",
                "description": (
                    f"🏆 {BRAND_FULL} — TOP 4 PEAK ({date_str})\n{syms_pct_full}\n\n"
                    f"पूरे वीडियो में लाइव Bybit कैंडल रीप्ले और स्कैनर के सटीक डिटेक्शन कारण देखें!\n"
                    f"क्या ये स्कैनर आउटपुट उपयोगी लगे? सब्सक्राइब करें और नोटिफिकेशन चालू करें।\n\n"
                    + (f"अध्याय:\n{ts_lines}\n\n" if ts_lines else "")
                    + "#Crypto #Altcoins #Bybit #Top4 #BCS\n\n"
                    f"सभी स्तर केवल एल्गोरिदमिक स्कैनर डेटा आउटपुट हैं और वित्तीय सलाह नहीं हैं (NFA)। {WATERMARK_HANDLE}"
                ),
                "tags": ["Crypto", "Bybit", "Top4", "Altcoins", BRAND_NAME],
            },
            "uk": {
                "locale": "uk-UA", "yt_code": "uk",
                "title": f"ТОП-4 Піки ({syms_pct_int}) · Причини сканера | {BRAND_NAME}",
                "description": (
                    f"🏆 {BRAND_FULL} — ТОП-4 PEAK ({date_str})\n{syms_pct_full}\n\n"
                    f"Дивіться повтор реальних свічок Bybit та точні причини виявлення сканера у повному відео!\n"
                    f"Чи були корисними ці сигнали сканера? Підпишіться та увімкніть сповіщення.\n\n"
                    + (f"Розділи:\n{ts_lines}\n\n" if ts_lines else "")
                    + "#Крипто #Альткоїни #Bybit #Top4 #BCS\n\n"
                    f"Показані рівні є лише алгоритмічними даними сканера і не є фінансовою порадою (NFA). {WATERMARK_HANDLE}"
                ),
                "tags": ["Крипто", "Bybit", "Top4", "Альткоїни", BRAND_NAME],
            },
            "bn": {
                "locale": "bn-BD", "yt_code": "bn",
                "title": f"TOP 4 শীর্ষ ({syms_pct_int}) · স্ক্যানার কারণ প্রকাশ | {BRAND_NAME}",
                "description": (
                    f"🏆 {BRAND_FULL} — TOP 4 PEAK ({date_str})\n{syms_pct_full}\n\n"
                    f"সম্পূর্ণ ভিডিওতে লাইভ Bybit ক্যান্ডেল রিপ্লে এবং স্ক্যানারের সঠিক শনাক্তকরণের কারণগুলো দেখুন!\n"
                    f"এই স্ক্যানার আউটপুট কি সহায়ক ছিল? সাবস্ক্রাইব করুন এবং নোটিফিকেশন চালু করুন।\n\n"
                    + (f"অধ্যায়:\n{ts_lines}\n\n" if ts_lines else "")
                    + "#Crypto #Altcoins #Bybit #Top4 #BCS\n\n"
                    f"প্রদর্শিত স্তরগুলো শুধুমাত্র অ্যালগরিদমিক স্ক্যানার ডেটা আউটপুট এবং আর্থিক পরামর্শ নয় (NFA)। {WATERMARK_HANDLE}"
                ),
                "tags": ["Crypto", "Bybit", "Top4", "Altcoins", BRAND_NAME],
            },
        }
    else:
        top2 = list(report_bundle.get("top2") or [])[:2]
        missed2 = list(report_bundle.get("missed2") or [])[:2]
        t2_int = " | ".join(f"${_base_coin(p.get('base_coin') or p.get('symbol'))} +{to_float(p.get('peak_pct', p.get('max_favorable_pct'))):.0f}%" for p in top2) or "TOP2"
        m2_int = " | ".join(f"${_base_coin(p.get('base_coin') or p.get('symbol'))} {to_float(p.get('sl_pct', p.get('actual_sl_pct'))):.0f}%" for p in missed2) or "SL2"
        t2_full = " | ".join(f"${_base_coin(p.get('base_coin') or p.get('symbol'))} +{to_float(p.get('peak_pct', p.get('max_favorable_pct'))):.1f}%" for p in top2) or "TOP2"
        m2_full = " | ".join(f"${_base_coin(p.get('base_coin') or p.get('symbol'))} {to_float(p.get('sl_pct', p.get('actual_sl_pct'))):.1f}%" for p in missed2) or "SL2"
        all_meta = {
            "en": {
                "locale": "en-US", "yt_code": "en",
                "title": f"Weekly Review ({date_str}): TOP 2 ({t2_int}) & 2 Regret Stops ({m2_int}) | {BRAND_NAME}",
                "description": (
                    f"📊 {BRAND_FULL} — Monday Quantitative Review ({date_str})\n"
                    f"▲ TOP 2 PEAK: {t2_full}\n"
                    f"▼ Regret 2 SL: {m2_full}\n\n"
                    f"Full live candle replay, exact scanner detection reasons, and 24H post-stop path lessons inside!\n"
                    f"Subscribe and turn on notifications for next week's scan.\n\n"
                    + (f"Chapters:\n{ts_lines}\n\n" if ts_lines else "")
                    + f"{YOUTUBE_SOCIAL_LINKS_EN}\n\n"
                    + "#Crypto #WeeklyReview #Bybit #RiskManagement #Altcoins #BCS\n\n"
                    f"{RUMBLE_DISCLAIMER_EN_COPY} (NFA) Follow {WATERMARK_HANDLE}."
                ),
                "tags": ["Crypto", "WeeklyReview", "Bybit", "Postmortem", "RiskManagement", BRAND_NAME],
            },
            "ko": {
                "locale": "ko-KR", "yt_code": "ko",
                "title": f"주간 복기 ({date_str}): TOP 2 ({t2_int}) & 아쉬운 손절 2종 ({m2_int}) | {BRAND_NAME}",
                "description": (
                    f"📊 {BRAND_FULL} — 월요 주간 정량 복기 ({date_str})\n"
                    f"▲ TOP 2 최고점: {t2_full}\n"
                    f"▼ 아쉬운 손절 2종: {m2_full}\n\n"
                    f"실전 캔들 리플레이, 정확한 스캐너 감지 사유 공개, 손절 후 24시간 경로 교훈을 모두 확인하세요!\n"
                    f"구독과 알림 설정으로 다음 주 실시간 스캔을 받아보세요.\n\n"
                    + (f"타임라인:\n{ts_lines}\n\n" if ts_lines else "")
                    + "#주간리포트 #사후부검 #바이비트 #리스크관리 #BCS\n\n"
                    f"본 계정의 감지가격·SL·참고 저항선(R1–R5)은 알고리즘 스캐너 출력 결과이며 투자 권유나 수익 보장이 아닙니다(NFA). {WATERMARK_HANDLE}"
                ),
                "tags": ["주간리포트", "사후부검", "바이비트", "리스크관리", BRAND_NAME],
            },
            "ja": {
                "locale": "ja-JP", "yt_code": "ja",
                "title": f"週間復習 ({date_str}): TOP 2 ({t2_int}) & 惜敗2銘柄 ({m2_int}) | {BRAND_NAME}",
                "description": (
                    f"📊 {BRAND_FULL} — 月曜定量レビュー ({date_str})\n"
                    f"▲ TOP 2 PEAK: {t2_full}\n"
                    f"▼ 惜敗 2 SL: {m2_full}\n\n"
                    f"実戦足リプレイ・正確なスキャナー検出理由・損切り後24時間の推移と教訓をすべて収録！\n"
                    f"チャンネル登録と通知オンで来週のスキャンをお見逃しなく。\n\n"
                    + (f"チャプター:\n{ts_lines}\n\n" if ts_lines else "")
                    + "#週間レビュー #仮想通貨 #バイビット #リスク管理 #BCS\n\n"
                    f"本アカウントの出力はアルゴリズムデータであり投資助言や収益保証ではありません(NFA)。{WATERMARK_HANDLE}"
                ),
                "tags": ["週間レビュー", "仮想通貨", "バイビット", "リスク管理", BRAND_NAME],
            },
            "de": {
                "locale": "de-DE", "yt_code": "de",
                "title": f"Wochenrückblick ({date_str}): TOP 2 ({t2_int}) & 2 Stops ({m2_int}) | {BRAND_NAME}",
                "description": (
                    f"📊 {BRAND_FULL} — Quantitativer Montagsrückblick ({date_str})\n"
                    f"▲ TOP 2 PEAK: {t2_full}\n"
                    f"▼ 2 Stop-Lektionen: {m2_full}\n\n"
                    f"Vollständiges Live-Kerzen-Replay, genaue Scanner-Erkennungsgründe und 24h-Post-Stop-Lektionen!\n"
                    f"Abonniere und aktiviere die Glocke für den Scan der nächsten Woche.\n\n"
                    + (f"Kapitel:\n{ts_lines}\n\n" if ts_lines else "")
                    + "#Wochenrückblick #Krypto #Bybit #Risikomanagement #BCS\n\n"
                    f"Nur algorithmische Scanner-Datenausgaben. Keine Anlageberatung oder Gewinngarantie (NFA). {WATERMARK_HANDLE}"
                ),
                "tags": ["Wochenrückblick", "Krypto", "Bybit", "Risikomanagement", BRAND_NAME],
            },
            "zh_tw": {
                "locale": "zh-TW", "yt_code": "zh-TW",
                "title": f"每週復盤 ({date_str})：TOP 2 ({t2_int}) 與 2 檔止損 ({m2_int}) | {BRAND_NAME}",
                "description": (
                    f"📊 {BRAND_FULL} — 週一量化復盤 ({date_str})\n"
                    f"▲ TOP 2 高點：{t2_full}\n"
                    f"▼ 遺憾止損 2 檔：{m2_full}\n\n"
                    f"完整呈現實戰 K 線回放、掃描器精準偵測原因公開，以及止損後 24 小時走勢教訓！\n"
                    f"訂閱頻道並開啟小鈴鐺，追蹤下週即時掃描。\n\n"
                    + (f"章節時間軸：\n{ts_lines}\n\n" if ts_lines else "")
                    + "#每週復盤 #加密貨幣 #Bybit #風險控管 #山寨幣 #BCS\n\n"
                    f"本帳號資料僅為演算法掃描器輸出結果，不構成任何投資建議或收益保證(NFA)。{WATERMARK_HANDLE}"
                ),
                "tags": ["每週復盤", "加密貨幣", "Bybit", "風險控管", "山寨幣", BRAND_NAME],
            },
            "es": {
                "locale": "es-419", "yt_code": "es-419",
                "title": f"Resumen Semanal ({date_str}): TOP 2 ({t2_int}) y 2 Stops ({m2_int}) | {BRAND_NAME}",
                "description": (
                    f"📊 {BRAND_FULL} — Revisión Cuantitativa del Lunes ({date_str})\n"
                    f"▲ TOP 2 PEAK: {t2_full}\n"
                    f"▼ 2 Stops Lamentados: {m2_full}\n\n"
                    f"¡Replay completo de velas, razones exactas de detección del escáner y lecciones de 24H tras el stop!\n"
                    f"Suscríbete y activa las notificaciones para el escaneo de la próxima semana.\n\n"
                    + (f"Capítulos:\n{ts_lines}\n\n" if ts_lines else "")
                    + "#ResumenSemanal #Cripto #Bybit #Altcoins #BCS\n\n"
                    f"Solo salidas algorítmicas del escáner. No es asesoramiento financiero ni garantía de retorno (NFA). {WATERMARK_HANDLE}"
                ),
                "tags": ["ResumenSemanal", "Cripto", "Bybit", BRAND_NAME],
            },
            "ar": {
                "locale": "ar-XA", "yt_code": "ar",
                "title": f"التقرير الأسبوعي ({date_str}): TOP 2 ({t2_int}) و2 SL ({m2_int}) | {BRAND_NAME}",
                "description": (
                    f"📊 {BRAND_FULL} — المراجعة الكمية الأسبوعية ({date_str})\n"
                    f"▲ أفضل 2: {t2_full}\n"
                    f"▼ درسان لوقف الخسارة: {m2_full}\n\n"
                    f"إعادة عرض كاملة للشموع الحية، وكشف أسباب الرصد الدقيقة للماسح، ودروس مسار 24 ساعة بعد وقف الخسارة!\n"
                    f"اشترك وفعّل التنبيهات لمتابعة المسح الأسبوع القادم.\n\n"
                    + (f"الفصول:\n{ts_lines}\n\n" if ts_lines else "")
                    + "#تقرير_اسبوعي #كريبتو #بايبت #BCS\n\n"
                    f"البيانات المعروضة مخرجات خوارزمية فقط وليست نصيحة استثمارية (NFA). {WATERMARK_HANDLE}"
                ),
                "tags": ["تقرير_اسبوعي", "كريبتو", "بايبت", BRAND_NAME],
            },
            "fr": {
                "locale": "fr-FR", "yt_code": "fr",
                "title": f"Bilan Hebdo ({date_str}) : TOP 2 ({t2_int}) & 2 SL ({m2_int}) | {BRAND_NAME}",
                "description": (
                    f"📊 {BRAND_FULL} — Bilan Quantitatif du Lundi ({date_str})\n"
                    f"▲ TOP 2 PEAK : {t2_full}\n"
                    f"▼ 2 Stops Manqués : {m2_full}\n\n"
                    f"Replay complet des bougies, raisons exactes de détection du scanner et leçons sur 24 heures post-stop !\n"
                    f"Abonnez-vous et activez les notifications pour les scans de la semaine prochaine.\n\n"
                    + (f"Chapitres:\n{ts_lines}\n\n" if ts_lines else "")
                    + "#BilanHebdo #Crypto #Bybit #Altcoins #BCS\n\n"
                    f"Sorties algorithmiques uniquement. Ceci n'est pas un conseil financier (NFA). {WATERMARK_HANDLE}"
                ),
                "tags": ["BilanHebdo", "Crypto", "Bybit", BRAND_NAME],
            },
            "ru": {
                "locale": "ru-RU", "yt_code": "ru",
                "title": f"Обзор недели ({date_str}): Топ-2 ({t2_int}) и 2 SL ({m2_int}) | {BRAND_NAME}",
                "description": (
                    f"📊 {BRAND_FULL} — Количественный обзор недели ({date_str})\n"
                    f"▲ Топ-2 роста: {t2_full}\n"
                    f"▼ 2 разбора SL: {m2_full}\n\n"
                    f"Полный повтор свечей, точные причины срабатывания сканера и уроки 24-часового движения после стопа!\n"
                    f"Подпишитесь и включите уведомления перед сигналами следующей недели.\n\n"
                    + (f"Таймкоды:\n{ts_lines}\n\n" if ts_lines else "")
                    + "#НедельныйОбзор #Крипто #Bybit #Альткоины #BCS\n\n"
                    f"Только алгоритмические данные сканера. Не является финансовой рекомендацией (NFA). {WATERMARK_HANDLE}"
                ),
                "tags": ["НедельныйОбзор", "Крипто", "Bybit", BRAND_NAME],
            },
            "pt_br": {
                "locale": "pt-BR", "yt_code": "pt-BR",
                "title": f"Resumo Semanal ({date_str}): TOP 2 ({t2_int}) e 2 SL ({m2_int}) | {BRAND_NAME}",
                "description": (
                    f"📊 {BRAND_FULL} — Revisão Quantitativa de Segunda ({date_str})\n"
                    f"▲ TOP 2 PEAK: {t2_full}\n"
                    f"▼ 2 Stops Lamentados: {m2_full}\n\n"
                    f"Replay completo de candles, motivos exatos de detecção do scanner e lições da rota de 24H pós-stop!\n"
                    f"Inscreva-se e ative as notificações para o escaneamento da próxima semana.\n\n"
                    + (f"Capítulos:\n{ts_lines}\n\n" if ts_lines else "")
                    + "#ResumoSemanal #Cripto #Bybit #Altcoins #BCS\n\n"
                    f"Apenas saídas algorítmicas do scanner. Não é recomendação financeira (NFA). {WATERMARK_HANDLE}"
                ),
                "tags": ["ResumoSemanal", "Cripto", "Bybit", BRAND_NAME],
            },
            "it": {
                "locale": "it-IT", "yt_code": "it",
                "title": f"Report Settimanale ({date_str}): TOP 2 ({t2_int}) & 2 SL ({m2_int}) | {BRAND_NAME}",
                "description": (
                    f"📊 {BRAND_FULL} — Analisi Quantitativa Settimanale ({date_str})\n"
                    f"▲ TOP 2 PEAK: {t2_full}\n▼ 2 Stop Analizzati: {m2_full}\n\n"
                    f"Replay completo delle candele, motivi esatti dello scanner e lezioni delle 24 ore successive allo stop!\n"
                    f"Iscriviti e attiva le notifiche per gli scan della prossima settimana.\n\n"
                    + (f"Capitoli:\n{ts_lines}\n\n" if ts_lines else "")
                    + "#ReportSettimanale #Crypto #Bybit #Altcoin #BCS\n\n"
                    f"Solo output algoritmici dello scanner. Non è consulenza finanziaria (NFA). {WATERMARK_HANDLE}"
                ),
                "tags": ["ReportSettimanale", "Crypto", "Bybit", BRAND_NAME],
            },
            "nl": {
                "locale": "nl-NL", "yt_code": "nl",
                "title": f"Weekoverzicht ({date_str}): TOP 2 ({t2_int}) & 2 SL ({m2_int}) | {BRAND_NAME}",
                "description": (
                    f"📊 {BRAND_FULL} — Kwantitatief Weekoverzicht ({date_str})\n"
                    f"▲ TOP 2 PEAK: {t2_full}\n▼ 2 Stop-Loss Lessen: {m2_full}\n\n"
                    f"Volledige candlereplay, exacte detectieredenen van de scanner en 24-uurs lessen na stop-loss!\n"
                    f"Abonneer je en zet meldingen aan voor de scans van volgende week.\n\n"
                    + (f"Hoofdstukken:\n{ts_lines}\n\n" if ts_lines else "")
                    + "#Weekoverzicht #Crypto #Bybit #Altcoin #BCS\n\n"
                    f"Uitsluitend algoritmische scanneruitvoer. Geen financieel advies (NFA). {WATERMARK_HANDLE}"
                ),
                "tags": ["Weekoverzicht", "Crypto", "Bybit", BRAND_NAME],
            },
            "pl": {
                "locale": "pl-PL", "yt_code": "pl",
                "title": f"Przegląd Tygodnia ({date_str}): TOP 2 ({t2_int}) i 2 SL ({m2_int}) | {BRAND_NAME}",
                "description": (
                    f"📊 {BRAND_FULL} — Tygodniowy Raport Ilościowy ({date_str})\n"
                    f"▲ TOP 2 PEAK: {t2_full}\n▼ 2 Lekcje SL: {m2_full}\n\n"
                    f"Pełna powtórka świec, dokładne powody wykrycia skanera oraz wnioski z 24H po stop-loss!\n"
                    f"Zasubskrybuj i włącz powiadomienia przed skanami kolejnego tygodnia.\n\n"
                    + (f"Rozdziały:\n{ts_lines}\n\n" if ts_lines else "")
                    + "#PrzegladTygodnia #Krypto #Bybit #Altcoin #BCS\n\n"
                    f"Wyłącznie dane algorytmiczne skanera. Nie jest poradą inwestycyjną (NFA). {WATERMARK_HANDLE}"
                ),
                "tags": ["PrzegladTygodnia", "Krypto", "Bybit", BRAND_NAME],
            },
            "id": {
                "locale": "id-ID", "yt_code": "id",
                "title": f"Ulasan Mingguan ({date_str}): TOP 2 ({t2_int}) & 2 SL ({m2_int}) | {BRAND_NAME}",
                "description": (
                    f"📊 {BRAND_FULL} — Ulasan Kuantitatif Mingguan ({date_str})\n"
                    f"▲ TOP 2 PEAK: {t2_full}\n▼ 2 Pelajaran SL: {m2_full}\n\n"
                    f"Tayangan ulang candle lengkap, alasan deteksi pemindai, dan pelajaran 24 jam pasca-SL!\n"
                    f"Subscribe dan aktifkan notifikasi untuk pemindaian minggu depan.\n\n"
                    + (f"Bab:\n{ts_lines}\n\n" if ts_lines else "")
                    + "#UlasanMingguan #Kripto #Bybit #Altcoin #BCS\n\n"
                    f"Hanya keluaran algoritma pemindai. Bukan saran keuangan (NFA). {WATERMARK_HANDLE}"
                ),
                "tags": ["UlasanMingguan", "Kripto", "Bybit", BRAND_NAME],
            },
            "hi": {
                "locale": "hi-IN", "yt_code": "hi",
                "title": f"साप्ताहिक समीक्षा ({date_str}): TOP 2 ({t2_int}) और 2 SL ({m2_int}) | {BRAND_NAME}",
                "description": (
                    f"📊 {BRAND_FULL} — साप्ताहिक क्वांटिटेटिव समीक्षा ({date_str})\n"
                    f"▲ TOP 2 PEAK: {t2_full}\n▼ 2 SL समीक्षा: {m2_full}\n\n"
                    f"पूर्ण कैंडल रीप्ले, स्कैनर के सटीक डिटेक्शन कारण और स्टॉप के बाद 24H चार्ट सबक देखें!\n"
                    f"अगले सप्ताह के स्कैन के लिए सब्सक्राइब करें और नोटिफिकेशन चालू करें।\n\n"
                    + (f"अध्याय:\n{ts_lines}\n\n" if ts_lines else "")
                    + "#WeeklyReview #Crypto #Bybit #Altcoins #BCS\n\n"
                    f"केवल एल्गोरिदमिक स्कैनर आउटपुट। यह वित्तीय सलाह नहीं है (NFA)। {WATERMARK_HANDLE}"
                ),
                "tags": ["WeeklyReview", "Crypto", "Bybit", BRAND_NAME],
            },
            "uk": {
                "locale": "uk-UA", "yt_code": "uk",
                "title": f"Огляд тижня ({date_str}): ТОП-2 ({t2_int}) та 2 SL ({m2_int}) | {BRAND_NAME}",
                "description": (
                    f"📊 {BRAND_FULL} — Щотижневий кількісний огляд ({date_str})\n"
                    f"▲ ТОП-2 PEAK: {t2_full}\n▼ 2 розбори SL: {m2_full}\n\n"
                    f"Повний повтор свічок, точні причини виявлення сканера та уроки 24-годинного руху після стопу!\n"
                    f"Підпишіться та увімкніть сповіщення для сигналів наступного тижня.\n\n"
                    + (f"Розділи:\n{ts_lines}\n\n" if ts_lines else "")
                    + "#ОглядТижня #Крипто #Bybit #Альткоїни #BCS\n\n"
                    f"Лише алгоритмічні дані сканера. Не є фінансовою порадою (NFA). {WATERMARK_HANDLE}"
                ),
                "tags": ["ОглядТижня", "Крипто", "Bybit", BRAND_NAME],
            },
            "bn": {
                "locale": "bn-BD", "yt_code": "bn",
                "title": f"সাপ্তাহিক পর্যালোচনা ({date_str}): TOP 2 ({t2_int}) ও 2 SL ({m2_int}) | {BRAND_NAME}",
                "description": (
                    f"📊 {BRAND_FULL} — সাপ্তাহিক কোয়ান্ট পর্যালোচনা ({date_str})\n"
                    f"▲ TOP 2 PEAK: {t2_full}\n▼ 2 SL শিক্ষা: {m2_full}\n\n"
                    f"সম্পূর্ণ ক্যান্ডেল রিপ্লে, স্ক্যানারের সঠিক শনাক্তকরণের কারণ এবং SL-পরবর্তী 24H চার্ট বিশ্লেষণ দেখুন!\n"
                    f"আগামী সপ্তাহের স্ক্যানের জন্য সাবস্ক্রাইব করুন এবং নোটিফিকেশন চালু করুন।\n\n"
                    + (f"অধ্যায়:\n{ts_lines}\n\n" if ts_lines else "")
                    + "#WeeklyReview #Crypto #Bybit #Altcoins #BCS\n\n"
                    f"শুধুমাত্র অ্যালগরিদমিক স্ক্যানার ডেটা আউটপুট। আর্থিক পরামর্শ নয় (NFA)। {WATERMARK_HANDLE}"
                ),
                "tags": ["WeeklyReview", "Crypto", "Bybit", BRAND_NAME],
            },
        }

    selected = {}
    for lang_key in langs:
        norm_k = yt_bcp47_to_internal_key(lang_key)
        blk = dict(all_meta.get(norm_k) or all_meta.get(lang_key) or all_meta["en"])
        blk["title"] = clamp_upload_title(
            str(blk["title"]).replace("Bybit", "Crypto").replace("バイビット", "仮想通貨"),
            UPLOAD_TITLE_MAX_LEN,
        )
        desc_c = (
            str(blk["description"])
            .replace("#Bybit", "#Crypto")
            .replace("#バイビット", "#仮想通貨")
            .replace("#بايبت", "#كريبتو")
            .replace("Bybit", "Crypto")
            .replace("バイビット", "仮想通貨")
            .replace("بايبت", "كريبتو")
        )
        if FREE_TELEGRAM_URL not in desc_c:
            desc_c = f"{desc_c}\n\n{YOUTUBE_SOCIAL_LINKS_EN}"
        blk["description"] = desc_c
        blk["tags"] = [
            str(t).replace("Bybit", "Crypto").replace("バイビット", "仮想通貨").replace("بايبت", "كريبتو")
            for t in (blk.get("tags") or [])
            if str(t).strip()
        ]
        assert_zero_tip_text(blk["title"])
        assert_zero_tip_text(blk["description"])
        if norm_k == "zh_tw" and contains_simplified_cn(blk["title"] + blk["description"]):
            raise ValueError("Simplified Chinese character detected in zh_tw report metadata")
        selected[lang_key] = blk
    return selected


def build_youtube_meta_i18n_json_payload(
    *,
    upload_key,
    symbol,
    video_path,
    thumbnail_path,
    meta_by_lang,
    subtitle_paths_by_lang=None,
    locale_mode=None,
    category_id="27",
    upload_category="capture",
    is_shorts=False,
):
    """YouTube Data API v3 무인 업로드용 구조화 JSON 스키마 생성 (UTF-8 무-BOM · 한국어 이중 차단)."""
    mode_eff = str(locale_mode if locale_mode is not None else os.getenv("YT_LOCALE_MODE", "growth") or "growth").strip().lower()
    mode_eff = "revenue" if mode_eff == "revenue" else "growth"
    active_bcp47 = get_active_yt_localization_locales(mode_eff)

    src_map = dict(meta_by_lang or {})
    en_blk = dict(src_map.get("en") or {})
    default_meta = {
        "title": clamp_upload_title(str(en_blk.get("title") or f"{symbol} Live Scan | {BRAND_NAME}"), UPLOAD_TITLE_MAX_LEN),
        "description": str(en_blk.get("description") or f"{RUMBLE_DISCLAIMER_EN_COPY} (NFA)"),
        "tags": list(en_blk.get("tags") or ["crypto", "technical analysis", "chart scanner"]),
    }

    localizations = {}
    for bcp in active_bcp47:
        if is_blocked_yt_locale(bcp):
            continue
        ikey = yt_bcp47_to_internal_key(bcp)
        blk = src_map.get(bcp) or src_map.get(ikey)
        if not isinstance(blk, dict):
            continue
        t_val = clamp_upload_title(str(blk.get("title") or ""), UPLOAD_TITLE_MAX_LEN)
        d_val = str(blk.get("description") or "")
        if not t_val:
            continue
        assert_zero_tip_text(t_val)
        assert_zero_tip_text(d_val)
        localizations[bcp] = {"title": t_val, "description": d_val}

    sub_src = dict(subtitle_paths_by_lang or {})
    subtitles = {}
    for bcp in YT_SUBTITLE_LOCALES:
        if is_blocked_yt_locale(bcp):
            continue
        ikey = yt_bcp47_to_internal_key(bcp)
        sp = sub_src.get(bcp) or sub_src.get(ikey)
        if sp:
            subtitles[bcp] = str(sp)

    return {
        "upload_key": str(upload_key or "").strip(),
        "upload_category": str(upload_category or "capture").strip().lower(),
        "is_shorts": bool(is_shorts),
        "symbol": str(symbol or "BCS").upper().strip(),
        "video_path": str(video_path or ""),
        "thumbnail_path": str(thumbnail_path or ""),
        "default_language": YT_DEFAULT_LANGUAGE,
        "default_audio_language": YT_DEFAULT_AUDIO_LANGUAGE,
        "category_id": str(category_id or "27"),
        "locale_mode": mode_eff,
        "default_meta": default_meta,
        "localizations": localizations,
        "subtitles": subtitles,
    }


_PACK_MULTIPLIER_PREFIX_RE = re.compile(r"^(?:1000000|100000|10000|1000|100|10|1M)(?=[A-Z])")


def _strip_ticker_multiplier_prefix(base_coin):
    b = str(base_coin or "").upper().strip()
    if not b:
        return b
    stripped = _PACK_MULTIPLIER_PREFIX_RE.sub("", b)
    return stripped if stripped else b


def _format_capture_pack_title(bases, title_suffix, max_len=UPLOAD_TITLE_MAX_LEN):
    """
    합본(2~6종목) YouTube 제목 100자 이내 안전 조립기:
    1) 원형 티커 전체("$A · $B · ..." + suffix)가 100자 이하이면 원형 100% 유지
    2) 100자 초과 시 1000/10000/1000000/1M 등 숫자 배수 접두어 생략("$1000PEPE" -> "$PEPE") 후 재조합
    3) 그래도 100자 초과 시 suffix("(6-Coin Pack) | B.C.S")를 온전히 보존하면서 앞 k개 티커 + "+N" 축약
    """
    raw_list = [str(b or "").upper().strip() for b in (bases or []) if str(b or "").strip()]
    if not raw_list:
        return clamp_upload_title(f"{BRAND_NAME} Live Detections", max_len)
    sfx = str(title_suffix or "")
    cand1 = f"{' · '.join(f'${b}' for b in raw_list)}{sfx}"
    if len(cand1) <= max_len:
        return cand1

    compact_list = [_strip_ticker_multiplier_prefix(b) for b in raw_list]
    cand2 = f"{' · '.join(f'${b}' for b in compact_list)}{sfx}"
    if len(cand2) <= max_len:
        return cand2

    for k in range(len(compact_list) - 1, 0, -1):
        rem = len(compact_list) - k
        head = " · ".join(f"${b}" for b in compact_list[:k]) + f" +{rem}"
        cand3 = f"{head}{sfx}"
        if len(cand3) <= max_len:
            return cand3

    return clamp_upload_title(f"${compact_list[0]} +{max(1, len(compact_list) - 1)}{sfx}", max_len)


def build_capture_pack_youtube_meta_dict(pack_items, pack_chapters, langs=None, window_label=""):
    """
    6시간 마감 합본(1~6종목) YouTube 다국어 제목·설명 빌더 (14개국 growth / 9개국 revenue · 한국어 차단).
    - 1종목: 기존 단편 포착 제목·설명 포맷 100% 유지
    - 2~6종목: 앞부분에 티커 노출 ($RUNE · $SOL · ... Live Detections (N-Coin Pack) | B.C.S)
      (100자 초과 시 1000 등 숫자 접두어 우선 생략 + 필요 시 "+N" 안전 축약으로 뒤쪽 Pack 라벨 보존)
      + 실제 구간 누적 챕터 타임스탬프(00:00 $RUNE, 02:23 $SOL ...) 전 언어 공통 삽입.
    """
    items = list(pack_items or [])
    if not items:
        return {}
    req_langs = list(langs) if langs else ["en"] + list(get_active_yt_localization_locales())
    if len(items) == 1:
        single_rec = dict(items[0])
        if pack_chapters:
            single_rec["chapters"] = list(pack_chapters)
        return build_signal_youtube_meta_dict(single_rec, langs=req_langs)

    n = len(items)
    bases = [_base_coin(it.get("base_coin") or it.get("symbol")) for it in items]
    tickers_hash = " ".join(f"#{b}" for b in bases[:6])
    ch_lines = "\n".join(
        f"{_fmt_timestamp(c.get('t', 0))} {str(c.get('label', '') or c.get('label_en', '')).strip()}"
        for c in (pack_chapters or [])
    )
    summary_lines = []
    for it, b in zip(items, bases):
        sym = str(it.get("symbol") or f"{b}USDT").upper()
        el = _fmt_price_local(to_float(it.get("entry_low"), to_float(it.get("price"), 0.0)))
        eh = _fmt_price_local(to_float(it.get("entry_high"), to_float(it.get("price"), 0.0)))
        tps = list(it.get("display_tps") or [])
        tp5_pct = to_float(tps[4].get("pct"), 0.0) if len(tps) >= 5 else 0.0
        tp5_s = f" | R5 +{tp5_pct:.1f}%" if tp5_pct > 0 else ""
        summary_lines.append(f"- ${b} ({sym}): {el} ~ {eh} USDT{tp5_s}")
    summary_block = "\n".join(summary_lines)
    win_tag = f" [{window_label}]" if window_label else ""

    # 각 언어별 핵심 문구 (티커·수치·타임스탬프·@BCS_scanner 원형 보존, 팁 0%, NFA 필수)
    # 튜플 첫 번째 항목은 티커 뒤에 붙는 제목 suffix (100자 초과 시 _format_capture_pack_title로 숫자 생략·축약 처리)
    locale_copy = {
        "en": (
            f" 12h+ Delayed Highlights ({n}-Coin Pack) | {BRAND_NAME}",
            f"🔺 {BRAND_FULL} ({BRAND_NAME}) — {n}-Coin 12h+ Delayed Pack (Selected Highlights){win_tag}",
            "12h+ delayed archive — selected Short-Term highlights only! Watch each coin's detection zone, invalidation level, and R1–R5 resistance map inside. Full real-time feed, Swing/HTF & Live Dashboard are Members-Only.",
            "Chapters",
            f"{tickers_hash} #Crypto #Altcoins #CryptoScanner #BCS",
            f"12h+ delayed selected highlights only. Scanner data output simulation — Not financial advice (NFA). Follow {WATERMARK_HANDLE}.",
            bases + ["Crypto", "Altcoins", "CryptoScanner", BRAND_NAME],
        ),
        "es": (
            f" Resumen 12h+ ({n} Monedas) | {BRAND_NAME}",
            f"🔺 {BRAND_FULL} ({BRAND_NAME}) — Pack de {n} Destacados (12h+){win_tag}",
            "¡Consulta en este video la zona de detección, SL y mapa R1–R5 de cada moneda seleccionada!",
            "Capítulos",
            f"{tickers_hash} #Cripto #Altcoins #Crypto #AnalisisTecnico #BCS",
            f"Solo simulación de datos algorítmicos del escáner. No es asesoramiento financiero (NFA). {WATERMARK_HANDLE}",
            bases + ["Cripto", "Crypto", "Altcoins", BRAND_NAME],
        ),
        "pt_br": (
            f" Destaques 12h+ ({n} Moedas) | {BRAND_NAME}",
            f"🔺 {BRAND_FULL} ({BRAND_NAME}) — Pack de {n} Destaques (12h+){win_tag}",
            "Confira neste vídeo a zona de detecção, SL e mapa R1–R5 de cada ativo selecionado!",
            "Capítulos",
            f"{tickers_hash} #Cripto #Altcoins #Crypto #AnaliseTecnica #BCS",
            f"Apenas simulação de dados algorítmicos do scanner. Não é recomendação financeira (NFA). {WATERMARK_HANDLE}",
            bases + ["Cripto", "Crypto", "Altcoins", BRAND_NAME],
        ),
        "ja": (
            f" 12時間遅延ピックアップ ({n}銘柄) | {BRAND_NAME}",
            f"🔺 {BRAND_FULL} ({BRAND_NAME}) — {n}銘柄 12時間遅延ハイライト{win_tag}",
            "厳選銘柄の検出価格帯・無効化ライン(SL)・R1〜R5レジスタンスマップを動画本編でご確認ください！",
            "チャプター",
            f"{tickers_hash} #仮想通貨 #アルトコイン #チャート分析 #BCS",
            f"スキャナーのアルゴリズム出力データであり、投資助言や収益保証ではありません(NFA)。{WATERMARK_HANDLE}",
            bases + ["仮想通貨", "アルトコイン", BRAND_NAME],
        ),
        "de": (
            f" 12h+ Scanner-Highlights ({n}-Coin-Paket) | {BRAND_NAME}",
            f"🔺 {BRAND_FULL} ({BRAND_NAME}) — {n}-Coin 12h+ Scanner-Highlights{win_tag}",
            "Sieh dir für jeden ausgewählten Coin die Erkennungszone, SL und die R1–R5-Referenzkarte im Video an!",
            "Kapitel",
            f"{tickers_hash} #Krypto #Altcoins #Crypto #Chartanalyse #BCS",
            f"Nur algorithmische Scanner-Datenausgabe. Keine Anlageberatung (NFA). {WATERMARK_HANDLE}",
            bases + ["Krypto", "Crypto", "Altcoins", BRAND_NAME],
        ),
        "fr": (
            f" Sélection 12h+ (Pack {n} Cryptos) | {BRAND_NAME}",
            f"🔺 {BRAND_FULL} ({BRAND_NAME}) — Pack de {n} Cryptos Sélectionnées (12h+){win_tag}",
            "Découvrez dans cette vidéo la zone de détection, le SL et la carte R1–R5 de chaque crypto sélectionnée !",
            "Chapitres",
            f"{tickers_hash} #Crypto #Altcoins #AnalyseTechnique #BCS",
            f"Sorties algorithmiques du scanner uniquement. Ceci n'est pas un conseil financier (NFA). {WATERMARK_HANDLE}",
            bases + ["Crypto", "Altcoins", BRAND_NAME],
        ),
        "it": (
            f" Selezione 12h+ (Pack {n} Coin) | {BRAND_NAME}",
            f"🔺 {BRAND_FULL} ({BRAND_NAME}) — Pack 12h+ da {n} Coin Selezionate{win_tag}",
            "Guarda nel video la zona di rilevamento, lo SL e la mappa R1–R5 per ciascun asset selezionato!",
            "Capitoli",
            f"{tickers_hash} #Crypto #Altcoin #AnalisiTecnica #BCS",
            f"Solo simulazione dati algoritmici dello scanner. Non è consulenza finanziaria (NFA). {WATERMARK_HANDLE}",
            bases + ["Crypto", "Altcoin", BRAND_NAME],
        ),
        "nl": (
            f" 12h+ Hoogtepunten ({n}-Coin Pakket) | {BRAND_NAME}",
            f"🔺 {BRAND_FULL} ({BRAND_NAME}) — {n}-Coin 12h+ Scanner-Selectie{win_tag}",
            "Bekijk in deze video de detectiezone, SL en het R1–R5-overzicht voor elke geselecteerde coin!",
            "Hoofdstukken",
            f"{tickers_hash} #Crypto #Altcoins #TechnischeAnalyse #BCS",
            f"Uitsluitend algoritmische scannerdata. Geen financieel advies (NFA). {WATERMARK_HANDLE}",
            bases + ["Crypto", "Altcoins", BRAND_NAME],
        ),
        "pl": (
            f" Wybrane 12h+ (Pakiet {n} Monet) | {BRAND_NAME}",
            f"🔺 {BRAND_FULL} ({BRAND_NAME}) — Pakiet {n} Wybranych Monet (12h+){win_tag}",
            "Sprawdź w materiale strefę wykrycia, SL oraz mapę poziomów R1–R5 dla każdej wybranej monety!",
            "Rozdziały",
            f"{tickers_hash} #Krypto #Altcoins #AnalizaTechniczna #BCS",
            f"Wyłącznie algorytmiczne dane skanera. Nie jest poradą inwestycyjną (NFA). {WATERMARK_HANDLE}",
            bases + ["Krypto", "Altcoins", BRAND_NAME],
        ),
        "ar": (
            f" مختارات 12h+ (باقة {n} عملات) | {BRAND_NAME}",
            f"🔺 {BRAND_FULL} ({BRAND_NAME}) — باقة مختارات 12h+ لـ {n} عملات{win_tag}",
            "شاهد داخل الفيديو منطقة الرصد ووقف الخسارة وخريطة مستويات R1–R5 لكل عملة مختارة!",
            "الفصول",
            f"{tickers_hash} #كريبتو #عملات_رقمية #تحليل_فني #BCS",
            f"بيانات خوارزمية للمحاكاة فقط وليست نصيحة استثمارية (NFA). {WATERMARK_HANDLE}",
            bases + ["كريبتو", "عملات_رقمية", BRAND_NAME],
        ),
        "id": (
            f" Pilihan 12h+ (Paket {n} Koin) | {BRAND_NAME}",
            f"🔺 {BRAND_FULL} ({BRAND_NAME}) — Paket Pilihan 12h+ {n} Koin{win_tag}",
            "Lihat zona deteksi, SL, dan peta referensi R1–R5 untuk setiap koin pilihan di dalam video!",
            "Bab",
            f"{tickers_hash} #Kripto #Altcoin #AnalisisTeknikal #BCS",
            f"Hanya simulasi data algoritma pemindai. Bukan saran keuangan (NFA). {WATERMARK_HANDLE}",
            bases + ["Kripto", "Altcoin", BRAND_NAME],
        ),
        "hi": (
            f" 12h+ चयनित हाइलाइट्स ({n}-कॉइन पैक) | {BRAND_NAME}",
            f"🔺 {BRAND_FULL} ({BRAND_NAME}) — {n}-कॉइन 12h+ चयनित स्कैनर पैक{win_tag}",
            "इस वीडियो में प्रत्येक चयनित कॉइन का डिटेक्शन ज़ोन, SL और R1–R5 रेफरेंस मैप देखें!",
            "अध्याय",
            f"{tickers_hash} #Crypto #Altcoins #ChartAnalysis #BCS",
            f"केवल एल्गोरिदमिक स्कैनर डेटा सिमुलेशन। यह वित्तीय सलाह नहीं है (NFA)। {WATERMARK_HANDLE}",
            bases + ["Crypto", "Altcoins", BRAND_NAME],
        ),
        "ru": (
            f" Подборка 12h+ (Пакет {n} монет) | {BRAND_NAME}",
            f"🔺 {BRAND_FULL} ({BRAND_NAME}) — Подборка из {n} монет (задержка 12h+){win_tag}",
            "Смотрите в видео зону обнаружения, уровень SL и карту ориентиров R1–R5 по каждой выбранной монете!",
            "Таймкоды",
            f"{tickers_hash} #Крипто #Альткоины #Теханализ #BCS",
            f"Только алгоритмические данные сканера. Не является финансовой рекомендацией (NFA). {WATERMARK_HANDLE}",
            bases + ["Крипто", "Альткоины", BRAND_NAME],
        ),
        "uk": (
            f" Добірка 12h+ (Пакет {n} монет) | {BRAND_NAME}",
            f"🔺 {BRAND_FULL} ({BRAND_NAME}) — Добірка з {n} монет (затримка 12h+){win_tag}",
            "Дивіться у відео зону виявлення, рівень SL та карту орієнтирів R1–R5 для кожної вибраної монети!",
            "Розділи",
            f"{tickers_hash} #Крипто #Альткоїни #Теханаліз #BCS",
            f"Лише алгоритмічні дані сканера. Не є фінансовою порадою (NFA). {WATERMARK_HANDLE}",
            bases + ["Крипто", "Альткоїни", BRAND_NAME],
        ),
        "bn": (
            f" 12h+ নির্বাচিত হাইলাইট ({n}-কয়েন প্যাক) | {BRAND_NAME}",
            f"🔺 {BRAND_FULL} ({BRAND_NAME}) — {n}-কয়েন 12h+ নির্বাচিত স্ক্যানার প্যাক{win_tag}",
            "এই ভিডিওতে প্রতিটি নির্বাচিত কয়েনের ডিটেকশন জোন, SL এবং R1–R5 রেফারেন্স ম্যাপ দেখুন!",
            "অধ্যায়",
            f"{tickers_hash} #Crypto #Altcoins #ChartAnalysis #BCS",
            f"শুধুমাত্র অ্যালগরিদমিক স্ক্যানার ডেটা সিমুলেশন। আর্থিক পরামর্শ নয় (NFA)। {WATERMARK_HANDLE}",
            bases + ["Crypto", "Altcoins", BRAND_NAME],
        ),
    }

    selected = {}
    for raw_l in req_langs:
        if is_blocked_yt_locale(raw_l):
            continue
        ikey = yt_bcp47_to_internal_key(raw_l)
        if is_blocked_yt_locale(ikey):
            continue
        t_sfx, hdr, cta, ch_hdr, htags, disc, tags = locale_copy.get(ikey) or locale_copy["en"]
        t_tpl = sanitize_resistance_copy(_format_capture_pack_title(bases, t_sfx, max_len=UPLOAD_TITLE_MAX_LEN))
        ch_blk = f"{ch_hdr}:\n{ch_lines}\n\n" if ch_lines else ""
        delayed_note = (
            ""
            if ikey == "en"
            else "⏱️ 12h+ Delayed Archive · Selected Highlights Only (Full real-time feed, Swing/HTF & Live Dashboard are Members-Only).\n\n"
        )
        desc = sanitize_resistance_copy(
            f"{hdr}\n\n{summary_block}\n\n{cta}\n\n{delayed_note}{ch_blk}{YOUTUBE_SOCIAL_LINKS_EN}\n\n{htags}\n\n{disc}"
        )
        assert_zero_tip_text(t_tpl)
        assert_zero_tip_text(desc)
        selected[raw_l] = {
            "yt_code": normalize_yt_bcp47_code(raw_l),
            "title": t_tpl,
            "description": desc,
            "tags": tags,
        }
    return selected


def _clean_shorts_meta_text(text, *, ensure_shorts_tag=False):
    """Enforce zero TP, zero SL, zero Bybit-only wording on YouTube Shorts metadata."""
    s = sanitize_resistance_copy(str(text or ""))
    s = re.sub(r"\bRegret\s*2\s*SL\b", "2 Invalidation Reviews", s, flags=re.IGNORECASE)
    s = re.sub(r"\b2\s*Regret\s*SL\b", "2 Invalidations", s, flags=re.IGNORECASE)
    s = re.sub(r"\bSL\b", "Invalidation", s)
    s = (
        s.replace("#Bybit", "#Crypto")
        .replace("#バイビット", "#仮想通貨")
        .replace("#بايبت", "#كريبتو")
        .replace("Bybit", "Crypto")
        .replace("バイビット", "仮想通貨")
        .replace("بايبت", "كريبتو")
    )
    if ensure_shorts_tag and "#shorts" not in s.lower():
        if "\n#" in s:
            head, tail = s.split("\n#", 1)
            s = f"{head}\n#Shorts #{tail}"
        else:
            s = f"{s.rstrip()}\n\n#Shorts"
    return s


def build_shorts_capture_youtube_meta_dict(item_doc, langs=None):
    """
    Build 1-coin 12h-delayed 2K YouTube Shorts metadata (EN + 14 active localizations).
    - Strictly includes #Shorts, 12h Delayed, #Crypto (zero #Bybit), ZERO TP/SL/Hangul/tips.
    - Includes Telegram Free Review Channel + Free trial event line across all languages.
    """
    base = _base_coin(item_doc.get("base_coin") or item_doc.get("ticker") or item_doc.get("symbol"))
    symbol = str(item_doc.get("symbol") or f"{base}USDT").upper()
    price = to_float(item_doc.get("entry_price") or item_doc.get("ref_price") or item_doc.get("price"), 1.0)
    ref_s = _fmt_price_local(price)
    raw_lvs = list(item_doc.get("levels") or item_doc.get("display_tps") or [])
    r5_pct = to_float(raw_lvs[4].get("pct"), 0.0) if len(raw_lvs) >= 5 and isinstance(raw_lvs[4], dict) else 0.0
    r5_px_s = (
        str(raw_lvs[4].get("price_str") or _fmt_price_local(to_float(raw_lvs[4].get("price"), price)))
        if len(raw_lvs) >= 5 and isinstance(raw_lvs[4], dict)
        else _fmt_price_local(price)
    )
    req_langs = list(langs) if langs else ["en"] + list(get_active_yt_localization_locales())
    # Reuse 14-lang capture structure then adapt cleanly for 1-coin 12h-delayed Shorts
    base_meta = build_signal_youtube_meta_dict(
        {
            "symbol": symbol,
            "base_coin": base,
            "price": price,
            "entry_low": price,
            "entry_high": price,
            "display_tps": raw_lvs if len(raw_lvs) >= 5 else [
                {"pct": 0.0, "price_str": ref_s},
                {"pct": 0.0, "price_str": ref_s},
                {"pct": 0.0, "price_str": ref_s},
                {"pct": 0.0, "price_str": ref_s},
                {"pct": r5_pct, "price_str": r5_px_s},
            ],
            "chapters": [],
        },
        langs=req_langs,
    )
    out = {}
    for lc, blk in base_meta.items():
        if is_blocked_yt_locale(lc):
            continue
        ikey = yt_bcp47_to_internal_key(lc)
        if ikey == "en":
            r5_part = f" · R5 +{r5_pct:.1f}%" if r5_pct > 0 else ""
            title = clamp_upload_title(
                f"${base} ({symbol}) 12h Delayed Scan{r5_part} #Shorts | {BRAND_NAME}",
                UPLOAD_TITLE_MAX_LEN,
            )
            desc = (
                f"🔺 {BRAND_FULL} ({BRAND_NAME}) — 12h Delayed Scanner Release\n\n"
                f"${base} ({symbol})\n"
                f"- Scan Reference: {ref_s} USDT (12h delayed)\n"
                + (f"- Extended Reference (R5): +{r5_pct:.1f}% ({r5_px_s})\n" if r5_pct > 0 else "")
                + "\nWatch the full R1–R5 resistance map inside this Short!\n\n"
                f"{YOUTUBE_SOCIAL_LINKS_EN}\n\n"
                f"#{base} #Shorts #Crypto #Altcoin #CryptoScanner #ChartAnalysis #BCS\n\n"
                f"{_clean_shorts_meta_text(RUMBLE_DISCLAIMER_EN_COPY)} (NFA) Follow {WATERMARK_HANDLE}."
            )
            tags = [base, symbol, "Shorts", "Crypto", "Altcoin", "CryptoScanner", BRAND_NAME]
        else:
            raw_t = _clean_shorts_meta_text(blk.get("title", "")).replace("Live Detection", "12h Delayed Scan")
            if "#shorts" not in raw_t.lower() and len(raw_t) + 8 <= UPLOAD_TITLE_MAX_LEN:
                raw_t = raw_t.replace(f" | {BRAND_NAME}", f" #Shorts | {BRAND_NAME}") if f" | {BRAND_NAME}" in raw_t else f"{raw_t} #Shorts"
            title = clamp_upload_title(raw_t, UPLOAD_TITLE_MAX_LEN)
            desc = _clean_shorts_meta_text(blk.get("description", ""), ensure_shorts_tag=True)
            if "12h" not in desc.lower():
                desc = f"⏱️ 12h Delayed Scanner Release\n\n{desc}"
            if FREE_TELEGRAM_URL not in desc:
                desc = f"{desc}\n\n{YOUTUBE_SOCIAL_LINKS_EN}"
            tags = [
                _clean_shorts_meta_text(str(t))
                for t in (blk.get("tags") or [])
                if str(t).strip()
            ]
            if "Shorts" not in tags:
                tags.append("Shorts")
        assert_zero_tip_text(title)
        assert_zero_tip_text(desc)
        out[lc] = {
            "yt_code": normalize_yt_bcp47_code(lc),
            "title": title,
            "description": desc,
            "tags": tags,
        }
    return out


def prepare_report_shorts_youtube_meta(report_bundle, mode="top4", langs=None):
    """Build 14-lang YouTube Shorts metadata for Stage 2 (TOP 4) and Stage 3 (Weekly TOP 2 + 2 Invalidation)."""
    req_langs = list(langs) if langs else ["en"] + list(get_active_yt_localization_locales())
    raw = build_report_youtube_meta_dict(report_bundle, mode=mode, langs=req_langs)
    out = {}
    for lc, blk in raw.items():
        if is_blocked_yt_locale(lc):
            continue
        t_clean = _clean_shorts_meta_text(blk.get("title", ""))
        if "#shorts" not in t_clean.lower() and len(t_clean) + 8 <= UPLOAD_TITLE_MAX_LEN:
            t_clean = t_clean.replace(f" | {BRAND_NAME}", f" #Shorts | {BRAND_NAME}") if f" | {BRAND_NAME}" in t_clean else f"{t_clean} #Shorts"
        t_clean = clamp_upload_title(t_clean, UPLOAD_TITLE_MAX_LEN)
        d_clean = _clean_shorts_meta_text(blk.get("description", ""), ensure_shorts_tag=True)
        if FREE_TELEGRAM_URL not in d_clean:
            d_clean = f"{d_clean}\n\n{YOUTUBE_SOCIAL_LINKS_EN}"
        tags = [
            _clean_shorts_meta_text(str(t))
            for t in (blk.get("tags") or [])
            if str(t).strip()
        ]
        if "Shorts" not in tags:
            tags.append("Shorts")
        assert_zero_tip_text(t_clean)
        assert_zero_tip_text(d_clean)
        out[lc] = {
            **blk,
            "title": t_clean,
            "description": d_clean,
            "tags": tags,
        }
    return out


def write_youtube_meta_i18n_json(payload, out_path):
    """UTF-8 (BOM 없음, ensure_ascii=False)로 youtube_meta_i18n.json 저장."""
    parent = os.path.dirname(os.path.abspath(out_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(out_path, "w", encoding="utf-8", newline="\n") as jf:
        json.dump(payload, jf, ensure_ascii=False, indent=2)
        jf.write("\n")
    return out_path
