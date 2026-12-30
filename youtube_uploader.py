"""
YouTube Data API v3 무인 업로드 파이프라인 (Fail-Safe · 한국어 전면 차단 · PT 할당량 가드).

핵심 원칙:
1. 한국어(ko, ko-KR, ko_KR) 화이트리스트 + 블랙리스트 이중 강제 차단.
2. YT_AUTO_UPLOAD_ENABLED != 'true' 또는 시크릿 3종 누락 시 API 미호출 및 안전한 비활성 반환.
3. Pacific Time(America/Los_Angeles) 자정 기준 일일 편수(기본 7편) · 공용 풀(기본 9,200유닛) 가드.
4. upload_key 기반 중복 업로드 방지(Idempotency, 최근 200건 보존).
5. 4단계 업로드:
   - Step 1: videos.insert (part="snippet,status,localizations", 실패 시 videos.update 폴백)
   - Step 2: thumbnails.set (+50유닛, 403 시 경고만 기록하고 영상 유지)
   - Step 3: captions.insert (핵심 3개국 es/pt-BR/ja만 등록, 각 +400유닛, sync 미전달)
   - Step 4: 텔레그램 결과 보고(영상 URL + /translations 검토 링크 + PT 할당량) + 임시 파일 정리
6. 팁/후원 문구 0% 원칙 유지, 로그·에러·상태 JSON 내 시크릿/토큰 마스킹 보장.
"""

from __future__ import annotations

import json
import os
import re
import socket
import time
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import config as cfg
import notifier
from copy_master import (
    YT_BLOCKED_LOCALES,
    YT_DEFAULT_AUDIO_LANGUAGE,
    YT_DEFAULT_LANGUAGE,
    YT_LOCALIZATION_LOCALES_GROWTH,
    YT_LOCALIZATION_LOCALES_REVENUE,
    YT_SUBTITLE_LOCALES,
    assert_zero_tip_text,
    clamp_upload_title,
    get_active_yt_localization_locales,
    is_blocked_yt_locale,
    normalize_yt_bcp47_code,
)

YT_OAUTH_TOKEN_URI = "https://oauth2.googleapis.com/token"
YT_OAUTH_SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.force-ssl",
]

YT_QUOTA_STATE_FILE = os.path.join("state", "yt_quota_state.json")
YT_PACIFIC_TZ = ZoneInfo("America/Los_Angeles")
YT_MAX_UPLOADED_KEYS = 200
YT_CHUNK_SIZE_BYTES = 8 * 1024 * 1024  # 8MB resumable chunk

YT_GENERAL_DAILY_POOL = 10000
YT_UNIT_THUMBNAIL_SET = 50
YT_UNIT_VIDEO_UPDATE = 50
YT_UNIT_CAPTION_INSERT = 400
YT_PRECHECK_RESERVE_UNITS = 1300  # 50(thumb) + 50(update fallback) + 1200(3 captions)

NFA_DISCLAIMER_FALLBACK_EN = "Scanner data output simulation only. Not financial advice (NFA)."

_TRANSIENT_HTTP_STATUSES = {500, 502, 503, 504}
_FATAL_QUOTA_REASONS = {"quotaexceeded", "uploadlimitexceeded", "dailylimitexceeded"}


def is_yt_auto_upload_enabled() -> bool:
    """YT_AUTO_UPLOAD_ENABLED == 'true' 여부."""
    return str(os.getenv("YT_AUTO_UPLOAD_ENABLED", "false") or "").strip().lower() == "true"


def is_multilang_dub_audio_enabled() -> bool:
    """GENERATE_MULTILANG_DUB_AUDIO == 'true' 여부 (기본값 false: 유튜브 자동 더빙 활용)."""
    return str(os.getenv("GENERATE_MULTILANG_DUB_AUDIO", "false") or "").strip().lower() == "true"


def get_yt_privacy_status() -> str:
    raw = str(os.getenv("YT_PRIVACY_STATUS", "private") or "private").strip().lower()
    return raw if raw in {"public", "unlisted", "private"} else "private"


def get_yt_locale_mode() -> str:
    raw = str(os.getenv("YT_LOCALE_MODE", "growth") or "growth").strip().lower()
    return "revenue" if raw == "revenue" else "growth"


def get_yt_daily_max_uploads() -> int:
    try:
        return max(1, int(os.getenv("YT_DAILY_MAX_UPLOADS", "50") or 50))
    except Exception:
        return 50


def get_yt_capture_daily_max_uploads() -> int:
    """포착 쇼츠 일일 상한 (현행 YouTube API v3 분리 풀: videos.insert 100편/일 · 공용 풀 0유닛, 기본 L-2=50편)."""
    try:
        return max(1, int(os.getenv("YT_CAPTURE_DAILY_MAX_UPLOADS", "50") or 50))
    except Exception:
        return 50


def get_yt_daily_max_units() -> int:
    try:
        return max(1300, int(os.getenv("YT_DAILY_MAX_UNITS", "9200") or 9200))
    except Exception:
        return 9200


def has_yt_oauth_secrets() -> bool:
    return all(
        bool((os.getenv(k) or "").strip())
        for k in ("YT_CLIENT_ID", "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN")
    )


def sanitize_log(text: Any, extra_secrets: list[str] | tuple[str, ...] | None = None) -> str:
    """로그 및 텔레그램 에러 보고에서 OAuth 시크릿·토큰·Authorization 헤더를 완전 마스킹."""
    s = cfg.sanitize_public_log(text)
    secret_vals: list[str] = []
    for env_k in ("YT_CLIENT_ID", "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN", "YT_ACCESS_TOKEN"):
        v = (os.getenv(env_k) or "").strip()
        if len(v) >= 6:
            secret_vals.append(v)
    for ev in (extra_secrets or ()):
        sv = str(ev or "").strip()
        if len(sv) >= 6:
            secret_vals.append(sv)
    for sv in sorted(set(secret_vals), key=len, reverse=True):
        s = s.replace(sv, "***")
    s = re.sub(r"(?i)(Bearer\s+)[A-Za-z0-9._\-~+/]+=*", r"\1***", s)
    s = re.sub(
        r"(?i)(\"(?:access_token|refresh_token|client_secret|client_id)\"\s*:\s*\")[^\"]+(\")",
        r"\1***\2",
        s,
    )
    s = re.sub(
        r"(?i)((?:access_token|refresh_token|client_secret|client_id)\s*[:=]\s*)[^\s&,'\"\}]+",
        r"\1***",
        s,
    )
    s = re.sub(r"\bya29\.[A-Za-z0-9._\-]{10,}\b", "***", s)
    s = re.sub(r"\b1//[A-Za-z0-9._\-]{10,}\b", "***", s)
    return s


