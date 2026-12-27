import os
import math
import time
import shutil
import asyncio
import threading
import subprocess
import numpy as np

from config import to_float
from video_assets_3d import (
    _write_stereo_wav,
    generate_sfx_pack,
    probe_audio_duration_sec,
)

EQ_BULL_CUTE = (
    "equalizer=f=240:t=q:w=1.2:g=2.0,"
    "equalizer=f=3500:t=q:w=1.4:g=2.5,"
    "acompressor=threshold=-16dB:ratio=2.5:attack=10:release=80"
)
_EDGE_TTS_SEM = threading.Semaphore(4)


def generate_bull_snort_sfx(out_wav, sr=48000):
    """0.40초 귀여운 황소 콧김(Snort) WAV 효과음 직접 합성 (외부 오디션 모듈 의존 제거)."""
    dur = 0.40
    n = int(sr * dur)
    t = np.linspace(0.0, dur, n, endpoint=False)
    rng = np.random.default_rng(7)
    noise = rng.normal(0.0, 1.0, n)
    diff_noise = np.convolve(noise, [0.55, -0.35, 0.20, -0.10], mode="same")
    env = (
        np.exp(-((t - 0.11) ** 2) / (2 * 0.042 ** 2))
        + 0.72 * np.exp(-((t - 0.27) ** 2) / (2 * 0.046 ** 2))
    )
    grunt = 0.22 * np.sin(2.0 * np.pi * 135.0 * t) * env
    snort = (0.34 * diff_noise * env + grunt) * 0.55
    _write_stereo_wav(out_wav, snort, snort, sr=sr)
    return out_wav

VIDEO_W_16X9 = 1920
VIDEO_H_16X9 = 1080
DEFAULT_OUT_FPS = 30

# 확정 10개 로케일 황소봇 보이스 프로필 (Tier 0~3 표준 로케일 + zh-TW 번체 전용 · es-MX / ar-SA 고정)
MLA_VOICE_PROFILES = {
    "en": {
        "lang": "en",
        "locale": "en-US",
        "voice": "en-US-AnaNeural",
        "rate": "+6%",
        "pitch": "-4Hz",
        "dub_eq": EQ_BULL_CUTE,
        "fallback": ["en-US-RogerNeural", "en-US-AriaNeural"],
        "gtts_lang": "en",
    },
    "ko": {
        "lang": "ko",
        "locale": "ko-KR",
        "voice": "ko-KR-SunHiNeural",
        "rate": "+8%",
        "pitch": "+10Hz",
        "dub_eq": EQ_BULL_CUTE,
        "fallback": ["ko-KR-InJoonNeural"],
        "gtts_lang": "ko",
    },
    "ja": {
        "lang": "ja",
        "locale": "ja-JP",
        "voice": "ja-JP-NanamiNeural",
        "rate": "+8%",
        "pitch": "+16Hz",
        "dub_eq": EQ_BULL_CUTE,
        "fallback": ["ja-JP-KeitaNeural"],
        "gtts_lang": "ja",
    },
    "de": {
        "lang": "de",
        "locale": "de-DE",
        "voice": "de-DE-GiselaNeural",
        "rate": "+6%",
        "pitch": "+0Hz",
        "dub_eq": EQ_BULL_CUTE,
        "fallback": ["de-DE-KatjaNeural", "de-DE-AmalaNeural"],
        "gtts_lang": "de",
    },
    "zh_tw": {
        "lang": "zh_tw",
        "locale": "zh-TW",
        "voice": "zh-TW-HsiaoChenNeural",
        "rate": "+8%",
        "pitch": "+10Hz",
        "dub_eq": EQ_BULL_CUTE,
        "fallback": ["zh-TW-HsiaoYuNeural"],
        "gtts_lang": "zh-TW",
    },
    "es": {
        "lang": "es",
        "locale": "es-MX",
        "voice": "es-MX-DaliaNeural",
        "rate": "+6%",
        "pitch": "+4Hz",
        "dub_eq": EQ_BULL_CUTE,
        "fallback": ["es-MX-JorgeNeural", "es-US-PalomaNeural"],
        "gtts_lang": "es",
    },
    "ar": {
        "lang": "ar",
        "locale": "ar-SA",
        "voice": "ar-SA-ZariyahNeural",
        "rate": "+4%",
        "pitch": "+2Hz",
        "dub_eq": EQ_BULL_CUTE,
        "fallback": ["ar-SA-HamedNeural", "ar-AE-FatimaNeural"],
        "gtts_lang": "ar",
    },
    "fr": {
        "lang": "fr",
        "locale": "fr-FR",
        "voice": "fr-FR-DeniseNeural",
        "rate": "+6%",
        "pitch": "+4Hz",
        "dub_eq": EQ_BULL_CUTE,
        "fallback": ["fr-FR-HenriNeural", "fr-FR-EloiseNeural"],
        "gtts_lang": "fr",
    },
    "ru": {
        "lang": "ru",
        "locale": "ru-RU",
        "voice": "ru-RU-SvetlanaNeural",
        "rate": "+6%",
        "pitch": "+4Hz",
        "dub_eq": EQ_BULL_CUTE,
        "fallback": ["ru-RU-DmitryNeural", "ru-RU-DariyaNeural"],
        "gtts_lang": "ru",
    },
    "pt_br": {
        "lang": "pt_br",
        "locale": "pt-BR",
        "voice": "pt-BR-FranciscaNeural",
        "rate": "+6%",
        "pitch": "+4Hz",
        "dub_eq": EQ_BULL_CUTE,
        "fallback": ["pt-BR-AntonioNeural", "pt-BR-ThalitaNeural"],
        "gtts_lang": "pt",
    },
}


