import os
import re
import json
import time
import base64
import hashlib
import threading
import requests

from config import to_float

try:
    from api import SCHEME, clean_url
except Exception:
    SCHEME = "ht" + "tps://"

    def clean_url(raw_url):
        return str(raw_url or "").strip()

META_CACHE_FILE = os.path.join("data", "coin_meta_cache.json")
META_TTL_SEC = 24 * 3600
META_FALLBACK_TTL_SEC = 1800
_CACHE_LOCK = threading.RLock()
_K_MEME_CONTRACTS = frozenset({
    "KPEPE", "KBONK", "KSHIB", "KFLOKI", "KLUNC", "KDOGS",
    "KNEIRO", "KRATS", "KSATS", "KCATS", "KTURBO", "KWHY", "KCHEEMS",
})
_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]+")

_GENERIC_SECTORS = frozenset({
    "cryptocurrency",
    "cryptocurrencies",
    "bnb chain ecosystem",
    "ethereum ecosystem",
    "solana ecosystem",
    "arbitrum ecosystem",
    "polygon ecosystem",
    "base ecosystem",
    "optimism ecosystem",
    "avalanche ecosystem",
    "fantom ecosystem",
})

_KO_SECTOR_HINTS = {
    "AI": "AI·데이터 연산 인프라",
    "DePIN": "탈중앙 물리 인프라(DePIN)",
    "DeFi": "탈중앙 금융(DeFi) 프로토콜",
    "Layer 1": "레이어1 스마트컨트랙트 체인",
    "Layer 2": "레이어2 확장성 네트워크",
    "Gaming": "웹3 게임·엔터테인먼트 생태계",
    "Meme": "커뮤니티 중심 밈 토큰",
    "RWA": "실물자산 토큰화(RWA) 프로젝트",
    "Oracle": "온체인 오라클·데이터 피드",
}


def normalize_base_coin(symbol):
    """'1000PEPEUSDT' / 'KASUSDT' -> ('1000PEPE', 'PEPE') / ('KAS', 'KAS') 정규화 (실제 K 시작 티커 보호)."""
    s = str(symbol or "").upper().strip()
    base = s[:-4] if (s.endswith("USDT") and len(s) > 4) else s
    if base in _K_MEME_CONTRACTS:
        search_ticker = base[1:]
    else:
        search_ticker = re.sub(r"^(1000000|10000|1000)(?=[A-Z]{2,})", "", base) or base
    return base, search_ticker


def _atomic_write_json(path, obj):
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        return True
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        return False


def _load_cache(cache_file=META_CACHE_FILE):
    if os.path.exists(cache_file):
        try:
            with open(cache_file, "r", encoding="utf-8") as f:
                d = json.load(f)
                return d if isinstance(d, dict) else {}
        except Exception:
            pass
    return {}