# =============================================================================
# 1. YouTube API 입력값 Sanitizer & 한국어 이중 차단 가드
# =============================================================================
def _strip_angle_and_ctrl(text: str, keep_newlines: bool = False) -> str:
    s = str(text or "").replace("<", "").replace(">", "")
    if keep_newlines:
        s = s.replace("\r\n", "\n").replace("\r", "\n")
        s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", s)
        return s.strip()
    s = re.sub(r"[\x00-\x1f\x7f]+", " ", s)
    s = re.sub(r"\s+", " ", s)
    return s.strip()


_HANGUL_RE = re.compile(r"[\uAC00-\uD7A3\u1100-\u11FF\u3130-\u318F\uA960-\uA97F\uD7B0-\uD7FF]")


def contains_hangul(text: str) -> bool:
    """한글(완성형·자모·호환자모) 포함 여부 검사 (일본어·중국어 한자/가나 등 비한글 언어 오탐 0%)."""
    return bool(_HANGUL_RE.search(str(text or "")))


def assert_no_hangul_text(text: str, field_name: str = "metadata") -> None:
    """YouTube 메타데이터/자막 본문 한글 문자 유입 시 즉시 예외로 강제 차단."""
    if contains_hangul(text):
        raise ValueError(f"Korean/Hangul text blocked in YouTube {field_name}")


def _strip_tp_terminology(text: str) -> str:
    """Enforce zero TP / Take Profit wording across all YouTube titles, descriptions, and tags."""
    s = str(text or "")
    s = re.sub(r"\bTP\s*1\s*[-–~〜]\s*TP\s*5\b", "R1–R5", s, flags=re.IGNORECASE)
    s = re.sub(r"\bTP\s*([1-5])\b", r"R\1", s, flags=re.IGNORECASE)
    s = re.sub(r"\(\s*TP\s*\)", "(R1–R5)", s, flags=re.IGNORECASE)
    s = re.sub(r"\bTP-Referenzwerte\b", "R1–R5 Referenzwerte", s, flags=re.IGNORECASE)
    s = re.sub(r"\bTP-niveaus\b", "R1–R5 niveaus", s, flags=re.IGNORECASE)
    s = re.sub(r"\bTP\b", "R1–R5", s, flags=re.IGNORECASE)
    s = re.sub(r"\btake[\s-]*profit\b", "resistance level", s, flags=re.IGNORECASE)
    return s