def canonical_lang(lang="en"):
    raw = str(lang or "en").strip().lower().replace("-", "_")
    if raw in ("zh_tw", "zh_hk", "zhtw", "zhhk", "tw", "hk"):
        return "zh_tw"
    if raw in ("ja", "jp", "ja_jp", "ko_jp", "kr_jp"):
        return "ja"
    if raw in ("ko", "kr", "ko_kr"):
        return "ko"
    if raw in ("de", "de_de", "de_at", "de_ch"):
        return "de"
    if raw in ("es", "es_419", "es_mx", "es_us", "es_es", "spa"):
        return "es"
    if raw in ("ar", "ar_xa", "ar_sa", "ar_ae", "arb"):
        return "ar"
    if raw in ("fr", "fr_fr", "fr_ca", "fre"):
        return "fr"
    if raw in ("ru", "ru_ru", "rus"):
        return "ru"
    if raw in ("pt", "pt_br", "ptbr", "pt_pt"):
        return "pt_br"
    return "en"


def get_bull_voice_profile(lang="en"):
    """정규화된 로케일 황소봇 보이스 프로필 딕셔너리 반환 (사본)."""
    key = canonical_lang(lang)
    prof = MLA_VOICE_PROFILES[key]
    return {**prof, "fallback": list(prof["fallback"])}


def _run_edge_tts_to_file(clean_text, voice, rate, pitch, out_raw):
    err_box = []

    def _worker():
        loop = asyncio.new_event_loop()
        try:
            asyncio.set_event_loop(loop)
            import edge_tts

            async def _go():
                comm = edge_tts.Communicate(text=clean_text, voice=voice, rate=rate, pitch=pitch)
                await comm.save(out_raw)

            loop.run_until_complete(_go())
        except Exception as exc:
            err_box.append(str(exc))
        finally:
            try:
                loop.close()
            except Exception:
                pass

    with _EDGE_TTS_SEM:
        th = threading.Thread(target=_worker, daemon=True)
        th.start()
        th.join(timeout=22.0)
    ok = (not th.is_alive()) and os.path.exists(out_raw) and os.path.getsize(out_raw) > 400
    return ok, ("; ".join(err_box)[:160] if err_box else "")


def _apply_audio_post_fx(src_path, dst_path, dub_eq="", atempo=None):
    filters = []
    if dub_eq:
        filters.append(dub_eq)
    if atempo is not None and atempo > 1.005:
        filters.append(f"atempo={float(atempo):.4f}")
    if not filters or not shutil.which("ffmpeg"):
        os.replace(src_path, dst_path)
        return True
    try:
        res = subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-i", src_path, "-filter:a", ",".join(filters), "-c:a", "libmp3lame", "-b:a", "192k", "-ar", "48000", dst_path],
            capture_output=True, text=True, timeout=25,
        )
        if res.returncode == 0 and os.path.exists(dst_path) and os.path.getsize(dst_path) > 300:
            return True
    except (subprocess.TimeoutExpired, OSError):
        return False
    return False


