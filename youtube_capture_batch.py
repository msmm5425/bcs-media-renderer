#!/usr/bin/env python3
"""
YouTube 포착 영상 전용 6시간 마감 합본(최대 6종목) 및 초과분 이월 FIFO 큐 배치 엔진.

확정 규칙:
1. 1종목 실시간 단편 포착 영상은 X·럼블·텔레그램에만 발송하고,
   YouTube 포착 영상 업로드는 6시간 마감 배치(00:05, 06:05, 12:05, 18:05 KST)에서만 실행한다.
2. 대기 큐(state/yt_capture_queue.json) 원칙:
   - 시간 경과(TTL) 폐기 금지
   - 점수(score) 등 우선순위 재정렬 금지 (순수 FIFO)
   - 동일 심볼 중복 제거 금지 (queue_item_id 단위 유지)
   - 유일한 사전 필터: 렌더링 직전 이미 손절(SL 도달) 또는 무효화된 항목만 자동 제외
3. 시간대별 편성:
   - 유효 0개: 스킵 (0유닛)
   - 유효 1~6개: 전부 묶어 1편 합본 업로드 (1개면 기존 단편 제목 포맷 유지)
   - 유효 7개+: 앞 6개만 합본 1편 업로드, 나머지는 다음 6시간 시간대로 그대로 이월
4. 합본 병합:
   - 세그먼트 MP4 결합(ffmpeg concat) 후 임시 세그먼트 파일 즉시 삭제
   - 3개국(es, pt-BR, ja) .srt 타임코드 누적 오프셋(ms) 병합 -> captions.insert 3회만 호출
   - 실제 세그먼트 길이 기반 챕터 타임스탬프 자동 생성 -> 기본 및 14개국/9개국 설명란 공통 삽입
5. 업로드 성공(또는 수동 폴백 발송 완료) 후에만 해당 queue_item_id를 큐에서 제거.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import config as cfg
import notifier
import youtube_uploader
from config import KST, to_float
from copy_master import (
    YT_SUBTITLE_LOCALES,
    build_capture_pack_youtube_meta_dict,
    build_v2_telegram_pack_bundle,
    build_youtube_meta_i18n_json_payload,
    get_active_yt_localization_locales,
    write_youtube_meta_i18n_json,
    yt_bcp47_to_internal_key,
)
from mla_audio_builder import build_srt_text_from_segments
from post_templates import build_x_intent_reply_markup
from video_assets_3d import probe_audio_duration_sec

YT_CAPTURE_QUEUE_FILE = os.path.join("state", "yt_capture_queue.json")
YT_CAPTURE_MAX_BATCH_SIZE = 6
YT_CAPTURE_PROCESSED_HISTORY_MAX = 300

X_CAPTURE_QUEUE_FILE = getattr(cfg, "X_CAPTURE_QUEUE_FILE", os.path.join("state", "x_capture_queue.json"))
X_CAPTURE_PACK_SIZE = max(1, int(getattr(cfg, "X_CAPTURE_PACK_SIZE", 2) or 2))
X_CAPTURE_TELEGRAM_MAX_BYTES = int(getattr(cfg, "X_CAPTURE_TELEGRAM_MAX_BYTES", 46 * 1024 * 1024) or (46 * 1024 * 1024))

_SRT_TIME_RE = re.compile(
    r"^\s*(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*$"
)


# =============================================================================
# 1. FIFO 대기 큐 로드 · 병합 · 저장 · 추가 (민감 수치 저장 0%)
# =============================================================================
def _default_queue_state() -> dict[str, Any]:
    return {"items": [], "processed_ids": []}


def _sanitize_queue_item(raw: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    qid = str(raw.get("queue_item_id") or "").strip()
    sym = str(raw.get("symbol") or "").upper().strip()
    det = str(raw.get("detected_at_utc") or "").strip()
    if not qid or not sym:
        return None
    ref_in = raw.get("video_payload_ref")
    ref_clean: dict[str, Any] = {}
    if isinstance(ref_in, dict):
        # 민감 전략 임계값·점수 제외하고 렌더링 복원에 필요한 공개 차트 기준 정보만 보존
        for k in (
            "episode_key",
            "created_at",
            "is_long_term",
            "entry_price",
            "entry_low",
            "entry_high",
            "stop_price",
            "sl_pct",
            "tps",
            "tp_pcts",
            "display_tps",
            "video_duration_sec",
            "video_measured_durs",
        ):
            if k in ref_in and ref_in[k] is not None:
                ref_clean[k] = ref_in[k]
    out: dict[str, Any] = {
        "queue_item_id": qid,
        "symbol": sym,
        "detected_at_utc": det,
        "video_payload_ref": ref_clean,
    }
    if raw.get("invalidated") is True:
        out["invalidated"] = True
    return out


def load_capture_queue(queue_path: str = YT_CAPTURE_QUEUE_FILE) -> dict[str, Any]:
    if not queue_path or not os.path.exists(queue_path):
        return _default_queue_state()
    try:
        with open(queue_path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if not isinstance(raw, dict):
            return _default_queue_state()
    except Exception:
        return _default_queue_state()

    proc_ids: list[str] = []
    seen_p: set[str] = set()
    for pid in (raw.get("processed_ids") or []):
        ps = str(pid or "").strip()
        if ps and ps not in seen_p:
            seen_p.add(ps)
            proc_ids.append(ps)
    proc_ids = proc_ids[-YT_CAPTURE_PROCESSED_HISTORY_MAX:]

    items: list[dict[str, Any]] = []
    seen_i: set[str] = set()
    for it in (raw.get("items") or []):
        clean_it = _sanitize_queue_item(it)
        if not clean_it:
            continue
        qid = clean_it["queue_item_id"]
        if qid in seen_i or qid in seen_p:
            continue
        seen_i.add(qid)
        items.append(clean_it)
    return {"items": items, "processed_ids": proc_ids}


def save_capture_queue(queue_state: dict[str, Any], queue_path: str = YT_CAPTURE_QUEUE_FILE) -> bool:
    clean_items: list[dict[str, Any]] = []
    seen_i: set[str] = set()
    for it in (queue_state.get("items") or []):
        ci = _sanitize_queue_item(it)
        if ci and ci["queue_item_id"] not in seen_i:
            seen_i.add(ci["queue_item_id"])
            clean_items.append(ci)

    proc_ids: list[str] = []
    seen_p: set[str] = set()
    for pid in (queue_state.get("processed_ids") or []):
        ps = str(pid or "").strip()
        if ps and ps not in seen_p:
            seen_p.add(ps)
            proc_ids.append(ps)
    proc_ids = proc_ids[-YT_CAPTURE_PROCESSED_HISTORY_MAX:]

    payload = {"items": clean_items, "processed_ids": proc_ids}
    try:
        parent = os.path.dirname(os.path.abspath(queue_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp_p = f"{queue_path}.tmp.{os.getpid()}"
        with open(tmp_p, "w", encoding="utf-8", newline="\n") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp_p, queue_path)
        return True
    except Exception as exc:
        print(f"[YT 포착 큐 저장 경고] {youtube_uploader.sanitize_log(exc)}")
        return False


def merge_capture_queues(local_q: dict[str, Any] | None, remote_q: dict[str, Any] | None) -> dict[str, Any]:
    """
    동시 실행(scan.yml 추가 vs youtube_capture_batch.yml 팝) 충돌 방지 안전 병합:
    - processed_ids 합집합 유지 -> 이미 업로드·SL제외된 항목 부활 방지
    - items는 FIFO 순서(remote 선행 + local 신규 추가분) 유지, TTL 폐기·우선순위 재정렬·심볼 중복제거 금지
    """
    loc = local_q if isinstance(local_q, dict) else _default_queue_state()
    rem = remote_q if isinstance(remote_q, dict) else _default_queue_state()

    proc_ids: list[str] = []
    seen_p: set[str] = set()
    for src in (rem.get("processed_ids") or [], loc.get("processed_ids") or []):
        for pid in src:
            ps = str(pid or "").strip()
            if ps and ps not in seen_p:
                seen_p.add(ps)
                proc_ids.append(ps)
    proc_ids = proc_ids[-YT_CAPTURE_PROCESSED_HISTORY_MAX:]
    proc_set = set(proc_ids)

    merged_items: list[dict[str, Any]] = []
    seen_q: set[str] = set()
    for src in (rem.get("items") or [], loc.get("items") or []):
        for raw_it in src:
            ci = _sanitize_queue_item(raw_it)
            if not ci:
                continue
            qid = ci["queue_item_id"]
            if qid in proc_set or qid in seen_q:
                continue
            seen_q.add(qid)
            merged_items.append(ci)
    return {"items": merged_items, "processed_ids": proc_ids}


def enqueue_capture_item(
    symbol: str,
    created_at_ts: int | float,
    video_payload_ref: dict[str, Any] | None = None,
    queue_path: str = YT_CAPTURE_QUEUE_FILE,
) -> dict[str, Any] | None:
    """실시간 스캐너 신규 포착 확정 시 큐 끝에 FIFO 추가 (동일 심볼 재포착도 별도 queue_item_id로 유지)."""
    sym = str(symbol or "").upper().strip()
    if not sym:
        return None
    ts_int = int(to_float(created_at_ts, time.time()))
    dt_utc = datetime.fromtimestamp(ts_int, tz=timezone.utc)
    det_iso = dt_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    base_qid = f"{sym}_{dt_utc.strftime('%Y%m%dT%H%M%SZ')}"

    q_state = load_capture_queue(queue_path)
    existing_ids = {it["queue_item_id"] for it in q_state["items"]} | set(q_state["processed_ids"])
    qid = base_qid
    # 동일 에피소드(같은 created_at) 재호출은 멱등 처리, 단 별도 시점 동일 심볼은 그대로 추가
    ref_in = dict(video_payload_ref or {})
    ref_in.setdefault("created_at", ts_int)
    ref_in.setdefault("episode_key", f"{sym}_{ts_int}")
    if qid in existing_ids:
        # 이미 동일 시점 포착이 큐에 있으면 payload_ref 보강만 수행(중복 enqueue 방지)
        for idx_i, ex_it in enumerate(q_state["items"]):
            if ex_it["queue_item_id"] == qid:
                merged_ref = dict(ex_it.get("video_payload_ref") or {})
                merged_ref.update(ref_in)
                upd = _sanitize_queue_item(dict(ex_it, video_payload_ref=merged_ref))
                if upd:
                    q_state["items"][idx_i] = upd
                    save_capture_queue(q_state, queue_path)
                    return upd
        return None

    item = _sanitize_queue_item(
        {
            "queue_item_id": qid,
            "symbol": sym,
            "detected_at_utc": det_iso,
            "video_payload_ref": ref_in,
        }
    )
    if not item:
        return None
    q_state["items"].append(item)
    save_capture_queue(q_state, queue_path)
    return item


# =============================================================================
# 2. 유일한 사전 필터(SL / 무효화 자동 제외) & FIFO 최대 4종목 선별
# =============================================================================
def _is_episode_sl_or_invalidated(ep: dict[str, Any]) -> bool:
    if not isinstance(ep, dict):
        return False
    if bool(ep.get("sl_alerted")):
        return True
    if to_float(ep.get("sl_at"), 0.0) > 0:
        return True
    st_txt = str(ep.get("status") or ep.get("close_reason") or "").upper().strip()
    if st_txt in {"SL", "STOPPED", "STOP_LOSS", "INVALIDATED", "CANCELLED", "DELISTED"}:
        return True
    if bool(ep.get("closed_alerted")) and to_float(ep.get("realized_weighted_pct"), 0.0) < 0.0 and not bool(ep.get("tp1_hit")):
        return True
    return False


def is_queue_item_invalidated_or_sl(item: dict[str, Any], merged_state: dict[str, Any] | None) -> tuple[bool, str]:
    """
    대기 항목이 스캐너 추적 상태상 이미 손절(SL 도달) 또는 무효화 처리되었는지 정확히 판정.
    동일 심볼 재포착 보호를 위해 episode_key / created_at 기준으로 정확히 매칭한다.
    """
    if not isinstance(item, dict):
        return True, "invalid_item"
    if item.get("invalidated") is True:
        return True, "item_flag_invalidated"

    st = merged_state if isinstance(merged_state, dict) else {}
    sym = str(item.get("symbol") or "").upper().strip()
    ref = item.get("video_payload_ref") if isinstance(item.get("video_payload_ref"), dict) else {}
    ep_key = str(ref.get("episode_key") or "").strip()
    created_at = int(to_float(ref.get("created_at"), 0))

    episodes = st.get("signal_episodes") if isinstance(st.get("signal_episodes"), dict) else {}
    tracked = st.get("tracked") if isinstance(st.get("tracked"), dict) else {}

    # 1) 정확히 일치하는 episode_key 우선 조회
    cand_keys = []
    if ep_key:
        cand_keys.append(ep_key)
    if sym and created_at > 0:
        cand_keys.append(f"{sym}_{created_at}")

    for ck in cand_keys:
        ep = episodes.get(ck)
        if isinstance(ep, dict):
            if _is_episode_sl_or_invalidated(ep):
                return True, f"episode_sl:{ck}"
            return False, ""

    # 2) tracked[sym]의 created_at이 동일 포착 건과 일치하는 경우 확인
    tr = tracked.get(sym)
    if isinstance(tr, dict):
        tr_ts = int(to_float(tr.get("created_at"), 0))
        if created_at <= 0 or abs(tr_ts - created_at) <= 60:
            if _is_episode_sl_or_invalidated(tr):
                return True, f"tracked_sl:{sym}"
            return False, ""

    # 3) episodes 중 동일 심볼 & 근접 created_at(±60초) 검색
    if sym and created_at > 0:
        for ek, ep in episodes.items():
            if not isinstance(ep, dict):
                continue
            ep_sym = str(ep.get("symbol") or str(ek).split("_")[0]).upper().strip()
            ep_ts = int(to_float(ep.get("created_at"), 0))
            if ep_sym == sym and abs(ep_ts - created_at) <= 60:
                if _is_episode_sl_or_invalidated(ep):
                    return True, f"episode_ts_sl:{ek}"
                return False, ""

    # 주의: TTL 만료나 상태 미발견을 이유로 임의 폐기하지 않는다 (비폐기 원칙 준수)
    return False, ""


def select_batch_from_queue(
    queue_state: dict[str, Any],
    merged_state: dict[str, Any] | None,
    max_batch_size: int = YT_CAPTURE_MAX_BATCH_SIZE,
) -> dict[str, Any]:
    """
    대기 큐에서 유일한 사전 필터(SL/무효화)만 제외하고,
    나머지 유효 항목을 순수 FIFO 순서로 앞에서 최대 max_batch_size(4)개 선별한다.
    (TTL 폐기 금지 · 점수 재정렬 금지 · 동일 심볼 중복 제거 금지)
    """
    cap = max(1, int(max_batch_size or YT_CAPTURE_MAX_BATCH_SIZE))
    valid_items: list[dict[str, Any]] = []
    excluded_items: list[tuple[dict[str, Any], str]] = []

    for it in (queue_state.get("items") or []):
        is_bad, why = is_queue_item_invalidated_or_sl(it, merged_state)
        if is_bad:
            excluded_items.append((it, why))
            print(f"[YT 포착 큐 제외(SL/무효화)] {it.get('queue_item_id')} ({it.get('symbol')}): {why}")
        else:
            valid_items.append(it)

    selected = valid_items[:cap]
    remaining_after_batch = valid_items[cap:]
    return {
        "selected": selected,
        "remaining": remaining_after_batch,
        "valid_all": valid_items,
        "excluded": excluded_items,
    }


def commit_queue_after_batch(
    queue_state: dict[str, Any],
    *,
    excluded_ids: list[str] | tuple[str, ...] = (),
    completed_ids: list[str] | tuple[str, ...] = (),
    queue_path: str = YT_CAPTURE_QUEUE_FILE,
) -> dict[str, Any]:
    """업로드 성공(또는 수동 폴백 발송 완료) 후에만 완료/제외 ID를 큐에서 제거하고 저장."""
    drop_set = {str(x).strip() for x in list(excluded_ids) + list(completed_ids) if str(x).strip()}
    new_items = [it for it in (queue_state.get("items") or []) if str(it.get("queue_item_id") or "").strip() not in drop_set]
    proc = list(queue_state.get("processed_ids") or [])
    for qid in list(excluded_ids) + list(completed_ids):
        qs = str(qid or "").strip()
        if qs and qs not in proc:
            proc.append(qs)
    new_state = {
        "items": new_items,
        "processed_ids": proc[-YT_CAPTURE_PROCESSED_HISTORY_MAX:],
    }
    save_capture_queue(new_state, queue_path=queue_path)
    return new_state


# =============================================================================
# 3. 챕터 타임스탬프 · 3개국 .srt 누적 오프셋 병합 · MP4 FFmpeg Concat
# =============================================================================
def _hmsms_to_ms(hh: str, mm: str, ss: str, ms: str) -> int:
    return ((int(hh) * 3600 + int(mm) * 60 + int(ss)) * 1000) + int(ms)


def _ms_to_srt_ts(total_ms: int) -> str:
    ms_safe = max(0, int(round(total_ms)))
    total_s, ms = divmod(ms_safe, 1000)
    hh, rem = divmod(total_s, 3600)
    mm, ss = divmod(rem, 60)
    return f"{hh:02d}:{mm:02d}:{ss:02d},{ms:03d}"


def parse_srt_cues(srt_text: str) -> list[tuple[int, int, str]]:
    """SRT 문자열을 [(start_ms, end_ms, text), ...] 리스트로 파싱."""
    clean = str(srt_text or "").lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    blocks = re.split(r"\n\s*\n+", clean.strip())
    cues: list[tuple[int, int, str]] = []
    for blk in blocks:
        lines = [ln for ln in blk.split("\n") if ln.strip() != ""]
        if len(lines) < 2:
            continue
        time_idx = 0
        m = _SRT_TIME_RE.match(lines[0])
        if not m and len(lines) >= 3:
            time_idx = 1
            m = _SRT_TIME_RE.match(lines[1])
        if not m:
            continue
        t0 = _hmsms_to_ms(m.group(1), m.group(2), m.group(3), m.group(4))
        t1 = _hmsms_to_ms(m.group(5), m.group(6), m.group(7), m.group(8))
        txt = "\n".join(lines[time_idx + 1 :]).strip()
        if txt:
            cues.append((t0, max(t0 + 100, t1), txt))
    return cues


def merge_srt_texts_with_offsets(segment_srt_pairs: list[tuple[str, float]]) -> str:
    """
    [(srt_text_1, dur_sec_1), (srt_text_2, dur_sec_2), ...]를
    각 세그먼트 실제 누적 오프셋(ms)을 더해 하나의 연속 .srt 텍스트로 병합.
    """
    merged_blocks: list[str] = []
    cue_idx = 1
    cum_ms = 0
    for srt_txt, seg_dur_sec in (segment_srt_pairs or []):
        cues = parse_srt_cues(srt_txt)
        for t0_ms, t1_ms, body in cues:
            s_ms = cum_ms + t0_ms
            e_ms = cum_ms + t1_ms
            merged_blocks.append(f"{cue_idx}\n{_ms_to_srt_ts(s_ms)} --> {_ms_to_srt_ts(e_ms)}\n{body}\n")
            cue_idx += 1
        cum_ms += int(round(max(0.0, float(seg_dur_sec)) * 1000.0))
    return "\n".join(merged_blocks)


def build_pack_chapters(segment_specs: list[tuple[str, float]]) -> list[dict[str, Any]]:
    """
    [(base_coin, dur_sec), ...] -> 합본 챕터 타임스탬프 목록 생성.
    예: [{'t': 0.0, 'label': '$RUNE'}, {'t': 143.0, 'label': '$SOL'}, ...]
    """
    chapters: list[dict[str, Any]] = []
    cum_sec = 0.0
    for base_coin, dur_sec in (segment_specs or []):
        b = str(base_coin or "ALT").upper().strip()
        if b.endswith("USDT") and len(b) > 4:
            b = b[:-4]
        chapters.append({"t": round(cum_sec, 3), "label": f"${b}", "label_en": f"${b}"})
        cum_sec += max(0.0, float(dur_sec))
    return chapters


def concat_mp4_segments(segment_paths: list[str], out_mp4_path: str, cleanup_segments: bool = True) -> tuple[bool, str]:
    """
    1~4개 세그먼트 MP4를 ffmpeg concat으로 결합 후 임시 세그먼트 파일을 즉시 삭제(디스크 가드).
    """
    valid_segs = [p for p in (segment_paths or []) if p and os.path.exists(p) and os.path.getsize(p) > 0]
    if not valid_segs:
        return False, "no_valid_segments"

    parent = os.path.dirname(os.path.abspath(out_mp4_path))
    if parent:
        os.makedirs(parent, exist_ok=True)

    try:
        if len(valid_segs) == 1:
            if os.path.abspath(valid_segs[0]) != os.path.abspath(out_mp4_path):
                shutil.copyfile(valid_segs[0], out_mp4_path)
            return True, ""

        if not shutil.which("ffmpeg"):
            return False, "ffmpeg_not_installed"

        list_txt = f"{out_mp4_path}.concat.txt"
        try:
            with open(list_txt, "w", encoding="utf-8", newline="\n") as lf:
                for sp in valid_segs:
                    abs_sp = os.path.abspath(sp).replace("\\", "/").replace("'", "'\\''")
                    lf.write(f"file '{abs_sp}'\n")

            # 1차: 무손실 초고속 stream copy (-c copy)
            cmd_copy = [
                "ffmpeg", "-y", "-loglevel", "error",
                "-f", "concat", "-safe", "0", "-i", list_txt,
                "-c", "copy", "-movflags", "+faststart",
                out_mp4_path,
            ]
            r1 = subprocess.run(cmd_copy, capture_output=True, text=True, timeout=300)
            if r1.returncode == 0 and os.path.exists(out_mp4_path) and os.path.getsize(out_mp4_path) > 1024:
                return True, ""

            # 2차 안전 폴백: 스트림 파라미터 미세 차이 시 경량 재인코딩 결합
            cmd_re = [
                "ffmpeg", "-y", "-loglevel", "error",
                "-f", "concat", "-safe", "0", "-i", list_txt,
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                "-pix_fmt", "yuv420p", "-r", "30",
                "-c:a", "aac", "-b:a", "128k", "-ar", "48000",
                "-movflags", "+faststart",
                out_mp4_path,
            ]
            r2 = subprocess.run(cmd_re, capture_output=True, text=True, timeout=600)
            if r2.returncode == 0 and os.path.exists(out_mp4_path) and os.path.getsize(out_mp4_path) > 1024:
                return True, ""
            return False, (r2.stderr or r1.stderr or "ffmpeg_concat_failed")[:240]
        finally:
            try:
                if os.path.exists(list_txt):
                    os.remove(list_txt)
            except Exception:
                pass
    finally:
        if cleanup_segments:
            out_abs = os.path.abspath(out_mp4_path)
            for sp in valid_segs:
                try:
                    if os.path.abspath(sp) != out_abs and os.path.exists(sp):
                        os.remove(sp)
                except Exception:
                    pass


def ensure_mp4_under_max_bytes(
    mp4_path: str,
    total_sec: float,
    max_bytes: int = X_CAPTURE_TELEGRAM_MAX_BYTES,
) -> tuple[bool, str]:
    """
    텔레그램 sendVideo 49.5MB 제한 대비 안전 용량 가드:
    - max_bytes(기본 46MB) 이하이면 재인코딩 없이 즉시 통과(CPU 0)
    - 초과 시 목표 비트레이트로 경량 libx264 재인코딩하여 제자리 교체
    """
    if not mp4_path or not os.path.exists(mp4_path):
        return False, "file_missing"
    cur_sz = os.path.getsize(mp4_path)
    if cur_sz <= 0:
        return False, "empty_file"
    limit_b = max(1024 * 1024, int(max_bytes or X_CAPTURE_TELEGRAM_MAX_BYTES))
    if cur_sz <= limit_b:
        return True, ""
    if not shutil.which("ffmpeg"):
        return False, "ffmpeg_not_installed"

    dur = max(10.0, float(total_sec or 0.0))
    target_bytes = int(limit_b * 0.90)
    total_kbps = int((target_bytes * 8) / dur / 1000)
    audio_kbps = 96 if total_kbps < 900 else 128
    video_kbps = max(350, total_kbps - audio_kbps)
    tmp_out = f"{mp4_path}.tgfit.mp4"
    try:
        cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            "-i", mp4_path,
            "-c:v", "libx264", "-preset", "veryfast",
            "-b:v", f"{video_kbps}k",
            "-maxrate", f"{int(video_kbps * 1.15)}k",
            "-bufsize", f"{int(video_kbps * 2)}k",
            "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", f"{audio_kbps}k", "-ar", "48000",
            "-movflags", "+faststart",
            tmp_out,
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        if res.returncode == 0 and os.path.exists(tmp_out) and 1024 < os.path.getsize(tmp_out) <= limit_b:
            os.replace(tmp_out, mp4_path)
            return True, "reencoded"
        return False, (res.stderr or "reencode_size_exceeded")[:240]
    except Exception as exc:
        return False, youtube_uploader.sanitize_log(exc)[:240]
    finally:
        try:
            if os.path.exists(tmp_out):
                os.remove(tmp_out)
        except Exception:
            pass


def run_x_capture_pack_if_ready(
    merged_state: dict[str, Any] | None,
    *,
    queue_path: str | None = None,
    pack_size: int | None = None,
    notif_mod=None,
    allow_synthetic_candles: bool = False,
) -> dict[str, Any]:
    """
    X(트위터 프리미엄) 2종목 풀타임 합본 즉시 발송 엔진:
    - state/x_capture_queue.json에서 SL/무효화 항목만 자동 제외하고 순수 FIFO 유지
    - 유효 종목 수가 pack_size(기본 2) 미만이면 대기 유지 (SL 제외분만 반영)
    - 유효 종목 수가 pack_size 이상이면 즉시 앞 pack_size개를 1편 풀타임 합본으로 렌더링·결합하여
      텔레그램(대표 썸네일 + X 합본 버튼 영상 + Rumble/YouTube 1탭 복사)으로 발송하고,
      영상 전송 성공 시에만 해당 queue_item_id를 큐에서 제거한다.
    """
    from video_signal_v2 import (
        generate_signal_chart_video_bytes_v2,
        render_v2_signal_thumbnail_png,
    )

    eff_q_path = str(queue_path or getattr(cfg, "X_CAPTURE_QUEUE_FILE", X_CAPTURE_QUEUE_FILE))
    eff_pack_size = max(1, int(pack_size if pack_size is not None else getattr(cfg, "X_CAPTURE_PACK_SIZE", X_CAPTURE_PACK_SIZE)))
    eff_max_bytes = int(getattr(cfg, "X_CAPTURE_TELEGRAM_MAX_BYTES", X_CAPTURE_TELEGRAM_MAX_BYTES) or X_CAPTURE_TELEGRAM_MAX_BYTES)

    q_state = load_capture_queue(queue_path=eff_q_path)
    if not q_state.get("items"):
        return {
            "ok": True,
            "sent_packs": 0,
            "waiting_count": 0,
            "excluded_count": 0,
            "completed_ids": [],
            "rendered_meta_by_sym": {},
        }

    st_ref = merged_state if isinstance(merged_state, dict) else {}
    sel_all = select_batch_from_queue(
        q_state,
        st_ref,
        max_batch_size=max(eff_pack_size, len(q_state.get("items") or []), 1),
    )
    pending_excluded = [it["queue_item_id"] for it, _ in sel_all["excluded"]]
    excluded_total = len(pending_excluded)
    valid_all = list(sel_all["valid_all"])

    if len(valid_all) < eff_pack_size:
        if pending_excluded:
            commit_queue_after_batch(q_state, excluded_ids=pending_excluded, completed_ids=[], queue_path=eff_q_path)
        if valid_all:
            wait_syms = ", ".join(str(x.get("symbol") or "") for x in valid_all)
            print(f"[X 포착 {eff_pack_size}종목 합본] 대기 {len(valid_all)}/{eff_pack_size}종목 ({wait_syms}) — 추가 포착 대기")
        return {
            "ok": True,
            "sent_packs": 0,
            "waiting_count": len(valid_all),
            "excluded_count": excluded_total,
            "completed_ids": [],
            "rendered_meta_by_sym": {},
        }

    ntf = notif_mod or notifier
    sent_packs = 0
    all_completed_ids: list[str] = []
    rendered_meta_by_sym: dict[str, dict[str, Any]] = {}

    while len(valid_all) >= eff_pack_size:
        batch = valid_all[:eff_pack_size]
        batch_ids = [it["queue_item_id"] for it in batch]
        with tempfile.TemporaryDirectory(prefix="x_pack_") as tmpdir:
            seg_mp4_paths: list[str] = []
            seg_specs: list[tuple[str, float]] = []
            pack_meta_items: list[dict[str, Any]] = []
            pack_rendered_meta: dict[str, dict[str, Any]] = {}
            lead_thumb_bytes = b""
            vid_w, vid_h = 1920, 1080
            render_failed = False

            for idx_it, q_item in enumerate(batch):
                res_dict = _build_res_dict_for_queue_item(q_item, st_ref)
                sym = res_dict["symbol"]
                base = res_dict["base_coin"]
                print(f"[X {eff_pack_size}종목 합본 렌더링 {idx_it + 1}/{eff_pack_size}] {sym} ({q_item['queue_item_id']})")
                v2_out = generate_signal_chart_video_bytes_v2(
                    res_dict,
                    lang="en",
                    out_root=tmpdir,
                    allow_synthetic_candles=allow_synthetic_candles,
                    include_mla_zip=False,
                    yt_direct_upload=False,
                )
                if not isinstance(v2_out, dict) or not v2_out.get("video"):
                    print(f"[X {eff_pack_size}종목 합본 경고] {sym} 렌더링 실패 — 큐 항목 보존 후 다음 회차 재시도")
                    render_failed = True
                    break

                seg_p = os.path.join(tmpdir, f"xseg_{idx_it:02d}_{base.lower()}.mp4")
                with open(seg_p, "wb") as sf:
                    sf.write(v2_out["video"])
                actual_dur = float(probe_audio_duration_sec(seg_p, default_sec=to_float(v2_out.get("duration"), 104.0)))
                seg_mp4_paths.append(seg_p)
                seg_specs.append((base, actual_dur))
                if idx_it == 0:
                    vid_w = int(to_float(v2_out.get("width"), 1920))
                    vid_h = int(to_float(v2_out.get("height"), 1080))

                eff_res = dict(v2_out.get("res_effective") or res_dict)
                rec_loaded: dict[str, Any] = {}
                rec_path = str(v2_out.get("recipe_path") or "")
                if rec_path and os.path.exists(rec_path):
                    try:
                        with open(rec_path, "r", encoding="utf-8") as rf:
                            loaded_obj = json.load(rf)
                        if isinstance(loaded_obj, dict):
                            rec_loaded = loaded_obj
                    except Exception:
                        rec_loaded = {}

                if not lead_thumb_bytes:
                    if v2_out.get("thumb_bytes"):
                        lead_thumb_bytes = v2_out["thumb_bytes"]
                    elif callable(render_v2_signal_thumbnail_png):
                        cand_thumb = os.path.join(tmpdir, f"xpack_thumb_{idx_it:02d}.png")
                        if render_v2_signal_thumbnail_png(eff_res, v2_out, cand_thumb, rec_meta=rec_loaded) and os.path.exists(cand_thumb):
                            with open(cand_thumb, "rb") as tf:
                                lead_thumb_bytes = tf.read()

                disp_tps_clean = [
                    {k: v for k, v in lv.items() if k != "yScaled"}
                    for lv in (v2_out.get("display_tps") or res_dict.get("display_tps") or [])
                    if isinstance(lv, dict)
                ]
                pack_rendered_meta[sym] = {
                    "created_at": int(to_float(res_dict.get("created_at"), 0)),
                    "display_tps": disp_tps_clean,
                    "video_duration_sec": round(actual_dur, 3),
                    "video_measured_durs": dict(v2_out.get("measured_durs") or {}),
                }
                pack_meta_items.append(
                    {
                        **eff_res,
                        "symbol": sym,
                        "base_coin": base,
                        "display_tps": disp_tps_clean,
                        "chapters": rec_loaded.get("chapters") or [],
                    }
                )

            if render_failed or len(seg_mp4_paths) < eff_pack_size:
                if pending_excluded:
                    q_state = commit_queue_after_batch(q_state, excluded_ids=pending_excluded, completed_ids=[], queue_path=eff_q_path)
                    pending_excluded = []
                break

            slug = "_".join(re.sub(r"[^a-z0-9]+", "", b.lower()) or "alt" for b, _ in seg_specs[:4])
            pack_mp4_path = os.path.join(tmpdir, f"bcs_x_{len(seg_specs)}pack_{slug}.mp4")
            ok_cat, err_cat = concat_mp4_segments(seg_mp4_paths, pack_mp4_path, cleanup_segments=True)
            if not ok_cat:
                print(f"[X {eff_pack_size}종목 합본 결합 실패] {err_cat} — 큐 항목 보존")
                if pending_excluded:
                    q_state = commit_queue_after_batch(q_state, excluded_ids=pending_excluded, completed_ids=[], queue_path=eff_q_path)
                    pending_excluded = []
                break

            total_dur_sec = sum(d for _, d in seg_specs)
            ok_sz, err_sz = ensure_mp4_under_max_bytes(pack_mp4_path, total_dur_sec, max_bytes=eff_max_bytes)
            if not ok_sz and os.path.exists(pack_mp4_path) and os.path.getsize(pack_mp4_path) >= int(49.5 * 1024 * 1024):
                print(f"[X {eff_pack_size}종목 합본 용량 압축 실패] {err_sz} — 큐 항목 보존")
                if pending_excluded:
                    q_state = commit_queue_after_batch(q_state, excluded_ids=pending_excluded, completed_ids=[], queue_path=eff_q_path)
                    pending_excluded = []
                break

            pack_bytes = Path(pack_mp4_path).read_bytes()
            pack_chapters = build_pack_chapters(seg_specs) if len(seg_specs) > 1 else (pack_meta_items[0].get("chapters") or [])
            tg_bundle = build_v2_telegram_pack_bundle(
                pack_meta_items,
                duration_sec=total_dur_sec,
                chapters=pack_chapters,
            )

            tickers_lbl = " · ".join(f"${b}" for b, _ in seg_specs)
            if lead_thumb_bytes and callable(getattr(ntf, "send_telegram_photo_with_caption", None)):
                ntf.send_telegram_photo_with_caption(
                    lead_thumb_bytes,
                    caption_text=f"🖼️ [{tickers_lbl} {len(seg_specs)}종목 합본 대표 썸네일] X·럼블 공용 영문 (하트 황소봇)",
                )

            btn_lbl = (
                f"🚀 X(트위터)에 {len(seg_specs)}종목 영문 원문 입력하기 (해시태그 ≤2)"
                if len(seg_specs) >= 2
                else "🚀 X(트위터)에 영문 원문 입력하기 (해시태그 ≤2)"
            )
            x_markup = build_x_intent_reply_markup(tg_bundle["x_post_en"], button_label=btn_lbl)
            vid_res = ntf.send_telegram_video_with_caption(
                pack_bytes,
                caption_text=tg_bundle["video_caption_ko"],
                filename=os.path.basename(pack_mp4_path),
                width=vid_w,
                height=vid_h,
                duration=int(round(total_dur_sec)),
                reply_markup=x_markup,
            )
            vid_ok = True if vid_res is None else bool(vid_res)
            if not vid_ok:
                print(f"[X {eff_pack_size}종목 합본 전송 실패] {tickers_lbl} — 큐 항목 보존 후 다음 회차 재시도")
                if pending_excluded:
                    q_state = commit_queue_after_batch(q_state, excluded_ids=pending_excluded, completed_ids=[], queue_path=eff_q_path)
                    pending_excluded = []
                break

            if callable(getattr(ntf, "send_telegram_single", None)):
                ntf.send_telegram_single(tg_bundle["unified_guide_ko_html"], parse_mode="HTML")

            q_state = commit_queue_after_batch(
                q_state,
                excluded_ids=pending_excluded,
                completed_ids=batch_ids,
                queue_path=eff_q_path,
            )
            pending_excluded = []
            sent_packs += 1
            all_completed_ids.extend(batch_ids)
            rendered_meta_by_sym.update(pack_rendered_meta)
            valid_all = valid_all[eff_pack_size:]
            print(f"[X {eff_pack_size}종목 합본 발송 완료] {tickers_lbl} (잔여 대기 {len(valid_all)}종목)")

    return {
        "ok": True,
        "sent_packs": sent_packs,
        "waiting_count": len(valid_all),
        "excluded_count": excluded_total,
        "completed_ids": all_completed_ids,
        "rendered_meta_by_sym": rendered_meta_by_sym,
    }


# =============================================================================
# 4. 6시간 마감 합본 배치 메인 실행 (렌더링 -> 합본 -> YouTube 업로드 / 폴백 -> 큐 커밋)
# =============================================================================
def _build_res_dict_for_queue_item(item: dict[str, Any], merged_state: dict[str, Any]) -> dict[str, Any]:
    sym = str(item.get("symbol") or "").upper().strip()
    ref = item.get("video_payload_ref") if isinstance(item.get("video_payload_ref"), dict) else {}
    ep_key = str(ref.get("episode_key") or "").strip()
    created_at = int(to_float(ref.get("created_at"), 0))

    # 상태 파일에서 최신 정보 보강하되 ref 값을 우선 보존
    st_ep = {}
    episodes = merged_state.get("signal_episodes") if isinstance(merged_state.get("signal_episodes"), dict) else {}
    tracked = merged_state.get("tracked") if isinstance(merged_state.get("tracked"), dict) else {}
    if ep_key and isinstance(episodes.get(ep_key), dict):
        st_ep = dict(episodes[ep_key])
    elif sym and created_at > 0 and isinstance(episodes.get(f"{sym}_{created_at}"), dict):
        st_ep = dict(episodes[f"{sym}_{created_at}"])
    elif isinstance(tracked.get(sym), dict):
        st_ep = dict(tracked[sym])

    merged = dict(st_ep)
    merged.update(ref)
    merged["symbol"] = sym
    base = sym[:-4] if sym.endswith("USDT") and len(sym) > 4 else sym
    merged["base_coin"] = str(merged.get("base_coin") or base).upper()
    px = to_float(merged.get("entry_price") or merged.get("price"), 1.0)
    merged["price"] = px if px > 0 else 1.0
    merged["entry_price"] = merged["price"]
    if created_at > 0:
        merged["created_at"] = created_at
    return merged


def _kst_window_label(now_dt: datetime | None = None) -> tuple[str, str]:
    dt_kst = (now_dt or datetime.now(tz=KST)).astimezone(KST)
    h = dt_kst.hour
    slot_h = (h // 6) * 6
    slot_key = dt_kst.strftime(f"%Y%m%d_{slot_h:02d}KST")
    label = dt_kst.strftime(f"%Y-%m-%d {slot_h:02d}:00 KST")
    return slot_key, label


def has_slot_already_uploaded(quota_state: dict[str, Any] | None, slot_key: str) -> str | None:
    """동일 6시간 KST 마감 슬롯(CAPTURE_YYYYMMDD_HHKST_*)에서 이미 업로드 완료된 이력이 있는지 확인."""
    sk = str(slot_key or "").strip()
    if not sk or not isinstance(quota_state, dict):
        return None
    prefix = f"CAPTURE_{sk}_"
    for raw_k in (quota_state.get("uploaded_keys") or []):
        ks = str(raw_k or "").strip()
        if ks.startswith(prefix):
            return ks
    return None


def run_capture_batch(
    *,
    queue_path: str = YT_CAPTURE_QUEUE_FILE,
    quota_state_path: str = youtube_uploader.YT_QUOTA_STATE_FILE,
    max_batch_size: int = YT_CAPTURE_MAX_BATCH_SIZE,
    now_dt: datetime | None = None,
    force_enable: bool = False,
    allow_synthetic_candles: bool = False,
    notif_mod=None,
) -> dict[str, Any]:
    """6시간 마감 YouTube 포착 합본 배치 실행."""
    from weekly_report import load_merged_state_readonly
    from video_signal_v2 import generate_signal_chart_video_bytes_v2

    merged_state = load_merged_state_readonly()
    q_state = load_capture_queue(queue_path=queue_path)
    sel = select_batch_from_queue(q_state, merged_state, max_batch_size=max_batch_size)
    excluded_ids = [it["queue_item_id"] for it, _ in sel["excluded"]]
    selected_items = sel["selected"]
    remaining_items = sel["remaining"]

    # 유효 종목 0개: SL 제외 항목만 큐에서 정리하고 0유닛 즉시 종료
    if not selected_items:
        if excluded_ids:
            commit_queue_after_batch(q_state, excluded_ids=excluded_ids, completed_ids=[], queue_path=queue_path)
        print(f"[YT 6H 합본 배치] 대기 유효 종목 0개 (SL 제외 {len(excluded_ids)}건) -> 렌더링·업로드 스킵(0유닛)")
        return {
            "ok": True,
            "skipped": True,
            "reason": "empty_queue",
            "selected_count": 0,
            "excluded_count": len(excluded_ids),
            "carried_over_count": 0,
        }

    # 사전 할당량 체크(포착 합본 일 4편 상한 / 전체 7편 / 9,200유닛) -> 렌더링 낭비 방지
    enabled = bool(force_enable) or youtube_uploader.is_yt_auto_upload_enabled()
    slot_key, win_label = _kst_window_label(now_dt)
    if not enabled:
        print(
            f"[YT 6H 합본 배치] YT_AUTO_UPLOAD_ENABLED=false -> 대기 큐 {len(sel['valid_all'])}건 보존 "
            f"(SL 제외 {len(excluded_ids)}건만 반영)"
        )
        if excluded_ids:
            commit_queue_after_batch(q_state, excluded_ids=excluded_ids, completed_ids=[], queue_path=queue_path)
        return {
            "ok": True,
            "skipped": True,
            "reason": "auto_upload_disabled",
            "selected_count": len(selected_items),
            "excluded_count": len(excluded_ids),
            "carried_over_count": len(remaining_items),
        }

    # 동일 6시간 KST 마감 슬롯 중복 업로드 방지 가드 (수동 강제 테스트 force_enable 제외)
    if not force_enable:
        q_quota = youtube_uploader.load_yt_quota_state(state_path=quota_state_path, now_dt=now_dt)
        prev_slot_key = has_slot_already_uploaded(q_quota, slot_key)
        if prev_slot_key:
            print(
                f"[YT 6H 합본 배치 중복 차단] 동일 6시간 마감 슬롯({slot_key}) 이미 업로드 완료({prev_slot_key}) "
                f"-> 대기 큐 {len(sel['valid_all'])}건 다음 슬롯 이월 (SL 제외 {len(excluded_ids)}건만 반영)"
            )
            if excluded_ids:
                commit_queue_after_batch(q_state, excluded_ids=excluded_ids, completed_ids=[], queue_path=queue_path)
            return {
                "ok": True,
                "skipped": True,
                "reason": f"slot_already_uploaded:{slot_key}",
                "existing_upload_key": prev_slot_key,
                "selected_count": 0,
                "excluded_count": len(excluded_ids),
                "carried_over_count": len(sel["valid_all"]),
            }

    with tempfile.TemporaryDirectory(prefix="yt_pack_") as tmpdir:
        seg_mp4_paths: list[str] = []
        seg_specs: list[tuple[str, float]] = []
        seg_srts_by_lang: dict[str, list[tuple[str, float]]] = {bcp: [] for bcp in YT_SUBTITLE_LOCALES}
        pack_meta_items: list[dict[str, Any]] = []
        lead_thumb_path = ""
        completed_ids: list[str] = []

        for idx_it, q_item in enumerate(selected_items):
            res_dict = _build_res_dict_for_queue_item(q_item, merged_state)
            sym = res_dict["symbol"]
            base = res_dict["base_coin"]
            print(f"[YT 6H 합본 렌더링 {idx_it + 1}/{len(selected_items)}] {sym} ({q_item['queue_item_id']})")
            v2_out = generate_signal_chart_video_bytes_v2(
                res_dict,
                lang="en",
                out_root=tmpdir,
                allow_synthetic_candles=allow_synthetic_candles,
                include_mla_zip=False,
                yt_direct_upload=False,
            )
            if not v2_out or not v2_out.get("video"):
                print(f"[YT 6H 합본 경고] {sym} 렌더링 실패 — 항목을 큐에 유지합니다.")
                continue

            seg_p = os.path.join(tmpdir, f"seg_{idx_it:02d}_{base.lower()}.mp4")
            with open(seg_p, "wb") as sf:
                sf.write(v2_out["video"])
            actual_dur = float(probe_audio_duration_sec(seg_p, default_sec=to_float(v2_out.get("duration"), 104.0)))
            seg_mp4_paths.append(seg_p)
            seg_specs.append((base, actual_dur))
            completed_ids.append(q_item["queue_item_id"])

            if not lead_thumb_path and v2_out.get("thumb_bytes"):
                lead_thumb_path = os.path.join(tmpdir, "pack_thumb.png")
                with open(lead_thumb_path, "wb") as tf:
                    tf.write(v2_out["thumb_bytes"])

            # 레시피에서 3개국(es, pt-BR, ja) SRT 텍스트 추출
            rec_path = str(v2_out.get("recipe_path") or "")
            rec_loaded = {}
            if rec_path and os.path.exists(rec_path):
                try:
                    with open(rec_path, "r", encoding="utf-8") as rf:
                        rec_loaded = json.load(rf)
                except Exception:
                    rec_loaded = {}
            segs_list = list(rec_loaded.get("segments") or [])
            for bcp in YT_SUBTITLE_LOCALES:
                ikey = yt_bcp47_to_internal_key(bcp)
                srt_txt = build_srt_text_from_segments(segs_list, lang=ikey) if segs_list else ""
                seg_srts_by_lang[bcp].append((srt_txt, actual_dur))

            pack_meta_items.append(
                {
                    **res_dict,
                    "display_tps": v2_out.get("display_tps") or res_dict.get("display_tps") or [],
                    "chapters": rec_loaded.get("chapters") or [],
                }
            )

        if not seg_mp4_paths:
            if excluded_ids:
                commit_queue_after_batch(q_state, excluded_ids=excluded_ids, completed_ids=[], queue_path=queue_path)
            return {
                "ok": False,
                "skipped": False,
                "reason": "all_segments_render_failed",
                "selected_count": len(selected_items),
                "excluded_count": len(excluded_ids),
                "carried_over_count": len(remaining_items),
            }

        # 세그먼트 MP4 결합 + 임시 세그먼트 파일 즉시 삭제 (디스크 가드)
        pack_mp4_path = os.path.join(tmpdir, f"bcs_capture_pack_{slot_key}.mp4")
        ok_cat, err_cat = concat_mp4_segments(seg_mp4_paths, pack_mp4_path, cleanup_segments=True)
        if not ok_cat:
            print(f"[YT 6H 합본 결합 실패] {err_cat} — 큐 항목 유실 방지를 위해 유지합니다.")
            return {
                "ok": False,
                "skipped": False,
                "reason": f"concat_failed:{err_cat}",
                "selected_count": len(selected_items),
                "excluded_count": len(excluded_ids),
                "carried_over_count": len(remaining_items),
            }

        # 3개국 .srt 누적 오프셋 병합 파일 생성
        merged_srt_paths: dict[str, str] = {}
        for bcp in YT_SUBTITLE_LOCALES:
            merged_txt = merge_srt_texts_with_offsets(seg_srts_by_lang[bcp])
            if merged_txt.strip():
                ikey = yt_bcp47_to_internal_key(bcp)
                sp = os.path.join(tmpdir, f"sub_{ikey}.srt")
                with open(sp, "w", encoding="utf-8", newline="\n") as sf:
                    sf.write(merged_txt)
                merged_srt_paths[bcp] = sp

        # 합본 챕터 & 14개국/9개국 다국어 메타 JSON 생성
        pack_chapters = build_pack_chapters(seg_specs) if len(seg_specs) > 1 else (pack_meta_items[0].get("chapters") or [])
        yt_mode = youtube_uploader.get_yt_locale_mode()
        active_locs = get_active_yt_localization_locales(yt_mode)
        meta_by_lang = build_capture_pack_youtube_meta_dict(
            pack_meta_items,
            pack_chapters,
            langs=["en"] + list(active_locs),
            window_label=win_label,
        )
        lead_sym = pack_meta_items[0]["symbol"] if len(pack_meta_items) == 1 else f"PACK{len(pack_meta_items)}_{'_'.join(b for b, _ in seg_specs)}"
        raw_upload_key = f"CAPTURE_{slot_key}_{'_'.join(completed_ids)}"
        if len(raw_upload_key) > 120:
            key_hash = hashlib.sha1("|".join(completed_ids).encode("utf-8")).hexdigest()[:8]
            upload_key = f"{raw_upload_key[:111]}_{key_hash}"
        else:
            upload_key = raw_upload_key
        payload = build_youtube_meta_i18n_json_payload(
            upload_key=upload_key,
            symbol=lead_sym,
            video_path=pack_mp4_path,
            thumbnail_path=lead_thumb_path,
            meta_by_lang=meta_by_lang,
            subtitle_paths_by_lang=merged_srt_paths,
            locale_mode=yt_mode,
            category_id="27",
            upload_category="capture",
        )
        meta_json_p = write_youtube_meta_i18n_json(payload, os.path.join(tmpdir, "youtube_meta_i18n.json"))

        yt_res = youtube_uploader.upload_from_meta_json(
            meta_json_p,
            quota_state_path=quota_state_path,
            notif_mod=notif_mod,
            cleanup_temp_files=True,
            now_dt=now_dt,
            force_enable=force_enable,
        )

        # 업로드 성공 또는 수동 폴백 보고 완료 후에만 큐에서 제거 (유실 방지)
        fallback_notified = False
        if not yt_res.get("ok") and yt_res.get("fallback"):
            ntf = notif_mod or notifier
            send_fn = getattr(ntf, "send_telegram_single", None)
            if callable(send_fn):
                coins_lbl = ", ".join(f"${b}" for b, _ in seg_specs)
                en_title = (meta_by_lang.get("en") or {}).get("title") or ""
                en_desc = (meta_by_lang.get("en") or {}).get("description") or ""
                fallback_notified = bool(
                    send_fn(
                        f"📦 <b>[6H 합본 YouTube 수동 폴백 안내]</b> ({win_label})\n"
                        f"• 포함 종목({len(seg_specs)}종): {coins_lbl}\n"
                        f"• 잔여 이월 대기: {len(remaining_items)}종\n"
                        f"• 제목: <code>{en_title}</code>\n"
                        f"<pre>{en_desc[:2400]}</pre>",
                        parse_mode="HTML",
                    )
                )

        if yt_res.get("ok") or fallback_notified:
            commit_queue_after_batch(
                q_state,
                excluded_ids=excluded_ids,
                completed_ids=completed_ids,
                queue_path=queue_path,
            )
            print(
                f"[YT 6H 합본 배치 완료] 처리 {len(completed_ids)}종, SL제외 {len(excluded_ids)}종, "
                f"다음 시간대 이월 {len(remaining_items)}종"
            )
        elif excluded_ids:
            commit_queue_after_batch(q_state, excluded_ids=excluded_ids, completed_ids=[], queue_path=queue_path)

        return {
            "ok": bool(yt_res.get("ok")),
            "fallback_notified": fallback_notified,
            "yt_result": yt_res,
            "selected_count": len(selected_items),
            "completed_ids": completed_ids,
            "excluded_count": len(excluded_ids),
            "carried_over_count": len(remaining_items),
        }


def main():
    parser = argparse.ArgumentParser(description="6-Hour YouTube Capture Pack Batch Uploader (Max 6 Coins FIFO)")
    parser.add_argument("--max-items", type=int, default=YT_CAPTURE_MAX_BATCH_SIZE, help="Max coins per pack (default 6)")
    parser.add_argument("--force-enable", action="store_true", help="Force-enable YouTube API upload (for isolated test)")
    parser.add_argument("--synthetic", action="store_true", help="Allow synthetic candles if exchange fetch unavailable")
    args = parser.parse_args()

    res = run_capture_batch(
        max_batch_size=args.max_items,
        force_enable=bool(args.force_enable),
        allow_synthetic_candles=bool(args.synthetic),
    )
    print(f"[youtube_capture_batch] 결과: {youtube_uploader.sanitize_log(json.dumps(res, ensure_ascii=False, default=str))}")


if __name__ == "__main__":
    main()