def sanitize_youtube_title(title: str, fallback: str = "B.C.S Live Chart Scan") -> str:
    """<, > 및 제어문자/줄바꿈 제거, 100자 초과 시 단어/구분자 경계 절단(수치·티커·UTF-8 · 원형 보존), 한글·TP 강제 차단."""
    cleaned = _strip_tp_terminology(_strip_angle_and_ctrl(title, keep_newlines=False))
    if not cleaned:
        cleaned = _strip_angle_and_ctrl(fallback, keep_newlines=False) or "B.C.S Live Chart Scan"
    if len(cleaned) > 100:
        tail = " | B.C.S" if cleaned.endswith(" | B.C.S") else ""
        budget = 100 - len(tail) - 1  # '…' 포함 정확히 100자 이내
        head_raw = cleaned[:-len(tail)].rstrip() if tail else cleaned
        if len(head_raw) > budget:
            chunk = head_raw[:budget]
            # 단어 또는 구분자(공백, ·, |, -, ,) 경계에서 안전 절단
            m_sep = re.search(r"[\s·|\-,]+[^\s·|\-,]*$", chunk)
            if m_sep and m_sep.start() >= max(24, budget // 2):
                chunk = chunk[:m_sep.start()]
            chunk = chunk.rstrip(" ·|-,(/")
            cleaned = f"{chunk}…{tail}"
        else:
            cleaned = f"{head_raw}{tail}"
    assert_no_hangul_text(cleaned, "title")
    assert_zero_tip_text(cleaned)
    return cleaned[:100]


def sanitize_youtube_description(description: str, max_len: int = 5000) -> str:
    """<, > 제거, 5,000자 제한 준수(초과 시 하단 NFA 면책 문구 보존), 한글·TP·팁 문구 0% 검증."""
    cleaned = _strip_tp_terminology(_strip_angle_and_ctrl(description, keep_newlines=True))
    if not cleaned:
        cleaned = NFA_DISCLAIMER_FALLBACK_EN
    if "NFA" not in cleaned:
        cleaned = f"{cleaned}\n\n{NFA_DISCLAIMER_FALLBACK_EN}"
    if len(cleaned) > max_len:
        lines = cleaned.splitlines()
        tail_disclaimer = lines[-1] if lines and "NFA" in lines[-1] else NFA_DISCLAIMER_FALLBACK_EN
        reserve = len(tail_disclaimer) + 4
        head_budget = max(100, max_len - reserve)
        head = cleaned[:head_budget].rstrip()
        cleaned = f"{head}\n\n{tail_disclaimer}"
        if len(cleaned) > max_len:
            cleaned = cleaned[:max_len]
    assert_no_hangul_text(cleaned, "description")
    assert_zero_tip_text(cleaned)
    return cleaned


def sanitize_youtube_tags(tags: list[str] | tuple[str, ...] | None, max_total_chars: int = 500) -> list[str]:
    """전체 합산 500자(공백 포함 태그 따옴표 2자 가산), 개별 100자 이하, 중복·한국어 제거."""
    out: list[str] = []
    seen: set[str] = set()
    used_chars = 0
    for raw_t in (tags or []):
        t = _strip_tp_terminology(_strip_angle_and_ctrl(str(raw_t or ""), keep_newlines=False).replace(",", " ").strip())
        if not t:
            continue
        if contains_hangul(t):
            continue
        if len(t) > 100:
            t = t[:100].rstrip()
        assert_zero_tip_text(t)
        kl = t.lower()
        if kl in seen:
            continue
        # YouTube 태그 문자열 길이 계산: 쉼표 구분 + 공백 포함 태그는 따옴표 2자 추가
        item_cost = len(t) + (2 if " " in t else 0) + (1 if out else 0)
        if used_chars + item_cost > max_total_chars:
            continue
        seen.add(kl)
        out.append(t)
        used_chars += item_cost
    return out


def sanitize_localizations(
    raw_locs: dict[str, dict[str, Any]] | None,
    locale_mode: str | None = None,
) -> dict[str, dict[str, str]]:
    """
    허용된 화이트리스트(growth 14개국 / revenue 9개국) + 한국어 블랙리스트 이중 가드 적용.
    차단 언어가 유입되면 경고 로그를 남기고 즉시 제거한다.
    """
    mode = locale_mode or get_yt_locale_mode()
    allowed = list(get_active_yt_localization_locales(mode))
    allowed_set = set(allowed)
    sanitized: dict[str, dict[str, str]] = {}

    # 1) 입력 중 차단 언어(ko 등) 감지 시 명시적 경고 로그
    for raw_code, blk in (raw_locs or {}).items():
        if is_blocked_yt_locale(raw_code):
            print(f"[YT 보안 가드 경고] 차단 언어({raw_code}) 감지 — localizations에서 강제 제거했습니다.")
            continue
        bcp = normalize_yt_bcp47_code(raw_code)
        if is_blocked_yt_locale(bcp):
            print(f"[YT 보안 가드 경고] 차단 언어({raw_code}->{bcp}) 감지 — localizations에서 강제 제거했습니다.")
            continue
        if bcp not in allowed_set:
            continue
        if not isinstance(blk, dict):
            continue
        raw_t = str(blk.get("title") or "").strip()
        raw_d = str(blk.get("description") or "").strip()
        if not raw_t:
            continue
        try:
            t_clean = sanitize_youtube_title(raw_t)
            d_clean = sanitize_youtube_description(raw_d)
        except Exception as exc:
            print(f"[YT 현지화 스킵 경고] {bcp}: {sanitize_log(exc)}")
            continue
        sanitized[bcp] = {"title": t_clean, "description": d_clean}

    # 허용된 언어 순서대로 정렬하여 결정론적 dict 반환
    ordered: dict[str, dict[str, str]] = {}
    for code in allowed:
        if code in sanitized:
            ordered[code] = sanitized[code]
    return ordered


def filter_subtitle_map(
    raw_subtitles: dict[str, str] | None,
    allowed_locales: list[str] | tuple[str, ...] = YT_SUBTITLE_LOCALES,
) -> dict[str, str]:
    """자막 업로드 대상 화이트리스트(고정 3개국 es/pt-BR/ja) + 한국어 차단 가드."""
    allowed_ordered = [normalize_yt_bcp47_code(c) for c in allowed_locales if not is_blocked_yt_locale(c)]
    allowed_set = set(allowed_ordered)
    norm_in: dict[str, str] = {}
    for raw_code, path in (raw_subtitles or {}).items():
        if is_blocked_yt_locale(raw_code):
            print(f"[YT 보안 가드 경고] 차단 언어 자막({raw_code}) 강제 제거했습니다.")
            continue
        bcp = normalize_yt_bcp47_code(raw_code)
        if is_blocked_yt_locale(bcp) or bcp not in allowed_set:
            continue
        p_str = str(path or "").strip()
        if p_str:
            norm_in[bcp] = p_str
    return {code: norm_in[code] for code in allowed_ordered if code in norm_in}


# =============================================================================
# 2. Pacific Time 일일 할당량 & 중복 업로드 방지 상태 관리 (민감정보 0%)
# =============================================================================
def get_pacific_date_str(now_dt: datetime | None = None) -> str:
    dt = now_dt if now_dt is not None else datetime.now(tz=YT_PACIFIC_TZ)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=YT_PACIFIC_TZ)
    return dt.astimezone(YT_PACIFIC_TZ).strftime("%Y-%m-%d")


def _default_quota_state(pt_date: str) -> dict[str, Any]:
    return {
        "pt_date": pt_date,
        "uploads": 0,
        "capture_uploads": 0,
        "general_units": 0,
        "uploaded_keys": [],
    }