def synth_bull_voice_v2(text, out_mp3, lang="en", max_slot_sec=None, fixed_atempo=None):
    """5개국 황소봇 보이스 합성 + EQ + 고정 배속(1.1x) 또는 슬롯 초과 시 atempo<=1.35 압축 (고유 임시파일로 레이스 방지)."""
    clean_text = str(text or "").strip()
    if not clean_text:
        return False, 0.0, "empty tts text"

    prof = get_bull_voice_profile(lang)
    out_dir = os.path.dirname(os.path.abspath(out_mp3))
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    fx_tmp = out_mp3 + ".fx.mp3"
    temp_files = [fx_tmp]
    errs = []

    raw_tmp = ""
    raw_ok = False
    voice_list = [prof["voice"]] + list(prof["fallback"])
    for v_idx, v_name in enumerate(voice_list):
        cand_tmp = f"{out_mp3}.try{v_idx}.mp3"
        temp_files.append(cand_tmp)
        ok_v, err_v = _run_edge_tts_to_file(clean_text, v_name, prof["rate"], prof["pitch"], cand_tmp)
        if not ok_v and v_idx == 0:
            time.sleep(0.8)
            cand_retry = f"{out_mp3}.try{v_idx}r.mp3"
            temp_files.append(cand_retry)
            ok_v, err_v = _run_edge_tts_to_file(clean_text, v_name, prof["rate"], prof["pitch"], cand_retry)
            if ok_v:
                cand_tmp = cand_retry
        if ok_v:
            raw_tmp = cand_tmp
            raw_ok = True
            break
        if err_v:
            errs.append(f"{v_name}:{err_v}")

    if not raw_ok:
        gtts_tmp = f"{out_mp3}.gtts.mp3"
        temp_files.append(gtts_tmp)
        try:
            from gtts import gTTS
            gTTS(text=clean_text, lang=prof["gtts_lang"]).save(gtts_tmp)
            if os.path.exists(gtts_tmp) and os.path.getsize(gtts_tmp) > 300:
                raw_tmp = gtts_tmp
                raw_ok = True
        except Exception as ge:
            errs.append(f"gTTS:{ge}")

    if not raw_ok:
        for p in temp_files:
            try:
                if os.path.exists(p):
                    os.remove(p)
            except Exception:
                pass
        return False, 0.0, ("; ".join(errs)[:180] or "tts synth failed")

    raw_dur = probe_audio_duration_sec(raw_tmp, default_sec=3.0)
    base_tempo = float(fixed_atempo) if (fixed_atempo is not None and float(fixed_atempo) > 0.5) else None
    eff_dur = raw_dur / (base_tempo or 1.0)
    atempo = base_tempo
    if max_slot_sec is not None and float(max_slot_sec) > 0.25 and eff_dur > float(max_slot_sec):
        atempo = min(1.28, raw_dur / float(max_slot_sec))

    if _apply_audio_post_fx(raw_tmp, fx_tmp, dub_eq=prof["dub_eq"], atempo=atempo):
        os.replace(fx_tmp, out_mp3)
    elif os.path.exists(raw_tmp):
        os.replace(raw_tmp, out_mp3)

    for p in temp_files:
        if os.path.exists(p):
            try:
                os.remove(p)
            except Exception:
                pass

    if not (os.path.exists(out_mp3) and os.path.getsize(out_mp3) > 300):
        return False, 0.0, ("; ".join(errs)[:180] or "output missing")

    final_dur = probe_audio_duration_sec(out_mp3, default_sec=raw_dur / (atempo or 1.0))
    return True, round(float(final_dur), 3), ""