def _clean_description_one_line(raw_html, base, sector, max_len=120):
    txt = re.sub(r"<[^>]+>", " ", str(raw_html or ""))
    txt = re.sub(r"https?://\S+", "", txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    if txt:
        parts = re.split(r"(?<=[.!?])\s+", txt)
        first = parts[0].strip() if parts else txt
        if len(first) >= 24:
            if len(first) <= max_len:
                return first
            return first[: max_len - 3].rstrip() + "..."
    return f"{base} operates in the {sector} sector with active perpetual futures liquidity."[:max_len]


def _pick_sector(categories):
    cats = [str(c or "").strip() for c in (categories or []) if str(c or "").strip()]
    for c in cats:
        if c.lower() not in _GENERIC_SECTORS:
            return c[:32]
    return cats[0][:32] if cats else "Perpetual Altcoin"


def _build_ko_summary(base, sector, summary_en):
    for key, desc_ko in _KO_SECTOR_HINTS.items():
        if key.lower() in str(sector or "").lower():
            return f"${base}: {desc_ko} · 선물 유동성 유입 주목"[:120]
    sec_show = sector if sector and sector != "Perpetual Altcoin" else "크립토 파생"
    if summary_en and base.upper() in summary_en.upper():
        return f"${base}: {sec_show} 섹터 기반 토큰 · 시장 관심 집중"[:120]
    return f"${base}: {sec_show} 섹터 주요 알트코인 · 추세 모멘텀 추적"[:120]


def _fetch_coingecko_meta(search_ticker, timeout_sec=4.0):
    headers = {"Accept": "application/json", "User-Agent": "Mozilla/5.0"}
    search_url = clean_url(f"{SCHEME}api.coingecko.com/api/v3/search")
    r_s = requests.get(search_url, params={"query": search_ticker}, headers=headers, timeout=timeout_sec)
    if r_s.status_code != 200:
        return None
    coins = (r_s.json() or {}).get("coins") or []
    if not coins:
        return None

    t_low = search_ticker.lower()
    exact = [c for c in coins if str(c.get("symbol") or "").lower() == t_low]
    pool = exact or coins[:3]
    pool.sort(key=lambda c: int(to_float(c.get("market_cap_rank"), 999999)) or 999999)
    picked = pool[0]
    cid = str(picked.get("id") or "").strip()
    if not cid:
        return None

    detail_url = clean_url(f"{SCHEME}api.coingecko.com/api/v3/coins/{cid}")
    r_d = requests.get(
        detail_url,
        params={
            "localization": "false",
            "tickers": "false",
            "community_data": "false",
            "developer_data": "false",
            "sparkline": "false",
        },
        headers=headers,
        timeout=timeout_sec,
    )
    if r_d.status_code != 200:
        return {
            "name": str(picked.get("name") or search_ticker),
            "icon_url": str(picked.get("large") or picked.get("thumb") or ""),
            "sector": "Perpetual Altcoin",
            "market_cap": 0.0,
            "volume_24h": 0.0,
            "description_en": "",
        }
    jd = r_d.json() or {}
    mdata = jd.get("market_data") or {}
    img = jd.get("image") or {}
    desc = jd.get("description") or {}
    return {
        "name": str(jd.get("name") or picked.get("name") or search_ticker),
        "icon_url": str(img.get("large") or img.get("small") or img.get("thumb") or picked.get("large") or ""),
        "sector": _pick_sector(jd.get("categories")),
        "market_cap": to_float((mdata.get("market_cap") or {}).get("usd"), 0.0),
        "volume_24h": to_float((mdata.get("total_volume") or {}).get("usd"), 0.0),
        "description_en": str(desc.get("en") or ""),
    }


def _fetch_bybit_public_ticker(symbol, timeout_sec=4.0):
    try:
        url = clean_url(f"{SCHEME}api.bybit.com/v5/market/tickers")
        r = requests.get(
            url,
            params={"category": "linear", "symbol": str(symbol).upper()},
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=timeout_sec,
        )
        if r.status_code == 200:
            items = ((r.json() or {}).get("result") or {}).get("list") or []
            if items and isinstance(items[0], dict):
                it = items[0]
                return {
                    "volume_24h": to_float(it.get("turnover24h"), 0.0),
                    "oi_usd": to_float(it.get("openInterestValue"), 0.0),
                    "funding_pct": round(to_float(it.get("fundingRate"), 0.0) * 100.0, 4),
                    "price": to_float(it.get("lastPrice"), 0.0),
                }
    except Exception:
        pass
    return {}


def fetch_coin_meta(symbol, bybit_fallback=None, cache_file=META_CACHE_FILE, timeout_sec=4.0):
    """시총 · 섹터 · 24h 거래대금 · 1줄 요약 · 공식 아이콘 URL 조회 (24h 파일 캐시 + Bybit 폴백)."""
    sym_u = str(symbol or "").upper().strip()
    if sym_u and not sym_u.endswith("USDT"):
        sym_u = f"{sym_u}USDT"
    base, search_ticker = normalize_base_coin(sym_u)
    now_ts = int(time.time())

    with _CACHE_LOCK:
        cache = _load_cache(cache_file)
        cached = cache.get(sym_u)
        if isinstance(cached, dict):
            ttl = META_TTL_SEC if cached.get("source") == "coingecko" else META_FALLBACK_TTL_SEC
            if (now_ts - int(to_float(cached.get("updated_at"), 0))) < ttl and cached.get("summary_en") and cached.get("sector"):
                return dict(cached)

    fb = bybit_fallback if isinstance(bybit_fallback, dict) else {}
    cg = None
    try:
        cg = _fetch_coingecko_meta(search_ticker, timeout_sec=timeout_sec)
    except Exception:
        cg = None

    bybit_live = {}
    if str(os.getenv("BCS_NO_EXCHANGE_API") or "").strip().lower() not in ("1", "true", "yes"):
        if not fb or to_float(fb.get("turnover_m"), 0.0) <= 0:
            bybit_live = _fetch_bybit_public_ticker(sym_u, timeout_sec=timeout_sec)

    fb_mc = to_float(fb.get("market_cap"), 0.0) or (to_float(fb.get("market_cap_m"), 0.0) * 1e6)
    fb_vol = to_float(fb.get("volume_24h"), 0.0) or (to_float(fb.get("turnover_m"), 0.0) * 1e6) or to_float(bybit_live.get("volume_24h"), 0.0)
    fb_oi = to_float(fb.get("oi_usd"), 0.0) or (to_float(fb.get("oi_m"), 0.0) * 1e6) or to_float(bybit_live.get("oi_usd"), 0.0)
    fb_fund = to_float(fb.get("funding_pct"), to_float(bybit_live.get("funding_pct"), 0.0))

    sector = _CJK_RE.sub("", str((cg or {}).get("sector") or fb.get("sector") or "Perpetual Altcoin")).strip() or "Perpetual Altcoin"
    mc_usd = to_float((cg or {}).get("market_cap"), 0.0) or fb_mc
    vol_usd = to_float((cg or {}).get("volume_24h"), 0.0) or fb_vol
    name = _CJK_RE.sub("", str((cg or {}).get("name") or base)).strip() or base
    icon_url = str((cg or {}).get("icon_url") or fb.get("icon_url") or "")
    raw_desc_en = _CJK_RE.sub("", str((cg or {}).get("description_en", "") or ""))
    summary_en = _clean_description_one_line(raw_desc_en, base, sector, max_len=120)
    summary_ko = _build_ko_summary(base, sector, summary_en)

    out = {
        "symbol": sym_u,
        "base_coin": base,
        "name": name,
        "market_cap": round(mc_usd, 2),
        "market_cap_m": round(mc_usd / 1e6, 2) if mc_usd > 0 else 0.0,
        "volume_24h": round(vol_usd, 2),
        "volume_24h_m": round(vol_usd / 1e6, 2) if vol_usd > 0 else 0.0,
        "oi_usd": round(fb_oi, 2),
        "funding_pct": fb_fund,
        "sector": sector,
        "summary_en": summary_en,
        "summary_ko": summary_ko,
        "icon_url": icon_url,
        "source": "coingecko" if cg else "bybit_fallback",
        "updated_at": now_ts,
    }

    with _CACHE_LOCK:
        cache = _load_cache(cache_file)
        cache[sym_u] = out
        _atomic_write_json(cache_file, cache)
    return dict(out)


def _candidate_coin_icon_urls(icon_url="", base_coin=None):
    """Build ordered official coin icon URL candidates: primary CoinGecko URL + public symbol CDN fallbacks."""
    urls = []
    raw_url = str(icon_url or "").strip()
    if raw_url.startswith("http://") or raw_url.startswith("https://"):
        urls.append(raw_url)
    if base_coin:
        _, search_ticker = normalize_base_coin(base_coin)
        sym_low = re.sub(r"[^a-z0-9]", "", str(search_ticker or "").lower())
        if sym_low:
            for cdn_url in (
                clean_url(f"{SCHEME}assets.coincap.io/assets/icons/{sym_low}@2x.png"),
                clean_url(f"{SCHEME}raw.githubusercontent.com/spothq/cryptocurrency-icons/master/128/color/{sym_low}.png"),
            ):
                if cdn_url and cdn_url not in urls:
                    urls.append(cdn_url)
    return urls


def _detect_image_mime(raw_bytes, header_ctype=""):
    """Validate actual image bytes (PNG/JPEG/WEBP/GIF) so HTML error pages are never cached."""
    if not raw_bytes or len(raw_bytes) < 64:
        return None
    if raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw_bytes.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WEBP":
        return "image/webp"
    if raw_bytes[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    ctype = str(header_ctype or "").split(";")[0].strip().lower()
    if ctype.startswith("image/") and "svg" not in ctype and not raw_bytes.lstrip().startswith(b"<"):
        return ctype
    return None


def download_coin_icon_b64(icon_url, cache_dir=os.path.join("data", "icons"), timeout_sec=4.0, base_coin=None):
    """공식 코인 아이콘을 data URI(base64)로 로컬 캐싱·변환 (CoinGecko 미스·429 시 다중 CDN 폴백, 실패 시 None)."""
    candidates = _candidate_coin_icon_urls(icon_url, base_coin=base_coin)
    if not candidates:
        return None
    try:
        os.makedirs(cache_dir, exist_ok=True)
    except Exception:
        return None

    for idx_u, cand_url in enumerate(candidates):
        try:
            key = hashlib.sha256(cand_url.encode("utf-8")).hexdigest()[:24]
            img_path = os.path.join(cache_dir, f"{key}.img")
            mime_path = os.path.join(cache_dir, f"{key}.mime")

            if os.path.exists(img_path) and os.path.getsize(img_path) >= 64:
                mime = "image/png"
                if os.path.exists(mime_path):
                    with open(mime_path, "r", encoding="utf-8") as mf:
                        mime = mf.read().strip() or "image/png"
                with open(img_path, "rb") as bf:
                    raw_cached = bf.read()
                if _detect_image_mime(raw_cached, mime):
                    return f"data:{mime};base64,{base64.b64encode(raw_cached).decode('ascii')}"

            req_timeout = float(timeout_sec) if idx_u == 0 else min(float(timeout_sec), 3.0)
            r = requests.get(cand_url, headers={"User-Agent": "Mozilla/5.0"}, timeout=req_timeout)
            if r.status_code != 200 or not r.content:
                continue
            ctype = _detect_image_mime(r.content, r.headers.get("Content-Type"))
            if not ctype:
                continue
            with open(img_path, "wb") as bf:
                bf.write(r.content)
            with open(mime_path, "w", encoding="utf-8") as mf:
                mf.write(ctype)
            return f"data:{ctype};base64,{base64.b64encode(r.content).decode('ascii')}"
        except Exception:
            continue
    return None