def load_yt_quota_state(
    state_path: str = YT_QUOTA_STATE_FILE,
    now_dt: datetime | None = None,
) -> dict[str, Any]:
    """state/yt_quota_state.json 로드 + Pacific Time 날짜 변경 시 일일 카운터 자동 초기화."""
    today_pt = get_pacific_date_str(now_dt)
    data: dict[str, Any] = {}
    if state_path and os.path.exists(state_path):
        try:
            with open(state_path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                data = loaded
        except Exception:
            data = {}

    saved_keys = [str(k) for k in (data.get("uploaded_keys") or []) if str(k).strip()]
    saved_keys = saved_keys[-YT_MAX_UPLOADED_KEYS:]
    if str(data.get("pt_date") or "") != today_pt:
        return {
            "pt_date": today_pt,
            "uploads": 0,
            "capture_uploads": 0,
            "general_units": 0,
            "uploaded_keys": saved_keys,
        }
    return {
        "pt_date": today_pt,
        "uploads": max(0, int(data.get("uploads") or 0)),
        "capture_uploads": max(0, int(data.get("capture_uploads") or 0)),
        "general_units": max(0, int(data.get("general_units") or 0)),
        "uploaded_keys": saved_keys,
    }


def merge_yt_quota_states(local_st: dict[str, Any] | None, remote_st: dict[str, Any] | None) -> dict[str, Any]:
    """Git 동기화 충돌 시 동일 PT 날짜 카운터 최댓값 + uploaded_keys 합집합 안전 병합."""
    loc = local_st if isinstance(local_st, dict) else {}
    rem = remote_st if isinstance(remote_st, dict) else {}
    d_loc = str(loc.get("pt_date") or "")
    d_rem = str(rem.get("pt_date") or "")
    pt_date = max(d_loc, d_rem) or get_pacific_date_str()

    # uploaded_keys 순서 유지 합집합 (최근 200건)
    merged_keys: list[str] = []
    seen_k: set[str] = set()
    for src in (rem.get("uploaded_keys") or [], loc.get("uploaded_keys") or []):
        for k in src:
            ks = str(k or "").strip()
            if ks and ks not in seen_k:
                seen_k.add(ks)
                merged_keys.append(ks)
    merged_keys = merged_keys[-YT_MAX_UPLOADED_KEYS:]

    if d_loc == pt_date and d_rem == pt_date:
        uploads = max(int(loc.get("uploads") or 0), int(rem.get("uploads") or 0))
        cap_uploads = max(int(loc.get("capture_uploads") or 0), int(rem.get("capture_uploads") or 0))
        units = max(int(loc.get("general_units") or 0), int(rem.get("general_units") or 0))
    elif d_loc == pt_date:
        uploads = max(0, int(loc.get("uploads") or 0))
        cap_uploads = max(0, int(loc.get("capture_uploads") or 0))
        units = max(0, int(loc.get("general_units") or 0))
    elif d_rem == pt_date:
        uploads = max(0, int(rem.get("uploads") or 0))
        cap_uploads = max(0, int(rem.get("capture_uploads") or 0))
        units = max(0, int(rem.get("general_units") or 0))
    else:
        uploads, cap_uploads, units = 0, 0, 0

    return {
        "pt_date": pt_date,
        "uploads": uploads,
        "capture_uploads": cap_uploads,
        "general_units": units,
        "uploaded_keys": merged_keys,
    }


def save_yt_quota_state(state: dict[str, Any], state_path: str = YT_QUOTA_STATE_FILE) -> bool:
    """민감정보 0% 스키마로 atomic 저장."""
    clean = {
        "pt_date": str(state.get("pt_date") or get_pacific_date_str()),
        "uploads": max(0, int(state.get("uploads") or 0)),
        "capture_uploads": max(0, int(state.get("capture_uploads") or 0)),
        "general_units": max(0, int(state.get("general_units") or 0)),
        "uploaded_keys": [str(k) for k in (state.get("uploaded_keys") or []) if str(k).strip()][-YT_MAX_UPLOADED_KEYS:],
    }
    try:
        parent = os.path.dirname(os.path.abspath(state_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp_p = f"{state_path}.tmp.{os.getpid()}"
        with open(tmp_p, "w", encoding="utf-8", newline="\n") as f:
            json.dump(clean, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp_p, state_path)
        return True
    except Exception as exc:
        print(f"[YT 할당량 상태 저장 경고] {sanitize_log(exc)}")
        return False


# =============================================================================
# 3. OAuth 2.0 무인 클라이언트 생성 & HTTP 에러 판별/재시도
# =============================================================================
def build_youtube_service():
    """환경변수 3종으로 메모리 내 OAuth 2.0 자격증명 갱신 후 YouTube Data API v3 클라이언트 반환."""
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    client_id = (os.getenv("YT_CLIENT_ID") or "").strip()
    client_secret = (os.getenv("YT_CLIENT_SECRET") or "").strip()
    refresh_token = (os.getenv("YT_REFRESH_TOKEN") or "").strip()
    if not (client_id and client_secret and refresh_token):
        raise RuntimeError("Missing YT OAuth credentials in environment")

    creds = Credentials(
        token=None,
        refresh_token=refresh_token,
        token_uri=YT_OAUTH_TOKEN_URI,
        client_id=client_id,
        client_secret=client_secret,
        scopes=list(YT_OAUTH_SCOPES),
    )
    last_refresh_exc: Optional[Exception] = None
    for attempt in range(3):
        try:
            creds.refresh(Request())
            last_refresh_exc = None
            break
        except Exception as exc_r:
            last_refresh_exc = exc_r
            if attempt < 2:
                time.sleep(2.0 * (attempt + 1))
    if last_refresh_exc is not None:
        raise last_refresh_exc
    service = build("youtube", "v3", credentials=creds, cache_discovery=False)
    return service, creds


def _extract_http_error_info(exc: Exception) -> tuple[int, str, str]:
    """googleapiclient.errors.HttpError 또는 일반 예외에서 (status_code, reason, message) 추출."""
    status = 0
    resp = getattr(exc, "resp", None)
    if resp is not None:
        try:
            status = int(getattr(resp, "status", 0) or 0)
        except Exception:
            status = 0
    if not status:
        try:
            status = int(getattr(exc, "status_code", 0) or 0)
        except Exception:
            status = 0

    reason = ""
    raw_content = getattr(exc, "content", b"")
    if isinstance(raw_content, bytes):
        txt_c = raw_content.decode("utf-8", errors="ignore")
    else:
        txt_c = str(raw_content or "")
    if txt_c:
        try:
            parsed = json.loads(txt_c)
            errs = ((parsed.get("error") or {}).get("errors") or []) if isinstance(parsed, dict) else []
            if errs and isinstance(errs[0], dict):
                reason = str(errs[0].get("reason") or "")
        except Exception:
            pass
    msg = str(exc or "")
    if not reason:
        for cand in ("quotaExceeded", "uploadLimitExceeded", "captionExists", "invalid_grant", "invalidTitle"):
            if cand.lower() in (txt_c + " " + msg).lower():
                reason = cand
                break
    return status, reason, msg


def _is_fatal_auth_or_quota_error(exc: Exception) -> bool:
    status, reason, msg = _extract_http_error_info(exc)
    r_low = reason.lower()
    m_low = msg.lower()
    if status == 401 or "invalid_grant" in r_low or "invalid_grant" in m_low:
        return True
    if status == 403 and (r_low in _FATAL_QUOTA_REASONS or "quotaexceeded" in m_low or "uploadlimitexceeded" in m_low):
        return True
    return False


def _is_retryable_transient_error(exc: Exception) -> bool:
    if _is_fatal_auth_or_quota_error(exc):
        return False
    status, _, _ = _extract_http_error_info(exc)
    if status in _TRANSIENT_HTTP_STATUSES:
        return True
    if isinstance(exc, (TimeoutError, ConnectionError, socket.timeout, OSError)):
        return True
    return False


def _execute_with_retry(fn, max_retries: int = 3, base_delay: float = 2.0):
    """500/502/503/504 및 일시적 소켓 오류만 지수 백오프 최대 3회 재시도 (403 quota / 401 즉시 중단)."""
    last_exc = None
    for attempt in range(max_retries + 1):
        try:
            return fn()
        except Exception as exc:
            last_exc = exc
            if _is_fatal_auth_or_quota_error(exc) or not _is_retryable_transient_error(exc):
                raise
            if attempt >= max_retries:
                raise
            time.sleep(base_delay * (2 ** attempt))
    raise last_exc  # pragma: no cover


def _execute_resumable_request(req, max_retries: int = 3, base_delay: float = 2.0):
    """MediaFileUpload resumable 요청 실행 (next_chunk 지원 + 테스트 Mock execute() 호환)."""
    if not hasattr(req, "next_chunk") or getattr(req, "_use_direct_execute", False):
        return _execute_with_retry(req.execute, max_retries=max_retries, base_delay=base_delay)
    response = None
    retries = 0
    while response is None:
        try:
            res = req.next_chunk()
            if isinstance(res, tuple) and len(res) == 2:
                _, response = res
            else:
                response = res
            retries = 0
        except Exception as exc:
            if _is_fatal_auth_or_quota_error(exc) or not _is_retryable_transient_error(exc):
                raise
            retries += 1
            if retries > max_retries:
                raise
            time.sleep(base_delay * (2 ** (retries - 1)))
    return response


def _build_media_upload(file_path: str, mimetype: str, chunksize: int | None = None, resumable: bool = False):
    from googleapiclient.http import MediaFileUpload

    kwargs: dict[str, Any] = {"mimetype": mimetype, "resumable": resumable}
    if resumable and chunksize:
        kwargs["chunksize"] = int(chunksize)
    return MediaFileUpload(file_path, **kwargs)


# =============================================================================
# 4. 4단계 API 업로드 실행 파이프라인 & 텔레그램 보고 · 임시 파일 정리
# =============================================================================
def _send_yt_telegram_report(msg_text: str, notif_mod=None) -> None:
    ntf = notif_mod or notifier
    send_fn = getattr(ntf, "send_telegram_single", None)
    if callable(send_fn):
        try:
            send_fn(sanitize_log(msg_text), parse_mode="HTML")
        except Exception as exc:
            print(f"[YT 텔레그램 보고 경고] {sanitize_log(exc)}")


def _cleanup_temp_files(paths: list[str]) -> None:
    for p in paths:
        if not p:
            continue
        try:
            if os.path.isfile(p):
                os.remove(p)
        except Exception:
            pass


def upload_from_meta_json(
    meta_json_path: str,
    *,
    youtube_service=None,
    quota_state_path: str = YT_QUOTA_STATE_FILE,
    notif_mod=None,
    cleanup_temp_files: bool = True,
    now_dt: datetime | None = None,
    force_enable: bool = False,
) -> dict[str, Any]:
    """
    youtube_meta_i18n.json을 읽어 4단계 YouTube Data API v3 무인 업로드를 실행한다.
    오류·한도 초과·비활성 시 절대 예외를 외부로 전파하지 않고 fallback=True를 반환한다.
    """
    result: dict[str, Any] = {
        "ok": False,
        "skipped": False,
        "fallback": True,
        "reason": "",
        "video_id": "",
        "video_url": "",
        "studio_translations_url": "",
        "privacy_status": get_yt_privacy_status(),
        "locale_mode": get_yt_locale_mode(),
        "localized_locales": [],
        "captions_uploaded": [],
        "captions_failed": [],
        "thumbnail_set": False,
        "used_update_fallback": False,
        "units_used": 0,
        "daily_uploads": 0,
        "daily_units": 0,
        "warnings": [],
    }
    temp_paths_to_clean: list[str] = [meta_json_path] if meta_json_path else []
    extra_secrets: list[str] = []

    try:
        if not meta_json_path or not os.path.exists(meta_json_path):
            result["reason"] = "meta_json_not_found"
            return result

        with open(meta_json_path, "r", encoding="utf-8") as mf:
            meta = json.load(mf)
        if not isinstance(meta, dict):
            result["reason"] = "invalid_meta_json"
            return result

        video_path = str(meta.get("video_path") or "").strip()
        thumb_path = str(meta.get("thumbnail_path") or "").strip()
        raw_subs = meta.get("subtitles") if isinstance(meta.get("subtitles"), dict) else {}
        if video_path:
            temp_paths_to_clean.append(video_path)
        if thumb_path:
            temp_paths_to_clean.append(thumb_path)
        for sp in raw_subs.values():
            if sp:
                temp_paths_to_clean.append(str(sp))

        enabled = bool(force_enable) or is_yt_auto_upload_enabled()
        if not enabled:
            result.update({"skipped": True, "fallback": True, "reason": "disabled"})
            return result

        if youtube_service is None and not has_yt_oauth_secrets():
            result.update({"skipped": True, "fallback": True, "reason": "missing_oauth_secrets"})
            return result

        if not video_path or not os.path.exists(video_path) or os.path.getsize(video_path) <= 0:
            result["reason"] = "video_file_missing"
            return result

        locale_mode = str(meta.get("locale_mode") or get_yt_locale_mode()).strip().lower()
        if locale_mode not in {"growth", "revenue"}:
            locale_mode = get_yt_locale_mode()
        result["locale_mode"] = locale_mode

        privacy_status = get_yt_privacy_status()
        result["privacy_status"] = privacy_status

        upload_key = str(meta.get("upload_key") or "").strip()
        symbol = str(meta.get("symbol") or "BCS").upper().strip()

        # PT 일일 할당량 & 중복 업로드(Idempotency) 사전 가드 (포착 합본 4편 / 수익·주간 3편 버퍼 분리 예약)
        q_state = load_yt_quota_state(state_path=quota_state_path, now_dt=now_dt)
        max_uploads = get_yt_daily_max_uploads()
        max_capture_uploads = get_yt_capture_daily_max_uploads()
        max_units = get_yt_daily_max_units()
        upload_category = str(meta.get("upload_category") or ("report" if upload_key.endswith("_report") else "capture")).strip().lower()
        result["daily_uploads"] = q_state["uploads"]
        result["daily_capture_uploads"] = q_state["capture_uploads"]
        result["daily_units"] = q_state["general_units"]

        if upload_key and upload_key in q_state["uploaded_keys"]:
            result.update({"ok": True, "skipped": True, "fallback": False, "reason": "duplicate_upload_key"})
            return result

        has_thumb_file = bool(thumb_path and os.path.exists(thumb_path) and os.path.getsize(thumb_path) > 0)
        sub_map_pre = filter_subtitle_map(raw_subs, allowed_locales=YT_SUBTITLE_LOCALES)
        is_shorts_upload = bool(meta.get("is_shorts")) or (not has_thumb_file and not sub_map_pre)
        needed_general_units = (
            YT_UNIT_VIDEO_UPDATE
            + (YT_UNIT_THUMBNAIL_SET if has_thumb_file else 0)
            + (YT_UNIT_CAPTION_INSERT * len(sub_map_pre))
        )

        capture_cap_hit = (upload_category == "capture") and (q_state["capture_uploads"] >= max_capture_uploads)
        if capture_cap_hit or q_state["uploads"] >= max_uploads or (q_state["general_units"] + needed_general_units) > max_units:
            reason_msg = (
                f"daily_quota_limit (category={upload_category}, capture={q_state['capture_uploads']}/{max_capture_uploads}, "
                f"uploads={q_state['uploads']}/{max_uploads}, units={q_state['general_units']}/{max_units})"
            )
            result.update({"skipped": True, "fallback": True, "reason": reason_msg})
            disp_sym_limit = "BCS_TOP4" if str(symbol).strip().upper() == "BCS_TOP3" else symbol
            _send_yt_telegram_report(
                f"ℹ️ <b>[YouTube 일일 포착 한도 도달 · 업로드 보류]</b> ({disp_sym_limit})\n"
                f"• PT 기준 누적: 전체 {q_state['uploads']}/{max_uploads}편 (포착 {q_state['capture_uploads']}/{max_capture_uploads}편 · 공용 풀 {q_state['general_units']}/{YT_GENERAL_DAILY_POOL}유닛)\n"
                f"• 다음 PT 리셋(KST 17:00) 후 자동 재개됩니다.",
                notif_mod=notif_mod,
            )
            return result

        # 기본 메타 + 14개국/9개국 현지화 + 3개국 자막 전수 Sanitize (한국어 강제 차단)
        def_meta = meta.get("default_meta") if isinstance(meta.get("default_meta"), dict) else {}
        def_title = sanitize_youtube_title(str(def_meta.get("title") or f"{symbol} Live Scan | B.C.S"))
        def_desc = sanitize_youtube_description(str(def_meta.get("description") or NFA_DISCLAIMER_FALLBACK_EN))
        def_tags = sanitize_youtube_tags(def_meta.get("tags") or [])
        cat_id = str(meta.get("category_id") or "27").strip() or "27"

        def_lang = normalize_yt_bcp47_code(str(meta.get("default_language") or YT_DEFAULT_LANGUAGE))
        def_audio_lang = normalize_yt_bcp47_code(str(meta.get("default_audio_language") or YT_DEFAULT_AUDIO_LANGUAGE))
        if is_blocked_yt_locale(def_lang) or not def_lang:
            def_lang = YT_DEFAULT_LANGUAGE
        if is_blocked_yt_locale(def_audio_lang) or not def_audio_lang:
            def_audio_lang = YT_DEFAULT_AUDIO_LANGUAGE

        localizations = sanitize_localizations(meta.get("localizations"), locale_mode=locale_mode)
        sub_map = filter_subtitle_map(raw_subs, allowed_locales=YT_SUBTITLE_LOCALES)

        # OAuth 인증 및 서비스 준비
        yt = youtube_service
        if yt is None:
            yt, creds = build_youtube_service()
            tok_val = str(getattr(creds, "token", "") or "").strip()
            if tok_val:
                extra_secrets.append(tok_val)

        # ---------------------------------------------------------------------
        # Step 1: 영상 + 14개국/9개국 제목·설명 동시 업로드 (videos.insert)
        # ---------------------------------------------------------------------
        base_snippet = {
            "title": def_title,
            "description": def_desc,
            "tags": def_tags,
            "categoryId": cat_id,
            "defaultLanguage": def_lang,
            "defaultAudioLanguage": def_audio_lang,
        }
        base_status = {
            "privacyStatus": privacy_status,
            "selfDeclaredMadeForKids": False,
        }
        insert_body: dict[str, Any] = {
            "snippet": dict(base_snippet),
            "status": dict(base_status),
        }
        insert_part = "snippet,status"
        if localizations:
            insert_body["localizations"] = dict(localizations)
            insert_part = "snippet,status,localizations"

        def _do_video_insert(part_str: str, body_obj: dict[str, Any]):
            media = _build_media_upload(
                video_path,
                mimetype="video/mp4",
                chunksize=YT_CHUNK_SIZE_BYTES,
                resumable=True,
            )
            req = yt.videos().insert(part=part_str, body=body_obj, media_body=media)
            return _execute_resumable_request(req, max_retries=3, base_delay=2.0)

        registered_locales: list[str] = []
        used_update_fallback = False
        units_used = 0
        try:
            ins_resp = _do_video_insert(insert_part, insert_body)
            registered_locales = list(localizations.keys())
        except Exception as ins_exc:
            st_code, _, _ = _extract_http_error_info(ins_exc)
            if st_code == 400 and localizations:
                # localizations 동시 등록 400 오류 시: 영상 먼저 업로드 -> videos.update로 현지화 등록 폴백
                used_update_fallback = True
                result["used_update_fallback"] = True
                ins_resp = _do_video_insert(
                    "snippet,status",
                    {"snippet": dict(base_snippet), "status": dict(base_status)},
                )
            else:
                raise

        video_id = str((ins_resp or {}).get("id") or "").strip()
        if not video_id:
            raise RuntimeError("videos.insert returned empty video id")

        result["video_id"] = video_id
        result["video_url"] = f"https://youtu.be/{video_id}"
        result["studio_translations_url"] = f"https://studio.youtube.com/video/{video_id}/translations"

        # Step 1 폴백: videos.update(part="snippet,localizations")로 14개국/9개국 등록
        if used_update_fallback and localizations:
            upd_body = {
                "id": video_id,
                "snippet": dict(base_snippet),
                "localizations": dict(localizations),
            }
            try:
                _execute_with_retry(
                    lambda: yt.videos().update(part="snippet,localizations", body=upd_body).execute(),
                    max_retries=3,
                    base_delay=2.0,
                )
                units_used += YT_UNIT_VIDEO_UPDATE
                registered_locales = list(localizations.keys())
            except Exception as upd_exc:
                # 특정 언어 코드 거부 시 유효 언어만 개별 검증·등록하여 영상 업로드를 살림
                result["warnings"].append(f"videos.update bulk failed: {sanitize_log(upd_exc, extra_secrets)}")
                valid_locs: dict[str, dict[str, str]] = {}
                for lc, l_blk in localizations.items():
                    try_locs = dict(valid_locs)
                    try_locs[lc] = l_blk
                    try:
                        _execute_with_retry(
                            lambda tl=try_locs: yt.videos().update(
                                part="snippet,localizations",
                                body={"id": video_id, "snippet": dict(base_snippet), "localizations": tl},
                            ).execute(),
                            max_retries=1,
                            base_delay=1.0,
                        )
                        valid_locs[lc] = l_blk
                        units_used += YT_UNIT_VIDEO_UPDATE
                    except Exception as loc_exc:
                        if _is_fatal_auth_or_quota_error(loc_exc):
                            break
                        result["warnings"].append(f"locale {lc} skipped: {sanitize_log(loc_exc, extra_secrets)}")
                registered_locales = list(valid_locs.keys())

        result["localized_locales"] = registered_locales

        # ---------------------------------------------------------------------
        # Step 2: 공용 썸네일 등록 (thumbnails.set · +50유닛)
        # ---------------------------------------------------------------------
        if thumb_path and os.path.exists(thumb_path) and os.path.getsize(thumb_path) > 0:
            try:
                def _do_thumb():
                    t_media = _build_media_upload(thumb_path, mimetype="image/png", resumable=False)
                    return yt.thumbnails().set(videoId=video_id, media_body=t_media).execute()

                _execute_with_retry(_do_thumb, max_retries=3, base_delay=2.0)
                result["thumbnail_set"] = True
                units_used += YT_UNIT_THUMBNAIL_SET
            except Exception as th_exc:
                st_th, rsn_th, _ = _extract_http_error_info(th_exc)
                if st_th == 403 and rsn_th.lower() not in _FATAL_QUOTA_REASONS:
                    result["warnings"].append(f"thumbnail_403_skipped ({sanitize_log(th_exc, extra_secrets)})")
                elif _is_fatal_auth_or_quota_error(th_exc):
                    result["warnings"].append(f"thumbnail_quota_or_auth ({sanitize_log(th_exc, extra_secrets)})")
                else:
                    result["warnings"].append(f"thumbnail_failed ({sanitize_log(th_exc, extra_secrets)})")

        # ---------------------------------------------------------------------
        # Step 3: 핵심 3개국 .srt 자막 등록 (captions.insert · 각 +400유닛 · sync 미전달)
        # ---------------------------------------------------------------------
        captions_ok: list[str] = []
        captions_fail: list[str] = []
        sub_items = list(sub_map.items())
        for idx_s, (lang_code, srt_path) in enumerate(sub_items):
            if not srt_path or not os.path.exists(srt_path) or os.path.getsize(srt_path) <= 0:
                captions_fail.append(f"{lang_code}(missing)")
                continue
            try:
                with open(srt_path, "r", encoding="utf-8", errors="replace") as _sf:
                    _srt_body = _sf.read()
                if contains_hangul(_srt_body):
                    print(f"[YT 보안 가드 경고] 자막({lang_code}) 본문 내 한글 감지 — 업로드 강제 차단했습니다.")
                    captions_fail.append(f"{lang_code}(hangul_blocked)")
                    result["warnings"].append(f"caption_hangul_blocked:{lang_code}")
                    continue
            except Exception as _srd_exc:
                captions_fail.append(f"{lang_code}(read_error)")
                result["warnings"].append(f"caption_read_error:{lang_code} ({sanitize_log(_srd_exc, extra_secrets)})")
                continue
            try:
                def _do_caption(lc=lang_code, sp=srt_path):
                    c_media = _build_media_upload(
                        sp, mimetype="application/octet-stream", chunksize=1024 * 1024, resumable=True
                    )
                    req_c = yt.captions().insert(
                        part="snippet",
                        body={
                            "snippet": {
                                "videoId": video_id,
                                "language": lc,
                                "name": "",
                                "isDraft": False,
                            }
                        },
                        media_body=c_media,
                    )
                    return _execute_resumable_request(req_c, max_retries=3, base_delay=2.0)

                _do_caption()
                captions_ok.append(lang_code)
                units_used += YT_UNIT_CAPTION_INSERT
            except Exception as cap_exc:
                st_c, rsn_c, _ = _extract_http_error_info(cap_exc)
                if st_c == 409 or rsn_c.lower() == "captionexists":
                    result["warnings"].append(f"caption_exists:{lang_code}")
                    captions_ok.append(lang_code)
                    continue
                if _is_fatal_auth_or_quota_error(cap_exc):
                    rem_langs = [lc_r for lc_r, _ in sub_items[idx_s:]]
                    captions_fail.extend(rem_langs)
                    result["warnings"].append(f"caption_quota_stopped:{','.join(rem_langs)}")
                    break
                captions_fail.append(lang_code)
                result["warnings"].append(f"caption_failed:{lang_code} ({sanitize_log(cap_exc, extra_secrets)})")

        result["captions_uploaded"] = captions_ok
        result["captions_failed"] = captions_fail
        result["units_used"] = units_used

        # 할당량 상태 기록 (PT 기준 + 포착 합본 카운터 분리 + 최근 200건 upload_key)
        q_state["uploads"] = int(q_state.get("uploads") or 0) + 1
        if upload_category == "capture":
            q_state["capture_uploads"] = int(q_state.get("capture_uploads") or 0) + 1
        q_state["general_units"] = int(q_state.get("general_units") or 0) + units_used
        if upload_key and upload_key not in q_state["uploaded_keys"]:
            q_state["uploaded_keys"].append(upload_key)
            q_state["uploaded_keys"] = q_state["uploaded_keys"][-YT_MAX_UPLOADED_KEYS:]
        save_yt_quota_state(q_state, state_path=quota_state_path)

        result["daily_uploads"] = q_state["uploads"]
        result["daily_capture_uploads"] = q_state["capture_uploads"]
        result["daily_units"] = q_state["general_units"]
        result["ok"] = True
        result["fallback"] = False

        # ---------------------------------------------------------------------
        # Step 4: 텔레그램 결과 보고
        # ---------------------------------------------------------------------
        import html as _html

        loc_str = ", ".join(registered_locales) if registered_locales else "없음"
        cap_str = ", ".join(captions_ok) if captions_ok else "없음"
        warn_line = ""
        if captions_fail:
            warn_line += f"\n• ⚠️ 미등록 자막: {_html.escape(', '.join(captions_fail))}"
        if result["warnings"]:
            warn_line += f"\n• ⚠️ 참고 경고: {_html.escape('; '.join(result['warnings'][:3]))}"
        disp_sym_done = "BCS_TOP4" if str(symbol).strip().upper() == "BCS_TOP3" else symbol
        if is_shorts_upload:
            report_html = (
                f"✅ <b>[YouTube 2K Shorts 자동 업로드 완료 · {_html.escape(str(disp_sym_done))}]</b>\n"
                f"• 영상 URL: {_html.escape(str(result['video_url']))}\n"
                f"• 포맷: <code>2K 9:16 Shorts</code> | 공개: <code>{_html.escape(str(privacy_status))}</code> | 자동더빙(en)\n"
                f"• 제목·설명 현지화 ({len(registered_locales)}개국 [{_html.escape(str(locale_mode))}]): {_html.escape(loc_str)}\n"
                f"• 금일(PT {q_state['pt_date']}) 누적: 전체 {q_state['uploads']}/{max_uploads}편 (포착 {q_state['capture_uploads']}/{max_capture_uploads}편) · 공용 풀 {q_state['general_units']}/{YT_GENERAL_DAILY_POOL}유닛"
                f"{warn_line}"
            )
        else:
            report_html = (
                f"✅ <b>[YouTube API 자동 업로드 완료 · {_html.escape(str(disp_sym_done))}]</b>\n"
                f"• 영상 URL: {_html.escape(str(result['video_url']))}\n"
                f"• 공개 상태: <code>{_html.escape(str(privacy_status))}</code> | 썸네일: {'등록' if result['thumbnail_set'] else '미등록'}\n"
                f"• 스튜디오 언어/자동더빙 검토(한국어 미게시 확인): {_html.escape(str(result['studio_translations_url']))}\n"
                f"• 제목·설명 현지화 ({len(registered_locales)}개국 [{_html.escape(str(locale_mode))}]): {_html.escape(loc_str)}\n"
                f"• 자막(.srt) 등록 ({len(captions_ok)}개국): {_html.escape(cap_str)}\n"
                f"• 금일(PT {q_state['pt_date']}) 누적: 전체 {q_state['uploads']}/{max_uploads}편 (포착 합본 {q_state['capture_uploads']}/{max_capture_uploads}편) · 공용 풀 {q_state['general_units']}/{YT_GENERAL_DAILY_POOL}유닛"
                f"{warn_line}"
            )
        _send_yt_telegram_report(report_html, notif_mod=notif_mod)
        return result

    except Exception as exc:
        import html as _html

        safe_err = sanitize_log(exc, extra_secrets)
        result["ok"] = False
        result["fallback"] = True
        result["reason"] = safe_err[:300]
        print(f"[YouTube API 업로드 실패 -> 폴백] {safe_err}")
        _send_yt_telegram_report(
            f"⚠️ <b>[YouTube API 자동 업로드 실패 · 수동 폴백 전환]</b>\n"
            f"• 사유: <code>{_html.escape(safe_err[:220])}</code>\n"
            f"• 기존 텔레그램/지메일 수동 패키지로 안전 계속 진행합니다.",
            notif_mod=notif_mod,
        )
        return result

    finally:
        if cleanup_temp_files:
            _cleanup_temp_files(temp_paths_to_clean)