def _synth_fallback_bull_snort_wav(out_wav, sr=48000):
    dur = 0.40
    n = int(sr * dur)
    t = np.linspace(0.0, dur, n, endpoint=False)
    rng = np.random.default_rng(7)
    noise = rng.normal(0.0, 1.0, n)
    diff_noise = np.convolve(noise, [0.55, -0.35, 0.20, -0.10], mode="same")
    env = (
        np.exp(-((t - 0.11) ** 2) / (2 * 0.042 ** 2))
        + 0.72 * np.exp(-((t - 0.27) ** 2) / (2 * 0.046 ** 2))
    )
    grunt = 0.22 * np.sin(2.0 * np.pi * 135.0 * t) * env
    snort = (0.34 * diff_noise * env + grunt) * 0.55
    _write_stereo_wav(out_wav, snort, snort, sr=sr)
    return out_wav


def generate_subtle_bgm_wav(out_wav, total_sec, sr=48000):
    """저작권 0% 은은한 앰비언트 신스 패드 BGM 루프 (8초 단일 사이클 타일링으로 240초 메모리 ~1.2GB -> ~15MB 절감)."""
    dur = max(1.0, float(to_float(total_sec, 102.0)))
    n_total = int(round(sr * dur))
    cycle_sec = 8.0
    n_cyc = int(round(sr * cycle_sec))
    t_c = np.linspace(0.0, cycle_sec, n_cyc, endpoint=False, dtype=np.float32)
    step = ((t_c // 2.0) % 4).astype(np.int32)
    chord_freqs = np.array([130.81, 164.81, 196.00, 146.83], dtype=np.float32)
    root = chord_freqs[step]
    fifth = root * np.float32(1.5)
    ph_r = np.cumsum(root, dtype=np.float64) * (2.0 * math.pi / sr)
    ph_f = np.cumsum(fifth, dtype=np.float64) * (2.0 * math.pi / sr)
    pulse = (0.55 + 0.45 * np.sin(2.0 * math.pi * (t_c % cycle_sec) / 2.0)).astype(np.float32)
    cyc_l = ((0.08 * np.sin(ph_r) + 0.05 * np.sin(ph_f * 1.002)).astype(np.float32)) * pulse
    cyc_r = ((0.08 * np.sin(ph_r * 0.998) + 0.05 * np.sin(ph_f)).astype(np.float32)) * pulse

    reps = int(math.ceil(n_total / float(n_cyc)))
    out_l = np.tile(cyc_l, reps)[:n_total].copy()
    out_r = np.tile(cyc_r, reps)[:n_total].copy()
    fade_n = min(n_total // 10, int(sr * 1.2))
    if fade_n > 0:
        f_in = np.linspace(0.0, 1.0, fade_n, dtype=np.float32)
        f_out = np.linspace(1.0, 0.0, fade_n, dtype=np.float32)
        out_l[:fade_n] *= f_in
        out_r[:fade_n] *= f_in
        out_l[-fade_n:] *= f_out
        out_r[-fade_n:] *= f_out
    _write_stereo_wav(out_wav, out_l, out_r, sr=sr)
    return out_wav


def generate_sfx_pack_v2(tmpdir, total_sec=102.0):
    """기존 6종 SFX + 0.40초 귀여운 황소 콧김(bull_snort) + 은은한 BGM 생성."""
    os.makedirs(tmpdir, exist_ok=True)
    sfx = dict(generate_sfx_pack(tmpdir))
    snort_wav = os.path.join(tmpdir, "sfx_bull_snort.wav")
    if callable(generate_bull_snort_sfx):
        try:
            generate_bull_snort_sfx(snort_wav, sr=48000)
        except Exception:
            _synth_fallback_bull_snort_wav(snort_wav, sr=48000)
    else:
        _synth_fallback_bull_snort_wav(snort_wav, sr=48000)
    sfx["bull_snort"] = snort_wav
    bgm_wav = os.path.join(tmpdir, "bgm_subtle_loop.wav")
    generate_subtle_bgm_wav(bgm_wav, total_sec=total_sec, sr=48000)
    sfx["bgm"] = bgm_wav
    return sfx


def _mix_audio_layers(out_path, total_sec, base_audio=None, base_vol=1.0, tracks=None, codec="pcm_s16le", bitrate="192k"):
    if not shutil.which("ffmpeg"):
        return False, "ffmpeg not installed"
    safe_sec = max(1.0, float(to_float(total_sec, 10.0)))
    inputs = []
    fc = []
    mix_labels = []
    in_idx = 0

    if base_audio and os.path.exists(base_audio):
        inputs.extend(["-i", base_audio])
        fc.append(f"[{in_idx}:a]aresample=48000,aformat=channel_layouts=stereo,volume={float(base_vol):.3f},apad=whole_dur={safe_sec:.3f}[abase]")
        in_idx += 1
        mix_labels.append("[abase]")
    else:
        fc.append(f"aevalsrc=0:s=48000:c=stereo:d={safe_sec:.3f}[abase]")
        mix_labels.append("[abase]")

    for idx_t, item in enumerate(tracks or []):
        path, start_s, vol = item[0], item[1], item[2]
        st_f = max(0.0, float(to_float(start_s, 0.0)))
        vol_f = max(0.0, float(to_float(vol, 1.0)))
        if not (path and os.path.exists(path) and vol_f > 0.0 and st_f < max(safe_sec - 0.05, 0.1)):
            continue
        inputs.extend(["-i", path])
        dms = int(round(st_f * 1000))
        fc.append(
            f"[{in_idx}:a]aresample=48000,aformat=channel_layouts=stereo,"
            f"volume={vol_f:.3f},adelay={dms}|{dms},apad=whole_dur={safe_sec:.3f}[a{idx_t}]"
        )
        mix_labels.append(f"[a{idx_t}]")
        in_idx += 1

    if len(mix_labels) == 1:
        fc.append(f"[abase]alimiter=limit=0.95,atrim=0:{safe_sec:.6f},asetpts=PTS-STARTPTS[aout]")
    else:
        fc.append(
            f"{''.join(mix_labels)}amix=inputs={len(mix_labels)}:duration=first:dropout_transition=0:normalize=0,"
            f"alimiter=limit=0.95,atrim=0:{safe_sec:.6f},asetpts=PTS-STARTPTS[aout]"
        )

    out_dir = os.path.dirname(os.path.abspath(out_path))
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    enc_flags = ["-c:a", codec] + (["-b:a", bitrate] if codec != "pcm_s16le" else [])
    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        *inputs,
        "-filter_complex", ";".join(fc),
        "-map", "[aout]",
        "-ar", "48000", "-ac", "2",
        *enc_flags,
        "-t", f"{safe_sec:.6f}",
        out_path,
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        if res.returncode == 0 and os.path.exists(out_path) and os.path.getsize(out_path) > 100:
            return True, ""
        return False, (res.stderr or "ffmpeg audio mix error")[:200]
    except (subprocess.TimeoutExpired, OSError) as exc:
        return False, f"ffmpeg audio mix exception: {type(exc).__name__}"


def render_bgm_sfx_bed(out_wav, total_sec, sfx_tracks, bgm_wav=None, bgm_vol=0.14):
    """BGM + SFX 전용 스테레오 베드 트랙(48000Hz WAV) 분리 생성 (영상 길이와 정확히 일치)."""
    ok, err = _mix_audio_layers(
        out_wav, total_sec, base_audio=bgm_wav, base_vol=bgm_vol, tracks=sfx_tracks, codec="pcm_s16le"
    )
    return ok, err


def mix_bed_with_tts_track(bed_wav, tts_tracks, total_sec, out_audio_path, codec="mp3", bitrate="192k"):
    """분리된 BGM+SFX 베드 WAV에 특정 언어 TTS 트랙을 믹싱하여 MLA 완성 오디오 출력."""
    ext = os.path.splitext(out_audio_path)[1].lower()
    use_codec = "pcm_s16le" if (ext == ".wav" or codec == "pcm_s16le") else ("libmp3lame" if codec == "mp3" else codec)
    ok, err = _mix_audio_layers(
        out_audio_path, total_sec, base_audio=bed_wav, base_vol=1.0, tracks=tts_tracks, codec=use_codec, bitrate=bitrate
    )
    return ok, err


def encode_16x9_mp4_with_audio(
    img_pattern,
    out_mp4,
    total_sec,
    audio_path=None,
    in_fps=8,
    out_fps=DEFAULT_OUT_FPS,
    width=VIDEO_W_16X9,
    height=VIDEO_H_16X9,
    crf=20,
    maxrate="2800k",
    bufsize="5600k",
    audio_bitrate="128k",
    tune="animation",
    gop_sec=4,
    skip_scale_if_exact=True,
    max_bytes=46 * 1024 * 1024,
):
    """저프레임(6~8fps) 1920x1080 이미지 시퀀스 + 완성 오디오 -> 화질 유지 경량 30fps 풀HD MP4 (48MB 자동 보정)."""
    if not shutil.which("ffmpeg"):
        return None, "ffmpeg not installed"
    safe_sec = max(1.0, float(to_float(total_sec, 102.0)))
    use_scale = not (skip_scale_if_exact and int(width) == VIDEO_W_16X9 and int(height) == VIDEO_H_16X9)
    v_filter_args = (
        ["-vf", f"scale={int(width)}:{int(height)}:flags=lanczos+accurate_rnd+full_chroma_int"]
        if use_scale
        else []
    )

    out_dir = os.path.dirname(os.path.abspath(out_mp4))
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)

    def _run_encode(crf_v, mr_v, bs_v, ab_v):
        gop_frames = max(int(out_fps) * 2, int(out_fps) * int(gop_sec or 4))
        v_flags = [
            "-c:v", "libx264", "-profile:v", "high", "-level:v", "4.1",
            "-pix_fmt", "yuv420p", "-preset", "veryfast",
        ]
        if tune:
            v_flags.extend(["-tune", str(tune)])
        v_flags.extend([
            "-crf", str(int(crf_v)),
            "-maxrate", str(mr_v), "-bufsize", str(bs_v),
            "-r", str(int(out_fps)), "-g", str(gop_frames), "-bf", "3", "-sc_threshold", "0",
            "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
            "-movflags", "+faststart",
        ])
        if audio_path and os.path.exists(audio_path):
            cmd = [
                "ffmpeg", "-y", "-loglevel", "error",
                "-framerate", str(int(in_fps)), "-i", img_pattern,
                "-i", audio_path,
                *v_filter_args, *v_flags,
                "-map", "0:v:0", "-map", "1:a:0",
                "-c:a", "aac", "-b:a", str(ab_v), "-ar", "48000", "-ac", "2",
                "-t", f"{safe_sec:.6f}",
                out_mp4,
            ]
        else:
            cmd = [
                "ffmpeg", "-y", "-loglevel", "error",
                "-f", "lavfi", "-i", f"aevalsrc=0:s=48000:c=stereo:d={safe_sec:.6f}",
                "-framerate", str(int(in_fps)), "-i", img_pattern,
                *v_filter_args, *v_flags,
                "-map", "1:v:0", "-map", "0:a:0",
                "-c:a", "aac", "-b:a", str(ab_v), "-ar", "48000", "-ac", "2",
                "-t", f"{safe_sec:.6f}",
                out_mp4,
            ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=360)
        if res.returncode != 0 or not os.path.exists(out_mp4):
            return None, (res.stderr or "ffmpeg encode error")[:240]
        with open(out_mp4, "rb") as vf:
            return vf.read(), ""

    try:
        v_bytes, enc_err = _run_encode(crf, maxrate, bufsize, audio_bitrate)
        if not v_bytes:
            return None, enc_err
        if max_bytes and len(v_bytes) >= int(max_bytes):
            # 1패스 maxrate보다 반드시 단조 하향되도록 캡 계산 (역전 재인코딩 방지)
            try:
                p1_kbps = int(str(maxrate).lower().replace("k", "").strip())
            except Exception:
                p1_kbps = 2600
            calc_kbps = int((42 * 1024 * 1024 * 8 / max(10.0, safe_sec) / 1000.0) - 104)
            cap_kbps = max(480, min(calc_kbps, int(p1_kbps * 0.78)))
            v_bytes2, enc_err2 = _run_encode(max(int(crf) + 3, 24), f"{cap_kbps}k", f"{cap_kbps * 2}k", "96k")
            if v_bytes2:
                return v_bytes2, enc_err2
        return v_bytes, ""
    except Exception as exc:
        return None, str(exc)[:180]
