import os
import math
import wave
import html
import shutil
import asyncio
import threading
import subprocess
import numpy as np

from config import to_float

# =============================================================================
# 브랜드 및 영상 공통 규격 상수 (B.C.S / @bcs_scn)
# 세로 비율 최적화: 상단(84) + 차트/AI엔진(820) + 하단 황소/자막(344) + 푸터(32) = 1280px
# =============================================================================
BRAND_NAME = "B.C.S"
BRAND_FULL = "Bullish Coin Scanner"
WATERMARK_HANDLE = "@bcs_scn"

JP_TTS_VOICE = "ja-JP-NanamiNeural"
JP_TTS_RATE = "+10%"
EN_TTS_VOICE = "en-US-AriaNeural"
EN_TTS_RATE = "+10%"

CHART_CSS_W = 960
CHART_CSS_H = 1280
TOPBAR_H = 84
CHART_BOX_H = 820
BOTTOM_PANEL_H = 344
FOOTER_H = 32

VIDEO_W = 1080
VIDEO_H = 1440
IN_FPS = 15
OUT_FPS = 30
MAX_VIDEO_SEC = 44.5


# =============================================================================
# 1. 스튜디오급 자체 하이테크 SFX 신디사이저 (저작권 0% · 클릭노이즈 0%)
# =============================================================================
def _write_stereo_wav(path, samples_l, samples_r=None, sr=48000):
    """NumPy 스테레오 오디오 배열을 16-bit PCM WAV 파일로 저장"""
    if samples_r is None:
        samples_r = samples_l
    l_ch = np.clip(np.asarray(samples_l, dtype=np.float64), -0.98, 0.98)
    r_ch = np.clip(np.asarray(samples_r, dtype=np.float64), -0.98, 0.98)
    n = min(l_ch.size, r_ch.size)
    interleaved = np.empty(n * 2, dtype=np.int16)
    interleaved[0::2] = (l_ch[:n] * 32767.0).astype(np.int16)
    interleaved[1::2] = (r_ch[:n] * 32767.0).astype(np.int16)
    with wave.open(path, "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(interleaved.tobytes())


def _tone(freq_start, freq_end, dur, sr=48000, amp=0.5, harm=0.25):
    """부드러운 어택/디케이 엔벨로프를 가진 하이테크 신스 톤 생성"""
    n = max(1, int(sr * dur))
    t = np.linspace(0.0, dur, n, endpoint=False)
    freqs = np.linspace(freq_start, freq_end, n)
    phase = 2.0 * np.pi * np.cumsum(freqs) / sr
    sig = np.sin(phase) + harm * np.sin(2.0 * phase) + (harm * 0.4) * np.sin(3.0 * phase)
    attack = min(n, int(sr * 0.012))
    env = np.exp(-t * (4.2 / max(dur, 0.08)))
    if attack > 1:
        env[:attack] *= np.linspace(0.0, 1.0, attack)
    fade_out = min(n, int(sr * 0.025))
    if fade_out > 1:
        env[-fade_out:] *= np.linspace(1.0, 0.0, fade_out)
    return sig * env * amp


def generate_sfx_pack(tmpdir):
    """6종 하이테크 효과음 WAV 생성 (락온 · TP1/2/3 · 부팅 우시 · 연산 틱)"""
    sr = 48000
    sfx = {}

    # 1) AI 락온 더블 핍
    buf = np.zeros(int(sr * 0.50))
    sw = _tone(420, 1020, 0.22, sr, amp=0.26, harm=0.14)
    p1 = _tone(1320, 1320, 0.09, sr, amp=0.44, harm=0.12)
    p2 = _tone(1760, 1760, 0.14, sr, amp=0.48, harm=0.15)
    buf[: len(sw)] += sw
    buf[int(sr * 0.22) : int(sr * 0.22) + len(p1)] += p1
    buf[int(sr * 0.32) : int(sr * 0.32) + len(p2)] += p2
    p = os.path.join(tmpdir, "sfx_lock.wav")
    _write_stereo_wav(p, buf, buf * 0.96, sr)
    sfx["lock"] = p

    # 2) TP1 돌파 차임
    buf = np.zeros(int(sr * 0.42))
    n1 = _tone(1046.5, 1046.5, 0.18, sr, amp=0.42, harm=0.22)
    n2 = _tone(1318.5, 1318.5, 0.26, sr, amp=0.48, harm=0.20)
    buf[: len(n1)] += n1
    buf[int(sr * 0.11) : int(sr * 0.11) + len(n2)] += n2
    p = os.path.join(tmpdir, "sfx_tp1.wav")
    _write_stereo_wav(p, buf, buf, sr)
    sfx["tp1"] = p

    # 3) TP2 방어선 안착 차임
    buf = np.zeros(int(sr * 0.52))
    for i, f in enumerate((1318.5, 1568.0, 1975.5)):
        nt = _tone(f, f, 0.24, sr, amp=0.42, harm=0.18)
        st = int(sr * (i * 0.09))
        buf[st : st + len(nt)] += nt
    p = os.path.join(tmpdir, "sfx_tp2.wav")
    _write_stereo_wav(p, buf, buf, sr)
    sfx["tp2"] = p

    # 4) TP3 달성 상승 화음 아르페지오
    buf_l = np.zeros(int(sr * 0.95))
    buf_r = np.zeros(int(sr * 0.95))
    for i, f in enumerate((1046.5, 1318.5, 1568.0, 1975.5, 2349.3)):
        nt = _tone(f, f * 1.003, 0.42, sr, amp=0.38, harm=0.22)
        st = int(sr * (i * 0.085))
        buf_l[st : st + len(nt)] += nt * (0.85 if i % 2 == 0 else 0.65)
        buf_r[st : st + len(nt)] += nt * (0.65 if i % 2 == 0 else 0.85)
    p = os.path.join(tmpdir, "sfx_tp3.wav")
    _write_stereo_wav(p, buf_l, buf_r, sr)
    sfx["tp3"] = p

    # 5) 3D AI 엔진 부팅·전환 우시(Whoosh)
    nw = int(sr * 0.45)
    tw = np.linspace(0.0, 0.45, nw, endpoint=False)
    sw_w = _tone(180, 740, 0.45, sr, amp=0.26, harm=0.14) * np.sin(np.pi * tw / 0.45)
    p = os.path.join(tmpdir, "sfx_whoosh.wav")
    _write_stereo_wav(p, sw_w, sw_w, sr)
    sfx["whoosh"] = p

    # 6) AI 신경망 연산 미세 데이터 틱
    nb = _tone(1520, 1880, 0.08, sr, amp=0.24, harm=0.10)
    p = os.path.join(tmpdir, "sfx_tick.wav")
    _write_stereo_wav(p, nb, nb, sr)
    sfx["tick"] = p

    return sfx


# =============================================================================
# 2. 공용 TTS 음성 합성 & 풀HD(1080x1440 · CRF15) 멀티트랙 인코더
# =============================================================================
def probe_audio_duration_sec(audio_path, default_sec=3.0):
    """ffprobe로 음성 클립 실제 재생 길이(초) 정밀 측정"""
    if not audio_path or not os.path.exists(audio_path):
        return default_sec
    if shutil.which("ffprobe"):
        try:
            r = subprocess.run(
                [
                    "ffprobe", "-v", "error",
                    "-show_entries", "format=duration",
                    "-of", "default=noprint_wrappers=1:nokey=1",
                    audio_path,
                ],
                capture_output=True, text=True, timeout=10,
            )
            if r.returncode == 0 and r.stdout.strip():
                d = to_float(r.stdout.strip(), 0.0)
                if d > 0.1:
                    return d
        except Exception:
            pass
    return default_sec


def synth_voice_segment(text, out_mp3, voice=JP_TTS_VOICE, rate=JP_TTS_RATE, gtts_lang="ja"):
    """Edge Neural TTS (1.1배속) 전용 스레드 실행 + 파일 경합 방지 임시경로 + gTTS 자동 폴백"""
    clean_text = str(text or "").strip()
    if not clean_text:
        return False, "빈 TTS 텍스트"

    err_box = []
    edge_tmp = out_mp3 + ".edge.mp3"

    def _run_edge():
        loop = asyncio.new_event_loop()
        try:
            asyncio.set_event_loop(loop)
            import edge_tts

            async def _go():
                comm = edge_tts.Communicate(text=clean_text, voice=voice, rate=rate)
                await comm.save(edge_tmp)

            loop.run_until_complete(_go())
        except Exception as e:
            err_box.append(str(e))
        finally:
            try:
                loop.close()
            except Exception:
                pass

    th = threading.Thread(target=_run_edge, daemon=True)
    th.start()
    th.join(timeout=22.0)

    if (not th.is_alive()) and os.path.exists(edge_tmp) and os.path.getsize(edge_tmp) > 500:
        try:
            os.replace(edge_tmp, out_mp3)
            return True, ""
        except Exception as re_e:
            err_box.append(f"replace:{re_e}")

    try:
        from gtts import gTTS
        raw_mp3 = out_mp3 + ".raw.mp3"
        gTTS(text=clean_text, lang=gtts_lang).save(raw_mp3)
        if os.path.exists(raw_mp3) and os.path.getsize(raw_mp3) > 300:
            if shutil.which("ffmpeg"):
                r = subprocess.run(
                    ["ffmpeg", "-y", "-loglevel", "error", "-i", raw_mp3, "-filter:a", "atempo=1.1", "-b:a", "192k", out_mp3],
                    capture_output=True, text=True, timeout=20,
                )
                try:
                    os.remove(raw_mp3)
                except Exception:
                    pass
                if r.returncode == 0 and os.path.exists(out_mp3) and os.path.getsize(out_mp3) > 300:
                    return True, ""
            else:
                os.replace(raw_mp3, out_mp3)
                return True, ""
    except Exception as ge:
        err_box.append(f"gTTS:{ge}")

    return False, ("; ".join(err_box)[:160] or "TTS 생성 실패")


def encode_hd_mp4_with_sfx(img_pattern, out_mp4, total_sec, tts_tracks=None, sfx_tracks=None, in_fps=IN_FPS, out_fps=OUT_FPS):
    """
    15fps PNG 시퀀스(1440x1920) -> X/Rumble 풀HD(1080x1440 · 30fps · CRF15 · BT.709)
    TTS 음성 + 하이테크 SFX를 normalize=0 멀티트랙으로 무왜곡 합성
    """
    if not shutil.which("ffmpeg"):
        return None, "ffmpeg 미설치"

    safe_total_sec = max(1.0, float(to_float(total_sec, 20.0)))
    v_filter = f"scale={VIDEO_W}:{VIDEO_H}:flags=lanczos+accurate_rnd+full_chroma_int,unsharp=3:3:0.35:3:3:0.0"
    v_flags = [
        "-c:v", "libx264", "-profile:v", "high", "-level:v", "4.1",
        "-pix_fmt", "yuv420p", "-preset", "medium", "-crf", "15",
        "-maxrate", "8000k", "-bufsize", "16000k",
        "-r", str(out_fps), "-g", "60", "-keyint_min", "60", "-sc_threshold", "0",
        "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
        "-movflags", "+faststart",
    ]

    valid_audio = []
    for path, start_s, vol in list(tts_tracks or []) + list(sfx_tracks or []):
        st_f = max(0.0, float(to_float(start_s, 0.0)))
        vol_f = max(0.0, float(to_float(vol, 1.0)))
        if path and os.path.exists(path) and vol_f > 0.0 and st_f < max(safe_total_sec - 0.05, 0.1):
            valid_audio.append((path, st_f, vol_f))

    if valid_audio:
        a_inputs = []
        fc = [
            f"[0:v]{v_filter}[vout]",
            f"aevalsrc=0:s=48000:c=stereo:d={safe_total_sec:.3f}[abase]",
        ]
        mix_labels = ["[abase]"]
        for i, (apath, st_s, vol) in enumerate(valid_audio, start=1):
            a_inputs.extend(["-i", apath])
            dms = int(round(st_s * 1000))
            fc.append(
                f"[{i}:a]aresample=48000,aformat=channel_layouts=stereo,"
                f"volume={vol:.2f},adelay={dms}|{dms},apad=whole_dur={safe_total_sec:.3f}[a{i}]"
            )
            mix_labels.append(f"[a{i}]")
        fc.append(
            f"{''.join(mix_labels)}amix=inputs={len(mix_labels)}:duration=first:dropout_transition=0:normalize=0,"
            f"alimiter=limit=0.95[aout]"
        )
        cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            "-framerate", str(in_fps), "-i", img_pattern,
            *a_inputs,
            "-filter_complex", ";".join(fc),
            "-map", "[vout]", "-map", "[aout]",
            *v_flags,
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
            "-t", f"{safe_total_sec:.3f}",
            out_mp4,
        ]
    else:
        cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            "-framerate", str(in_fps), "-i", img_pattern,
            "-vf", v_filter, *v_flags,
            "-t", f"{safe_total_sec:.3f}",
            out_mp4,
        ]

    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=240)
        if res.returncode != 0 or not os.path.exists(out_mp4):
            return None, (res.stderr or "ffmpeg error")[:220]
        with open(out_mp4, "rb") as vf:
            return vf.read(), ""
    except Exception as e:
        return None, str(e)[:180]


# =============================================================================
# 3. 포착 당시 실제 수치 10종 추출기 (820px AI 신경망 엔진 좌표 최적화)
# =============================================================================
def build_coin_real_agent_nodes(coin, is_profit=False, tp3_pct=22.0, sl_pct=6, real_pct=0.0):
    """
    종목의 포착 당시 실제 수치 10종을 추출하고,
    종목별 결정론적 무작위 시드로 점화 순서(order)·비동기 주파수·빛 패킷 방향을 셔플
    """
    coin = coin if isinstance(coin, dict) else {}
    score = int(to_float(coin.get("score"), 90))
    oi_m = max(0.0, to_float(coin.get("oi_m"), 0.0))
    turn_m = max(0.0, to_float(coin.get("turnover_m"), 0.0))
    oi_r = max(0.0, to_float(coin.get("oi_ratio"), 0.0))
    if oi_r <= 0 and oi_m > 0 and turn_m > 0:
        oi_r = round((oi_m / turn_m) * 100.0, 1)
    if turn_m <= 0 and oi_m > 0 and oi_r > 0:
        turn_m = round(oi_m / (oi_r / 100.0), 1)

    fund = to_float(coin.get("funding_pct"), 0.0)
    rsi6 = to_float(coin.get("rsi6_15m"), 54.0)
    vol_m = max(0.0, to_float(coin.get("vol_mult"), 2.4))
    chg24 = to_float(coin.get("change_24h"), 0.0)
    btc1h = to_float(coin.get("btc_1h_pct"), 0.0)
    is_long = bool(coin.get("is_long_term"))

    oi_val_str = f"{oi_r:.0f}% (${oi_m:.1f}M)" if oi_m > 0 else (f"{oi_r:.0f}%" if oi_r > 0 else "ACCUM ✓")
    turn_val_str = f"${turn_m:.1f}M" if turn_m > 0 else "VERIFIED ✓"
    btc_regime_lbl = "OPEN" if btc1h > -1.0 else "HEDGE"
    btc_val_str = f"{btc_regime_lbl} ({btc1h:+.2f}%)" if coin.get("btc_1h_pct") is not None else "VERIFIED ✓"
    target_name = "PEAK MOVE" if is_profit else "R1–R5 / SL"
    target_val = f"+{real_pct:.2f}% ✓" if is_profit else f"SL -{sl_pct}%"
    target_pct_bar = min(100, int(max(35, real_pct * 2.5 if is_profit else 78)))
    rsi_val_str = f"{rsi6:.1f}" if coin.get("rsi6_15m") is not None else "LOCKED ✓"
    vol_val_str = f"{vol_m:.2f}x" if coin.get("vol_mult") is not None else "SURGE ✓"
    chg_val_str = f"{chg24:+.2f}%" if coin.get("change_24h") is not None else "ACTIVE ✓"
    fund_val_str = f"{fund:+.4f}%" if coin.get("funding_pct") is not None else "NEUTRAL ✓"
    score_val_str = f"{score} / 100" if coin.get("score") is not None else "VERIFIED ✓"
    engine_val_str = "SWING HTF" if is_long else "SHORT-TERM"

    # 960x820 차트 박스 기준 좌/우 5개씩 정밀 아치 배치 (제로-TP · 제로-Track)
    raw_nodes = [
        {"side": "L", "x": 124, "y": 200, "name": "CONFLUENCE",   "val": score_val_str,          "bar": min(100, max(0, score)),                                     "col": "#00ff9d"},
        {"side": "L", "x": 110, "y": 314, "name": "OI / VOL",     "val": oi_val_str,             "bar": int(np.clip(oi_r * 1.6, 38, 98)),                          "col": "#00e5ff"},
        {"side": "L", "x": 106, "y": 428, "name": "24H VOLUME",   "val": turn_val_str,           "bar": int(np.clip(38 + math.log1p(max(0.0, turn_m)) * 14, 42, 96)), "col": "#38bdf8"},
        {"side": "L", "x": 110, "y": 542, "name": "FUNDING RATE", "val": fund_val_str,           "bar": int(np.clip(68 - fund * 1200, 32, 95)),                    "col": "#f472b6"},
        {"side": "L", "x": 124, "y": 656, "name": "BTC MACRO",    "val": btc_val_str,            "bar": int(np.clip(72 + btc1h * 18, 35, 96)),                     "col": "#06d6a0"},
        {"side": "R", "x": 836, "y": 200, "name": "15M MOMENTUM", "val": rsi_val_str,            "bar": int(np.clip(rsi6, 20, 92)),                                "col": "#a78bfa"},
        {"side": "R", "x": 850, "y": 314, "name": "VOL SURGE",    "val": vol_val_str,            "bar": int(np.clip(vol_m * 24, 38, 98)),                          "col": "#00e5ff"},
        {"side": "R", "x": 854, "y": 428, "name": "24H FLOW",     "val": chg_val_str,            "bar": int(np.clip(50 + chg24 * 2.2, 25, 96)),                    "col": "#00ff9d"},
        {"side": "R", "x": 850, "y": 542, "name": "BULL ENGINE",  "val": engine_val_str,         "bar": 88,                                                            "col": "#60a5fa"},
        {"side": "R", "x": 836, "y": 656, "name": target_name,    "val": target_val,             "bar": target_pct_bar,                                              "col": "#ffd166"},
    ]

    sym_seed = sum(ord(ch) * (idx + 3) for idx, ch in enumerate(str(coin.get("symbol", "BTC"))))
    rng = np.random.default_rng(sym_seed)
    perm = list(rng.permutation(len(raw_nodes)))
    for i, node in enumerate(raw_nodes):
        node["id"] = i
        node["order"] = int(perm[i])
        node["freq"] = round(float(rng.uniform(4.2, 8.6)), 2)
        node["phase"] = round(float(rng.uniform(0.0, 6.28)), 2)
        node["spd"] = round(float(rng.uniform(0.75, 1.38)), 2)
        node["pOff"] = round(float(rng.uniform(0.0, 1.0)), 2)
        node["dir"] = 1 if (int(rng.integers(0, 2)) == 0) else -1
    return raw_nodes


# =============================================================================
# 4. 확정 귀여운 3D 스노우화이트 황소봇 + 코뚜레 ON + 8종 표정 엔진
#    (cute_bcs_bull_preview.html 최종 확정 디자인 100% 이식)
# =============================================================================
def build_bull_bot_html(
    size_px=274,
    canvas_id="bot-bull-cv",
    tag_id="bot-mode-tag",
    init_tag="SCANNING",
    height_px=292,
):
    """하단 좌측 대형 3D 귀여운 황소봇 HTML 컨테이너 (2배 슈퍼샘플링 캔버스)"""
    w_css = int(size_px)
    h_css = int(height_px if height_px is not None else round(size_px * 1.06))
    return f"""
<div class="bot-wrap">
  <canvas id="{canvas_id}" width="{w_css * 2}" height="{h_css * 2}" style="width:{w_css}px;height:{h_css}px;display:block"></canvas>
  <span id="{tag_id}" class="bot-tag">{html.escape(init_tag)}</span>
</div>
"""


def get_bull_3d_js():
    """
    확정된 그록 스타일 귀여운 3D 스노우화이트 황소봇 렌더러 JS
    - window.renderCyberBull3D(canvasOrId, t, mode, opts)
    - 8종 표정: scan | wink | heart | dollar | happy | star | spotted | bullish
    - 실전 상태 별칭 자동 매핑: intro->wink, lock->star, arrow/tp1->happy, tp2->bullish,
      tp3/profit->dollar, support/follow->heart, channel->wink, reason->star
    """
    return r"""
(function(){
  const EXPR_ALIAS = {
    scan: 'scan',
    wink: 'wink',
    heart: 'heart',
    dollar: 'dollar',
    happy: 'happy',
    star: 'star',
    spotted: 'spotted',
    shock: 'spotted',
    bullish: 'bullish',
    intro: 'wink',
    hook: 'scan',
    entry: 'spotted',
    lock: 'star',
    arrow: 'happy',
    tp1: 'happy',
    tp2: 'bullish',
    tp3: 'dollar',
    profit: 'dollar',
    support: 'heart',
    follow: 'heart',
    channel: 'wink',
    reason: 'star'
  };

  const EXPR_PALETTE = {
    scan:    { main: '#00e5ff', bright: '#ecfeff', dark: '#0284c7', blush: 'rgba(255,118,178,0.44)', glow: 'rgba(0,229,255,0.44)',   rim: 'rgba(103,232,249,0.85)', steam: 'rgba(205,248,255,' },
    wink:    { main: '#38bdf8', bright: '#f0f9ff', dark: '#2563eb', blush: 'rgba(255,108,168,0.60)', glow: 'rgba(56,189,248,0.48)',  rim: 'rgba(125,211,252,0.88)', steam: 'rgba(215,244,255,' },
    heart:   { main: '#ff5c93', bright: '#fff1f5', dark: '#db2777', blush: 'rgba(255,82,148,0.70)',  glow: 'rgba(255,92,147,0.50)',  rim: 'rgba(255,158,195,0.88)', steam: 'rgba(255,215,232,' },
    dollar:  { main: '#00f59b', bright: '#fef9c3', dark: '#059669', blush: 'rgba(255,178,92,0.50)',  glow: 'rgba(0,245,155,0.48)',   rim: 'rgba(110,255,198,0.88)', steam: 'rgba(200,255,230,' },
    happy:   { main: '#22d3ee', bright: '#f0fdfa', dark: '#0891b2', blush: 'rgba(255,112,172,0.64)', glow: 'rgba(34,211,238,0.48)',  rim: 'rgba(103,232,249,0.88)', steam: 'rgba(215,252,255,' },
    star:    { main: '#ffd166', bright: '#fffbeb', dark: '#d97706', blush: 'rgba(255,126,172,0.56)', glow: 'rgba(255,209,102,0.52)', rim: 'rgba(254,240,138,0.90)', steam: 'rgba(255,246,210,' },
    spotted: { main: '#67e8f9', bright: '#ffffff', dark: '#0284c7', blush: 'rgba(255,126,178,0.52)', glow: 'rgba(103,232,249,0.50)', rim: 'rgba(165,243,252,0.90)', steam: 'rgba(215,248,255,' },
    bullish: { main: '#00ff9d', bright: '#ecfdf5', dark: '#059669', blush: 'rgba(255,112,128,0.54)', glow: 'rgba(0,255,157,0.52)',   rim: 'rgba(110,255,198,0.90)', steam: 'rgba(232,255,246,' }
  };

  // 확정 스노우화이트 세라믹 스킨
  const SKIN_SNOW = {
    headStops: ['#ffffff', '#f2f7fe', '#c5d8ee', '#7d97b8'],
    earStops:  ['#ffffff', '#d8e6f6', '#8ca5c4'],
    collarDark: '#334155',
    collarLight: '#f1f5f9',
    seamColor: 'rgba(100, 130, 170, 0.26)',
    gloss: 'rgba(255, 255, 255, 0.72)',
    bezelOuter: '#cbd5e1',
    mouthInk: '#334155',
    mouthCavity: '#1e293b',
    nostrilFill: '#1e293b'
  };

  function roundRectPath(ctx, x, y, w, h, r) {
    const rr = Math.max(0, Math.min(r, Math.abs(w) / 2, Math.abs(h) / 2));
    ctx.beginPath();
    ctx.moveTo(x + rr, y);
    ctx.arcTo(x + w, y, x + w, y + h, rr);
    ctx.arcTo(x + w, y + h, x, y + h, rr);
    ctx.arcTo(x, y + h, x, y, rr);
    ctx.arcTo(x, y, x + w, y, rr);
    ctx.closePath();
  }

  function makeProjector(cx, cy, scale, yaw, pitch, roll) {
    const cY = Math.cos(yaw), sY = Math.sin(yaw);
    const cP = Math.cos(pitch), sP = Math.sin(pitch);
    const cR = Math.cos(roll), sR = Math.sin(roll);
    const focal = 370.0;
    return function (x, y, z) {
      const x1 = x * cY + z * sY;
      const z1 = -x * sY + z * cY;
      const y2 = y * cP - z1 * sP;
      const z2 = y * sP + z1 * cP;
      const x3 = x1 * cR - y2 * sR;
      const y3 = x1 * sR + y2 * cR;
      const p = focal / Math.max(140, focal - z2);
      return { x: cx + x3 * scale * p, y: cy + y3 * scale * p, z: z2, s: scale * p };
    };
  }

  function drawPremiumHorn(ctx, side, P, pal, skin, bounce) {
    const basePt = P(31 * side, -49, -2);
    ctx.save();
    ctx.translate(basePt.x, basePt.y);
    ctx.rotate(side * -0.46);
    ctx.fillStyle = 'rgba(2, 6, 16, 0.50)';
    ctx.beginPath();
    ctx.ellipse(0, 2.2 * basePt.s, 15.2 * basePt.s, 7.8 * basePt.s, 0, 0, Math.PI * 2);
    ctx.fill();

    const colG = ctx.createLinearGradient(-14 * basePt.s, 0, 14 * basePt.s, 0);
    colG.addColorStop(0.0, skin.collarDark);
    colG.addColorStop(0.5, skin.collarLight);
    colG.addColorStop(1.0, skin.collarDark);
    ctx.fillStyle = colG;
    ctx.strokeStyle = pal.main;
    ctx.lineWidth = 1.4 * basePt.s;
    ctx.beginPath();
    ctx.ellipse(0, 0, 14.2 * basePt.s, 6.8 * basePt.s, 0, 0, Math.PI * 2);
    ctx.fill();
    ctx.stroke();
    ctx.restore();

    const spine = [
      [32 * side, -50, -1, 11.8],
      [47 * side, -57 + bounce * 1.1, 4, 10.6],
      [58 * side, -69 + bounce * 1.8, 10, 8.8],
      [59 * side, -82 + bounce * 2.2, 16, 6.8],
      [50 * side, -90 + bounce * 2.2, 21, 4.6]
    ];
    const outer = [], inner = [], ridge = [];
    for (let i = 0; i < spine.length; i++) {
      const [x, y, z, r] = spine[i];
      const next = spine[Math.min(spine.length - 1, i + 1)];
      const prev = spine[Math.max(0, i - 1)];
      let tx = next[0] - prev[0], ty = next[1] - prev[1];
      const len = Math.hypot(tx, ty) || 1;
      tx /= len; ty /= len;
      const nx = -ty * side, ny = tx * side;
      outer.push(P(x + nx * r * 0.92, y + ny * r * 0.92, z - r * 0.18));
      inner.push(P(x - nx * r * 0.78, y - ny * r * 0.78, z + r * 0.25));
      ridge.push(P(x + nx * r * 0.18, y + ny * r * 0.18, z + r * 0.48));
    }

    ctx.save();
    ctx.shadowColor = pal.main;
    ctx.shadowBlur = 16;
    ctx.beginPath();
    ctx.moveTo(outer[0].x, outer[0].y);
    for (let i = 1; i < outer.length; i++) ctx.lineTo(outer[i].x, outer[i].y);
    for (let i = inner.length - 1; i >= 0; i--) ctx.lineTo(inner[i].x, inner[i].y);
    ctx.closePath();

    const gBase = outer[0], gTip = outer[outer.length - 1];
    const hg = ctx.createLinearGradient(gBase.x, gBase.y, gTip.x, gTip.y);
    hg.addColorStop(0.0, '#13243f');
    hg.addColorStop(0.28, pal.dark);
    hg.addColorStop(0.72, pal.main);
    hg.addColorStop(1.0, pal.bright);
    ctx.fillStyle = hg;
    ctx.fill();
    ctx.lineWidth = 2.0;
    ctx.strokeStyle = pal.bright;
    ctx.stroke();

    const tipScale = ridge[ridge.length - 1].s || 1;
    ctx.shadowBlur = 8;
    ctx.beginPath();
    ctx.moveTo(ridge[0].x, ridge[0].y);
    for (let i = 1; i < ridge.length; i++) ctx.lineTo(ridge[i].x, ridge[i].y);
    ctx.strokeStyle = 'rgba(255, 255, 255, 0.90)';
    ctx.lineWidth = Math.max(2.0, tipScale * 2.2);
    ctx.lineCap = 'round';
    ctx.stroke();
    ctx.restore();
  }

  function drawPremiumEar(ctx, side, P, pal, skin, earBounce) {
    const root = P(49 * side, -28 + earBounce * 2.4, -10);
    const s = root.s;
    ctx.save();
    ctx.translate(root.x, root.y);
    ctx.rotate(side * (0.10 + earBounce * 0.13));

    ctx.beginPath();
    ctx.moveTo(0, -5.5 * s);
    ctx.bezierCurveTo(side * 14 * s, -15.5 * s, side * 32 * s, -13.5 * s, side * 42 * s, -2.5 * s);
    ctx.bezierCurveTo(side * 35 * s, 11.5 * s, side * 16 * s, 14.5 * s, 0, 7.5 * s);
    ctx.closePath();

    const eg = ctx.createLinearGradient(0, -14 * s, side * 40 * s, 12 * s);
    eg.addColorStop(0.0, skin.earStops[0]);
    eg.addColorStop(0.55, skin.earStops[1]);
    eg.addColorStop(1.0, skin.earStops[2]);
    ctx.fillStyle = eg;
    ctx.strokeStyle = pal.rim;
    ctx.lineWidth = 2.0 * s;
    ctx.lineJoin = 'round';
    ctx.fill();
    ctx.stroke();

    ctx.beginPath();
    ctx.moveTo(side * 5 * s, -1.0 * s);
    ctx.bezierCurveTo(side * 15 * s, -8.5 * s, side * 27 * s, -7.2 * s, side * 34 * s, -1.2 * s);
    ctx.bezierCurveTo(side * 27 * s, 6.2 * s, side * 14 * s, 7.4 * s, side * 5 * s, 3.6 * s);
    ctx.closePath();
    ctx.fillStyle = pal.blush;
    ctx.fill();

    ctx.strokeStyle = 'rgba(15, 23, 42, 0.28)';
    ctx.lineWidth = 1.4 * s;
    ctx.lineCap = 'round';
    ctx.beginPath();
    ctx.moveTo(side * 8 * s, 1.2 * s);
    ctx.quadraticCurveTo(side * 19 * s, -2.2 * s, side * 29 * s, -0.5 * s);
    ctx.stroke();
    ctx.restore();
  }

  function drawHeart(ctx, hx, hy, size, fill, glow) {
    ctx.save();
    ctx.translate(hx, hy);
    ctx.shadowColor = glow || fill;
    ctx.shadowBlur = 16;
    ctx.fillStyle = fill;
    ctx.beginPath();
    const topCurveHeight = size * 0.30;
    ctx.moveTo(0, topCurveHeight);
    ctx.bezierCurveTo(0, 0, -size / 2, 0, -size / 2, topCurveHeight);
    ctx.bezierCurveTo(-size / 2, (size + topCurveHeight) / 2, 0, (size + topCurveHeight) / 1.25, 0, size);
    ctx.bezierCurveTo(0, (size + topCurveHeight) / 1.25, size / 2, (size + topCurveHeight) / 2, size / 2, topCurveHeight);
    ctx.bezierCurveTo(size / 2, 0, 0, 0, 0, topCurveHeight);
    ctx.closePath();
    ctx.fill();
    ctx.restore();
  }

  function drawStar(ctx, sx, sy, outerR, innerR, rot, fill, glow) {
    ctx.save();
    ctx.translate(sx, sy);
    ctx.rotate(rot || 0);
    ctx.shadowColor = glow || fill;
    ctx.shadowBlur = 16;
    ctx.fillStyle = fill;
    ctx.beginPath();
    for (let i = 0; i < 10; i++) {
      const rad = i % 2 === 0 ? outerR : innerR;
      const a = (i * Math.PI) / 5 - Math.PI / 2;
      const px = Math.cos(a) * rad;
      const py = Math.sin(a) * rad;
      if (i === 0) ctx.moveTo(px, py);
      else ctx.lineTo(px, py);
    }
    ctx.closePath();
    ctx.fill();
    ctx.restore();
  }

  function drawNostrilSteam(ctx, nl, nr, t, pal, boost, yaw) {
    const cycleLen = boost ? 1.45 : 2.25;
    const phase = (t % cycleLen) / cycleLen;
    if (phase > 0.65) return;
    const u = phase / 0.65;
    const alpha = Math.sin(u * Math.PI) * (boost ? 0.36 : 0.20);
    if (alpha <= 0.01) return;

    ctx.save();
    [nl, nr].forEach((pt, idx) => {
      const side = idx === 0 ? -1 : 1;
      const px = pt.x + side * (7 + u * 26) * pt.s + yaw * 8 * u;
      const py = pt.y + (6 + u * 22) * pt.s;
      const rad = (5 + u * 16) * pt.s;
      const g = ctx.createRadialGradient(px, py, rad * 0.1, px, py, rad);
      g.addColorStop(0, pal.steam + alpha.toFixed(3) + ')');
      g.addColorStop(1, pal.steam + '0)');
      ctx.fillStyle = g;
      ctx.beginPath();
      ctx.arc(px, py, rad, 0, Math.PI * 2);
      ctx.fill();
    });
    ctx.restore();
  }

  window.renderCyberBull3D = function(canvasOrId, t, mode, opts) {
    const cv = (typeof canvasOrId === 'string') ? document.getElementById(canvasOrId) : canvasOrId;
    if (!cv) return;
    const ctx = cv.getContext('2d');
    if (!ctx) return;

    const W = cv.width, H = cv.height;
    const o = opts || {};
    const exprId = EXPR_ALIAS[mode] || 'scan';
    const pal = EXPR_PALETTE[exprId] || EXPR_PALETTE.scan;
    const skin = SKIN_SNOW;
    const showRing = (o.showRing !== undefined) ? !!o.showRing : true;

    ctx.clearRect(0, 0, W, H);

    const speedMult = (exprId === 'dollar' || exprId === 'star' || exprId === 'bullish') ? 1.18 : 1.0;
    const phaseOff = o.phase || 0;
    const yaw   = Math.sin(t * 1.25 * speedMult + phaseOff) * 0.24 + Math.sin(t * 2.5 + phaseOff) * 0.04;
    const pitch = Math.sin(t * 1.65 * speedMult + 0.6 + phaseOff) * 0.12;
    const roll  = Math.sin(t * 1.05 + 0.4 + phaseOff) * 0.055;
    const bobY  = Math.sin(t * 3.1 + phaseOff) * (H * 0.016);
    const earBounce = Math.sin(t * 4.2 + phaseOff);

    const cx = W * 0.50;
    const cy = H * 0.53 + bobY;
    const sc = (Math.min(W, H) / 220.0) * 1.08;
    const P = makeProjector(cx, cy, sc, yaw, pitch, roll);

    // 1) 깔끔한 멀티 레이어 백라이트 아우라
    const aura = ctx.createRadialGradient(cx, cy, W * 0.04, cx, cy, W * 0.47);
    aura.addColorStop(0.0, pal.glow);
    aura.addColorStop(0.55, 'rgba(56, 189, 248, 0.14)');
    aura.addColorStop(1.0, 'rgba(0, 0, 0, 0)');
    ctx.save();
    ctx.globalAlpha = 0.58;
    ctx.fillStyle = aura;
    ctx.beginPath();
    ctx.arc(cx, cy, W * 0.47, 0, Math.PI * 2);
    ctx.fill();
    ctx.restore();

    // 하단 부유 섀도우
    ctx.save();
    ctx.fillStyle = 'rgba(0, 229, 255, 0.16)';
    ctx.beginPath();
    ctx.ellipse(cx, H * 0.91, 44 * sc, 6.2 * sc, 0, 0, Math.PI * 2);
    ctx.fill();
    ctx.restore();

    // 2) 소 잎사귀 귀 & 3D 곡선 발광 뿔
    const sideOrder = yaw >= 0 ? [-1, 1] : [1, -1];
    sideOrder.forEach(s => drawPremiumEar(ctx, s, P, pal, skin, earBounce));
    sideOrder.forEach(s => drawPremiumHorn(ctx, s, P, pal, skin, earBounce));

    // 3) 길고 둥근 3D 스노우화이트 황소 두상
    const headC = P(0, 4, 0);
    const hrX = 56 * headC.s;
    const hrY = 72 * headC.s;

    ctx.save();
    ctx.translate(headC.x, headC.y);
    ctx.rotate(roll);

    const defineHeadPath = () => {
      ctx.beginPath();
      ctx.moveTo(0, -hrY * 0.96);
      ctx.bezierCurveTo(hrX * 0.84, -hrY * 0.96, hrX * 1.04, -hrY * 0.48, hrX * 0.98, hrY * 0.04);
      ctx.bezierCurveTo(hrX * 0.94, hrY * 0.54, hrX * 0.78, hrY * 0.96, 0, hrY * 1.00);
      ctx.bezierCurveTo(-hrX * 0.78, hrY * 0.96, -hrX * 0.94, hrY * 0.54, -hrX * 0.98, hrY * 0.04);
      ctx.bezierCurveTo(-hrX * 1.04, -hrY * 0.48, -hrX * 0.84, -hrY * 0.96, 0, -hrY * 0.96);
      ctx.closePath();
    };

    defineHeadPath();
    const lX = -yaw * hrX * 0.85 - hrX * 0.24;
    const lY = -hrY * 0.54 - pitch * hrY * 0.42;
    const headGrad = ctx.createRadialGradient(lX, lY, hrX * 0.10, 0, hrY * 0.08, hrY * 1.32);
    headGrad.addColorStop(0.00, skin.headStops[0]);
    headGrad.addColorStop(0.38, skin.headStops[1]);
    headGrad.addColorStop(0.80, skin.headStops[2]);
    headGrad.addColorStop(1.00, skin.headStops[3]);
    ctx.fillStyle = headGrad;
    ctx.fill();

    ctx.save();
    defineHeadPath();
    ctx.clip();

    const bounceG = ctx.createRadialGradient(0, hrY * 1.06, hrX * 0.10, 0, hrY * 0.94, hrX * 0.98);
    bounceG.addColorStop(0.0, pal.glow);
    bounceG.addColorStop(1.0, 'rgba(0,0,0,0)');
    ctx.fillStyle = bounceG;
    ctx.fillRect(-hrX * 1.2, 0, hrX * 2.4, hrY * 1.2);

    const crownSpec = ctx.createLinearGradient(0, -hrY * 0.98, 0, -hrY * 0.42);
    crownSpec.addColorStop(0.0, skin.gloss);
    crownSpec.addColorStop(1.0, 'rgba(255,255,255,0)');
    ctx.fillStyle = crownSpec;
    ctx.fillRect(-hrX, -hrY, hrX * 2, hrY * 0.58);

    ctx.strokeStyle = skin.seamColor;
    ctx.lineWidth = 1.4 * sc;
    ctx.beginPath();
    ctx.moveTo(-hrX * 0.40, -hrY * 0.90);
    ctx.lineTo(-hrX * 0.28, -hrY * 0.52);
    ctx.moveTo(hrX * 0.40, -hrY * 0.90);
    ctx.lineTo(hrX * 0.28, -hrY * 0.52);
    ctx.stroke();
    ctx.restore();

    defineHeadPath();
    ctx.shadowColor = pal.main;
    ctx.shadowBlur = 18;
    ctx.lineWidth = 2.6 * sc;
    ctx.strokeStyle = pal.rim;
    ctx.stroke();
    ctx.restore();

    // 4) 슬림 곡면 OLED 블랙 바이저 + 스캔라인 + 글로우 테두리
    const visC = P(0, -18, 16);
    const vrX = 47 * visC.s;
    const vrY = 21.5 * visC.s;
    ctx.save();
    ctx.translate(visC.x, visC.y);
    ctx.rotate(roll);

    roundRectPath(ctx, -vrX - 3.0 * sc, -vrY - 3.0 * sc, (vrX + 3.0 * sc) * 2, (vrY + 3.0 * sc) * 2, (vrY + 3.0 * sc) * 0.80);
    ctx.fillStyle = skin.bezelOuter;
    ctx.fill();

    roundRectPath(ctx, -vrX, -vrY, vrX * 2, vrY * 2, vrY * 0.80);
    const visGrad = ctx.createLinearGradient(0, -vrY, 0, vrY);
    visGrad.addColorStop(0.0, '#111e38');
    visGrad.addColorStop(0.45, '#040812');
    visGrad.addColorStop(1.0, '#091226');
    ctx.fillStyle = visGrad;
    ctx.fill();

    ctx.save();
    ctx.clip();
    const scanShift = (t * 16 * sc) % (5.0 * sc);
    ctx.fillStyle = 'rgba(255, 255, 255, 0.045)';
    for (let syLine = -vrY - 5.0 * sc + scanShift; syLine < vrY; syLine += 5.0 * sc) {
      ctx.fillRect(-vrX, syLine, vrX * 2, 1.3 * sc);
    }
    ctx.restore();

    roundRectPath(ctx, -vrX, -vrY, vrX * 2, vrY * 2, vrY * 0.80);
    ctx.shadowColor = pal.main;
    ctx.shadowBlur = 14;
    ctx.lineWidth = 2.1 * sc;
    ctx.strokeStyle = pal.rim;
    ctx.stroke();
    ctx.restore();

    // 5) 은은한 볼터치
    const blL = P(-31, -8, 20), blR = P(31, -8, 20);
    [blL, blR].forEach(bp => {
      const br = 10.2 * bp.s;
      const bg = ctx.createRadialGradient(bp.x, bp.y, 1, bp.x, bp.y, br);
      bg.addColorStop(0, pal.blush);
      bg.addColorStop(1, 'rgba(255,115,175,0)');
      ctx.fillStyle = bg;
      ctx.beginPath();
      ctx.ellipse(bp.x, bp.y, br * 1.25, br * 0.70, roll, 0, Math.PI * 2);
      ctx.fill();
    });

    // 6) 8가지 선명한 LED 눈 표정 (시선 yaw/pitch 트래킹)
    const gazeX = yaw * 11.0;
    const gazeY = pitch * 6.5;
    const eyeL = P(-19 + gazeX * 0.35, -18 + gazeY * 0.30, 21);
    const eyeR = P( 19 + gazeX * 0.35, -18 + gazeY * 0.30, 21);
    const blinkMod = t % 3.0;
    const blinkScale = blinkMod > 2.84 ? Math.max(0.08, Math.abs(blinkMod - 2.92) / 0.08) : 1.0;

    const drawBigCuteEye = (pt, hScale, browTilt, sizeBoost) => {
      const mult = sizeBoost || 1.0;
      const erX = 11.4 * pt.s * mult;
      const erY = 12.4 * pt.s * hScale * mult;
      ctx.save();
      ctx.translate(pt.x, pt.y);
      ctx.rotate(roll);
      ctx.shadowColor = pal.main;
      ctx.shadowBlur = 18;
      const eg = ctx.createRadialGradient(0, -erY * 0.2, erX * 0.1, 0, 0, erY * 1.15);
      eg.addColorStop(0.0, pal.bright);
      eg.addColorStop(0.55, pal.main);
      eg.addColorStop(1.0, pal.dark);
      ctx.fillStyle = eg;
      roundRectPath(ctx, -erX, -erY, erX * 2, erY * 2, Math.min(erX, erY));
      ctx.fill();

      if (browTilt && hScale > 0.5) {
        ctx.shadowBlur = 0;
        ctx.fillStyle = '#050a16';
        ctx.beginPath();
        ctx.moveTo(-erX * 1.25, -erY * 1.15);
        ctx.lineTo(erX * 1.25, -erY * 1.15);
        ctx.lineTo(erX * 1.25, browTilt > 0 ? -erY * 0.16 : -erY * 0.88);
        ctx.lineTo(-erX * 1.25, browTilt > 0 ? -erY * 0.88 : -erY * 0.16);
        ctx.closePath();
        ctx.fill();
      }

      if (hScale > 0.45) {
        ctx.shadowBlur = 0;
        const pOffX = Math.max(-erX * 0.36, Math.min(erX * 0.36, gazeX * 0.65 * pt.s));
        const pOffY = Math.max(-erY * 0.34, Math.min(erY * 0.34, gazeY * 0.65 * pt.s));
        ctx.fillStyle = '#ffffff';
        ctx.beginPath();
        ctx.arc(-erX * 0.24 + pOffX, -erY * 0.26 + pOffY, erX * 0.35, 0, Math.PI * 2);
        ctx.fill();
        ctx.beginPath();
        ctx.arc(erX * 0.28 + pOffX, erY * 0.26 + pOffY, erX * 0.17, 0, Math.PI * 2);
        ctx.fill();
      }
      ctx.restore();
    };

    if (exprId === 'scan') {
      drawBigCuteEye(eyeL, blinkScale, 0, 1.0);
      drawBigCuteEye(eyeR, blinkScale, 0, 1.0);
    } else if (exprId === 'wink') {
      drawBigCuteEye(eyeL, 1.0, 0, 1.02);
      ctx.save();
      ctx.translate(eyeR.x, eyeR.y);
      ctx.rotate(roll);
      ctx.shadowColor = pal.main;
      ctx.shadowBlur = 18;
      ctx.strokeStyle = pal.bright;
      ctx.lineWidth = 4.8 * eyeR.s;
      ctx.lineCap = 'round';
      ctx.lineJoin = 'round';
      ctx.beginPath();
      ctx.moveTo(9.2 * eyeR.s, -6.4 * eyeR.s);
      ctx.quadraticCurveTo(-8.2 * eyeR.s, 0, 9.2 * eyeR.s, 6.4 * eyeR.s);
      ctx.stroke();
      ctx.restore();
      const spP = 0.72 + 0.28 * Math.sin(t * 7.5);
      const spPt = P(43, -36, 22);
      drawStar(ctx, spPt.x, spPt.y, 9.2 * spPt.s * spP, 3.5 * spPt.s * spP, t * 2.2, '#fff7cc', '#ffd166');
    } else if (exprId === 'heart') {
      const beat = 1.0 + Math.abs(Math.sin(t * 5.4)) * 0.14;
      drawHeart(ctx, eyeL.x, eyeL.y - 7.8 * eyeL.s * beat, 13.8 * eyeL.s * beat, '#ff4d8d', '#ff4d8d');
      drawHeart(ctx, eyeR.x, eyeR.y - 7.8 * eyeR.s * beat, 13.8 * eyeR.s * beat, '#ff4d8d', '#ff4d8d');
      for (let k = 0; k < 4; k++) {
        const u = (t * 0.65 + k * 0.25) % 1.0;
        const hx = cx + (k % 2 === 0 ? -74 : 74) * sc + Math.sin(u * 5 + k) * 7 * sc;
        const hy = cy - (14 + u * 66) * sc;
        ctx.save();
        ctx.globalAlpha = Math.sin(u * Math.PI) * 0.9;
        drawHeart(ctx, hx, hy, (6.5 + (k % 2) * 2.0) * sc, '#ff77aa', '#ff4d8d');
        ctx.restore();
      }
    } else if (exprId === 'dollar') {
      const bounce = 1.0 + Math.abs(Math.sin(t * 6.2)) * 0.14;
      [eyeL, eyeR].forEach(pt => {
        ctx.save();
        ctx.translate(pt.x, pt.y);
        ctx.rotate(roll + Math.sin(t * 5.2) * 0.08);
        ctx.scale(bounce, bounce);
        ctx.shadowColor = '#00ff9d';
        ctx.shadowBlur = 18;
        ctx.font = '900 ' + Math.round(26 * pt.s) + 'px Inter, sans-serif';
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        const dg = ctx.createLinearGradient(0, -13 * pt.s, 0, 13 * pt.s);
        dg.addColorStop(0.0, '#fef08a');
        dg.addColorStop(0.55, '#00ff9d');
        dg.addColorStop(1.0, '#10b981');
        ctx.fillStyle = dg;
        ctx.fillText('$', 0, 1.5 * pt.s);
        ctx.restore();
      });
      for (let k = 0; k < 4; k++) {
        const u = (t * 0.72 + k * 0.25) % 1.0;
        const dx = cx + (k % 2 === 0 ? -74 : 74) * sc;
        const dy = cy - (10 + u * 66) * sc;
        ctx.save();
        ctx.globalAlpha = Math.sin(u * Math.PI) * 0.88;
        ctx.fillStyle = k % 2 === 0 ? '#ffd166' : '#00ff9d';
        ctx.font = '900 ' + Math.round(15 * sc) + 'px Inter, sans-serif';
        ctx.fillText('$', dx, dy);
        ctx.restore();
      }
    } else if (exprId === 'happy') {
      [eyeL, eyeR].forEach(pt => {
        ctx.save();
        ctx.translate(pt.x, pt.y);
        ctx.rotate(roll);
        ctx.shadowColor = pal.main;
        ctx.shadowBlur = 18;
        ctx.strokeStyle = pal.bright;
        ctx.lineWidth = 4.8 * pt.s;
        ctx.lineCap = 'round';
        ctx.beginPath();
        ctx.arc(0, 4.5 * pt.s, 10.6 * pt.s, Math.PI * 1.12, Math.PI * 1.88);
        ctx.stroke();
        ctx.restore();
      });
    } else if (exprId === 'star') {
      const pulse = 1.0 + Math.sin(t * 7.5) * 0.13;
      drawStar(ctx, eyeL.x, eyeL.y, 13.8 * eyeL.s * pulse, 5.8 * eyeL.s * pulse, t * 1.5, '#ffd166', '#ffd166');
      drawStar(ctx, eyeR.x, eyeR.y, 13.8 * eyeR.s * pulse, 5.8 * eyeR.s * pulse, -t * 1.5, '#ffd166', '#ffd166');
    } else if (exprId === 'spotted') {
      drawBigCuteEye(eyeL, 1.0, 0, 1.08);
      drawBigCuteEye(eyeR, 1.0, 0, 1.08);
      const exPt = P(0, -96 + Math.sin(t * 9) * 3.5, 16);
      ctx.save();
      ctx.shadowColor = '#ffd166';
      ctx.shadowBlur = 16;
      ctx.fillStyle = '#ffd166';
      ctx.font = '900 ' + Math.round(28 * exPt.s) + 'px Inter, sans-serif';
      ctx.textAlign = 'center';
      ctx.fillText('!', exPt.x, exPt.y);
      ctx.restore();
    } else if (exprId === 'bullish') {
      drawBigCuteEye(eyeL, blinkScale, 1, 1.0);
      drawBigCuteEye(eyeR, blinkScale, -1, 1.0);
    }

    // 7) 작은 콧구멍 2개 + 골드 코뚜레 (돼지코 패드·테두리 없음)
    const nl = P(-11.5, 24, 31);
    const nr = P( 11.5, 24, 31);
    [nl, nr].forEach((nPt, idx) => {
      const side = idx === 0 ? -1 : 1;
      ctx.save();
      ctx.translate(nPt.x, nPt.y);
      ctx.rotate(side * -0.34 + roll);
      ctx.fillStyle = skin.nostrilFill;
      ctx.beginPath();
      ctx.ellipse(0, 0, 3.8 * nPt.s, 2.1 * nPt.s, 0, 0, Math.PI * 2);
      ctx.fill();
      ctx.strokeStyle = pal.rim;
      ctx.lineWidth = 1.1 * nPt.s;
      ctx.stroke();
      ctx.restore();
    });

    if (showRing) {
      const ringC = P(-yaw * 2.8, 32.0, 32);
      ctx.save();
      ctx.shadowColor = '#ffd166';
      ctx.shadowBlur = 12;
      ctx.strokeStyle = '#ffd166';
      ctx.lineWidth = 2.8 * ringC.s;
      ctx.lineCap = 'round';
      ctx.beginPath();
      ctx.arc(ringC.x, ringC.y, 5.2 * ringC.s, -0.22, Math.PI + 0.22);
      ctx.stroke();
      ctx.restore();
    }

    // 8) 코와 완전히 분리된 하단 표정별 입
    const mouthC = P(0, 54, 25);
    ctx.save();
    ctx.translate(mouthC.x, mouthC.y);
    ctx.rotate(roll);
    const ms = mouthC.s;
    ctx.strokeStyle = skin.mouthInk;
    ctx.fillStyle = skin.mouthCavity;
    ctx.lineWidth = 2.4 * ms;
    ctx.lineCap = 'round';
    ctx.lineJoin = 'round';

    if (exprId === 'heart' || exprId === 'happy' || exprId === 'star') {
      ctx.beginPath();
      ctx.moveTo(-11.5 * ms, -2.0 * ms);
      ctx.quadraticCurveTo(0, 9.2 * ms, 11.5 * ms, -2.0 * ms);
      ctx.quadraticCurveTo(0, 2.2 * ms, -11.5 * ms, -2.0 * ms);
      ctx.fill();
      ctx.stroke();
    } else if (exprId === 'dollar') {
      const grin = 10.5 + Math.sin(t * 6.0) * 1.5;
      ctx.beginPath();
      ctx.moveTo(-13.0 * ms, -1.5 * ms);
      ctx.quadraticCurveTo(0, grin * ms, 13.0 * ms, -1.5 * ms);
      ctx.stroke();
    } else if (exprId === 'spotted') {
      const openR = (5.0 + Math.abs(Math.sin(t * 7.0)) * 2.0) * ms;
      ctx.beginPath();
      ctx.ellipse(0, 1.8 * ms, openR * 0.85, openR, 0, 0, Math.PI * 2);
      ctx.fill();
      ctx.stroke();
    } else if (exprId === 'bullish') {
      ctx.beginPath();
      ctx.moveTo(-11.0 * ms, 1.5 * ms);
      ctx.quadraticCurveTo(-5.5 * ms, -2.4 * ms, 0, 1.0 * ms);
      ctx.quadraticCurveTo(5.5 * ms, 4.4 * ms, 11.0 * ms, 0.5 * ms);
      ctx.stroke();
    } else {
      ctx.beginPath();
      ctx.moveTo(-9.5 * ms, 0);
      ctx.quadraticCurveTo(0, 5.4 * ms, 9.5 * ms, 0);
      ctx.stroke();
    }
    ctx.restore();

    // 9) 콧김 분사
    drawNostrilSteam(ctx, nl, nr, t, pal, exprId === 'bullish' || !!o.steamBoost, yaw);
  };
})();
"""


# =============================================================================
# 5. 공용 고품질 AI 신경망 엔진 2초 오프닝 오버레이 (960x820 대응 · 귀여운 3D 황소 코어)
# =============================================================================
AI_INTRO_CSS = f"""
#ai-intro{{position:absolute;inset:0;width:{CHART_CSS_W}px;height:{CHART_BOX_H}px;z-index:40;opacity:0;pointer-events:none;background:radial-gradient(circle at 50% 53%,#0d2444 0%,#061022 56%,#030712 100%);overflow:hidden;transform-origin:center center}}
#ai-intro-cv{{position:absolute;inset:0;width:{CHART_CSS_W}px;height:{CHART_BOX_H}px;z-index:2}}
.ai-top-banner{{position:absolute;top:14px;left:22px;right:22px;z-index:8;display:flex;flex-direction:column;align-items:center;gap:5px}}
.ai-sys-kicker{{font-size:12px;font-weight:900;color:#67e8f9;letter-spacing:2.4px}}
.ai-target-row{{display:flex;align-items:center;gap:14px;background:rgba(6,16,34,0.86);border:1.8px solid rgba(0,229,255,0.65);border-radius:14px;padding:8px 24px;box-shadow:0 0 28px rgba(0,229,255,0.26)}}
.ai-target-sym{{font-size:32px;font-weight:900;color:#ffffff;letter-spacing:0.6px;text-shadow:0 0 18px rgba(0,229,255,0.75)}}
.ai-target-badge{{font-size:14px;font-weight:900;padding:5px 14px;border-radius:8px;letter-spacing:0.8px}}
.ai-badge-sig{{background:linear-gradient(90deg,#0284c7,#00e5ff);color:#04101f}}
.ai-badge-prof{{background:linear-gradient(90deg,#059669,#00ff9d);color:#04101f}}
.ai-hub-core{{position:absolute;left:50%;top:53%;transform:translate(-50%,-50%);z-index:8;display:flex;flex-direction:column;align-items:center}}
.ai-hub-pill{{margin-top:-10px;font-size:13px;font-weight:900;color:#ecfeff;background:rgba(4,14,30,0.92);border:1.8px solid #00e5ff;padding:4px 16px;border-radius:999px;letter-spacing:1.2px;box-shadow:0 0 18px rgba(0,229,255,0.55)}}
.ai-bot-status{{position:absolute;bottom:18px;left:50%;transform:translateX(-50%);z-index:8;background:rgba(6,16,34,0.90);border:1.4px solid rgba(0,255,157,0.55);border-radius:999px;padding:6px 22px;font-size:13px;font-weight:900;color:#a7f3d0;letter-spacing:0.8px;white-space:nowrap;box-shadow:0 0 18px rgba(0,255,157,0.22)}}
"""


def build_ai_intro_html(sym_title, badge_txt, is_profit=False, footer_stat=""):
    """AI 신경망 엔진 2초 오프닝 HTML (중앙 236x250 귀여운 3D 스노우화이트 황소 코어)"""
    b_cls = "ai-badge-prof" if is_profit else "ai-badge-sig"
    return f"""
    <div id="ai-intro">
      <canvas id="ai-intro-cv" width="{CHART_CSS_W}" height="{CHART_BOX_H}"></canvas>
      <div class="ai-top-banner">
        <span class="ai-sys-kicker">◈ {BRAND_NAME} NEURAL ENGINE · CAPTURE-TIME TELEMETRY</span>
        <div class="ai-target-row">
          <span class="ai-target-sym">{html.escape(sym_title)}</span>
          <span class="ai-target-badge {b_cls}">{html.escape(badge_txt)}</span>
        </div>
      </div>
      <div class="ai-hub-core">
        <canvas id="hub-bull-cv" width="472" height="500" style="width:236px;height:250px;display:block"></canvas>
        <span class="ai-hub-pill" id="ai-hub-pill">NEURAL SCANNING...</span>
      </div>
      <div class="ai-bot-status" id="ai-bot-status">{html.escape(footer_stat)}</div>
    </div>
"""


def get_ai_intro_js():
    """AI 신경망 엔진 오버레이 (기본 1~4s 또는 startSec~endSec 동적 윈도우 · 감지 포착 2초전 전환 지원)"""
    return r"""
const aiIntroEl = document.getElementById('ai-intro');
const aiIntroCanvasEl = document.getElementById('ai-intro-cv');
const aiIntroCv = aiIntroCanvasEl ? aiIntroCanvasEl.getContext('2d') : null;
const aiKnot = [];
for(let i=0;i<240;i++){
  const u=(i/240)*Math.PI*2;
  const r=Math.cos(3*u)+2.30;
  aiKnot.push({
    x:r*Math.cos(2*u), y:r*Math.sin(2*u), z:-Math.sin(3*u)*1.4,
    col: i%3===0 ? '#00ff9d' : (i%3===1 ? '#00e5ff' : '#60a5fa'),
    sz: 1.8 + (i%3)*0.95
  });
}

function aiRoundRect(ctx, x, y, w, h, r){
  const rr = Math.min(r, w/2, h/2);
  ctx.beginPath();
  ctx.moveTo(x+rr, y);
  ctx.arcTo(x+w, y, x+w, y+h, rr);
  ctx.arcTo(x+w, y+h, x, y+h, rr);
  ctx.arcTo(x, y+h, x, y, rr);
  ctx.arcTo(x, y, x+w, y, rr);
  ctx.closePath();
}

function renderAIIntroOverlay(t, startSec, endSec){
  if(!aiIntroEl || !aiIntroCv) return;
  const sT = (typeof startSec === 'number' && isFinite(startSec)) ? startSec : 1.0;
  const eT = (typeof endSec === 'number' && isFinite(endSec)) ? endSec : (sT + 3.0);
  if(t < sT || t >= eT){
    aiIntroEl.style.opacity = '0';
    aiIntroEl.style.filter = 'none';
    aiIntroEl.style.transform = 'scale(1)';
    return;
  }
  const span = Math.max(1.0, eT - sT);
  const dt = t - sT;
  const isCompactWin = (span <= 2.35);
  const holdEnd = isCompactWin ? (span * 0.72) : 2.0;
  const fadeDur = isCompactWin ? Math.max(0.25, span - holdEnd) : 1.0;
  let op = 1.0, blurPx = 0.0, scVal = 1.0;
  if(dt > holdEnd){
    const fp = Math.min(1.0, (dt - holdEnd) / fadeDur);
    const ease = fp * fp * (3 - 2 * fp);
    op = Math.max(0.0, 1.0 - ease);
    blurPx = ease * 14.0;
    scVal = 1.0 + ease * 0.06;
  }
  aiIntroEl.style.opacity = op.toFixed(3);
  aiIntroEl.style.filter = blurPx > 0.1 ? ('blur(' + blurPx.toFixed(1) + 'px)') : 'none';
  aiIntroEl.style.transform = 'scale(' + scVal.toFixed(3) + ')';

  const W = aiIntroCanvasEl.width || 960;
  const H = aiIntroCanvasEl.height || 820;
  const cx = W * 0.5, cy = H * 0.527;
  aiIntroCv.clearRect(0,0,W,H);

  aiIntroCv.strokeStyle='rgba(0,229,255,0.06)'; aiIntroCv.lineWidth=1;
  for(let x=0;x<W;x+=48){aiIntroCv.beginPath();aiIntroCv.moveTo(x,0);aiIntroCv.lineTo(x,H);aiIntroCv.stroke();}
  for(let y=0;y<H;y+=48){aiIntroCv.beginPath();aiIntroCv.moveTo(0,y);aiIntroCv.lineTo(W,y);aiIntroCv.stroke();}

  [124, 168, 212].forEach((r, idx)=>{
    const pr = r + Math.sin(dt*5.0 - idx)*3.5;
    aiIntroCv.beginPath(); aiIntroCv.arc(cx, cy, pr, 0, Math.PI*2);
    aiIntroCv.strokeStyle = 'rgba(0,229,255,' + (0.30 - idx*0.08).toFixed(2) + ')';
    aiIntroCv.lineWidth = idx===0 ? 2.2 : 1.2;
    aiIntroCv.setLineDash(idx===1 ? [8,6] : []);
    aiIntroCv.stroke();
  });
  aiIntroCv.setLineDash([]);
  aiIntroCv.save(); aiIntroCv.translate(cx, cy); aiIntroCv.rotate(dt * 0.55);
  for(let k=0;k<36;k++){
    const a = (k/36)*Math.PI*2;
    const r0 = k%3===0 ? 176 : 182, r1 = 190;
    aiIntroCv.beginPath();
    aiIntroCv.moveTo(Math.cos(a)*r0, Math.sin(a)*r0);
    aiIntroCv.lineTo(Math.cos(a)*r1, Math.sin(a)*r1);
    aiIntroCv.strokeStyle = k%3===0 ? 'rgba(0,255,157,0.58)' : 'rgba(0,229,255,0.28)';
    aiIntroCv.lineWidth = k%3===0 ? 2 : 1;
    aiIntroCv.stroke();
  }
  aiIntroCv.restore();

  const rotY = dt * 1.25, rotX = 0.52 + Math.sin(dt * 1.0) * 0.25;
  const cY=Math.cos(rotY), sY=Math.sin(rotY), cX=Math.cos(rotX), sX=Math.sin(rotX);
  const proj=[];
  for(let i=0;i<aiKnot.length;i++){
    const p=aiKnot[i];
    const x1=p.x*cY - p.z*sY, z1=p.x*sY + p.z*cY;
    const y2=p.y*cX - z1*sX, z2=p.y*sX + z1*cX;
    const sc=405/(5.8 + z2);
    proj.push({sx:cx + x1*sc*0.90, sy:cy + y2*sc*0.76, z:z2, col:p.col, sz:p.sz});
  }
  aiIntroCv.beginPath();
  for(let i=0;i<proj.length;i++){
    const a=proj[i], b=proj[(i+1)%proj.length];
    aiIntroCv.moveTo(a.sx,a.sy); aiIntroCv.lineTo(b.sx,b.sy);
  }
  aiIntroCv.strokeStyle='rgba(0,229,255,0.22)'; aiIntroCv.lineWidth=1.4; aiIntroCv.stroke();
  proj.forEach(p=>{
    aiIntroCv.globalAlpha = Math.max(0.18, Math.min(0.95, (3.2 - p.z)/4.4));
    aiIntroCv.fillStyle = p.col;
    aiIntroCv.beginPath(); aiIntroCv.arc(p.sx, p.sy, p.sz, 0, Math.PI*2); aiIntroCv.fill();
  });
  aiIntroCv.globalAlpha = 1.0;

  const nodes = (typeof C !== 'undefined' && C && C.aiNodes) ? C.aiNodes : [];
  nodes.forEach((nd)=>{
    const isL = (nd.side === 'L');
    const bw = 206, bh = 64, bx = nd.x - bw/2, by = nd.y - bh/2;
    const ax = isL ? (bx + bw) : bx;
    const ay = nd.y;
    const midX = isL ? (ax + cx)*0.52 : (ax + cx)*0.48;
    const midY = ay * 0.62 + cy * 0.38;

    const popDelay = isCompactWin ? 0.075 : 0.11;
    const popAt = nd.order * popDelay;
    const popA = Math.max(0, Math.min(1, (dt - popAt) / 0.22));
    const wave = 0.5 + 0.5 * Math.sin(dt * nd.freq + nd.phase);
    const isHot = (popA >= 0.9 && wave > 0.60);
    if(popA <= 0.01) return;

    aiIntroCv.save();
    aiIntroCv.globalAlpha = popA;

    aiIntroCv.beginPath();
    aiIntroCv.moveTo(ax, ay);
    aiIntroCv.quadraticCurveTo(midX, midY, cx, cy);
    aiIntroCv.strokeStyle = isHot ? nd.col : 'rgba(56,189,248,0.24)';
    aiIntroCv.lineWidth = isHot ? 2.6 : 1.3;
    aiIntroCv.stroke();

    for(let k=0;k<2;k++){
      let u = ((dt * nd.spd + nd.pOff + k*0.5) % 1.0);
      if(nd.dir < 0) u = 1.0 - u;
      const inv = 1.0 - u;
      const px = inv*inv*ax + 2*inv*u*midX + u*u*cx;
      const py = inv*inv*ay + 2*inv*u*midY + u*u*cy;
      aiIntroCv.save();
      aiIntroCv.shadowColor = nd.col; aiIntroCv.shadowBlur = 14;
      aiIntroCv.fillStyle = '#ffffff';
      aiIntroCv.beginPath(); aiIntroCv.arc(px, py, isHot ? 4.6 : 3.2, 0, Math.PI*2); aiIntroCv.fill();
      aiIntroCv.fillStyle = nd.col;
      aiIntroCv.beginPath(); aiIntroCv.arc(px, py, isHot ? 2.8 : 1.9, 0, Math.PI*2); aiIntroCv.fill();
      aiIntroCv.restore();
    }

    aiIntroCv.fillStyle = isHot ? 'rgba(12,30,58,0.96)' : 'rgba(7,16,34,0.90)';
    aiIntroCv.strokeStyle = isHot ? nd.col : 'rgba(56,189,248,0.42)';
    aiIntroCv.lineWidth = isHot ? 2.3 : 1.3;
    if(isHot){ aiIntroCv.shadowColor = nd.col; aiIntroCv.shadowBlur = 16; }
    aiRoundRect(aiIntroCv, bx, by, bw, bh, 10);
    aiIntroCv.fill(); aiIntroCv.stroke();
    aiIntroCv.shadowBlur = 0;

    aiIntroCv.fillStyle = nd.col;
    aiIntroCv.fillRect(bx, by+10, 4, bh-20);

    aiIntroCv.fillStyle = nd.col;
    aiIntroCv.beginPath(); aiIntroCv.arc(bx+16, by+17, 4, 0, Math.PI*2); aiIntroCv.fill();
    aiIntroCv.fillStyle = '#94a3b8'; aiIntroCv.font = '800 11.5px sans-serif';
    aiIntroCv.fillText(nd.name, bx+26, by+21);

    aiIntroCv.fillStyle = isHot ? '#00ff9d' : 'rgba(148,163,184,0.65)';
    aiIntroCv.font = '900 10px Consolas,monospace';
    aiIntroCv.textAlign = 'right';
    aiIntroCv.fillText(isHot ? 'SYNC ✓' : 'OK', bx+bw-10, by+20);
    aiIntroCv.textAlign = 'left';

    aiIntroCv.fillStyle = '#ffffff'; aiIntroCv.font = '900 16.5px Consolas,sans-serif';
    aiIntroCv.fillText(nd.val, bx+14, by+44);

    const gx = bx+14, gy = by+52, gw = bw-28, gh = 5;
    aiIntroCv.fillStyle = 'rgba(255,255,255,0.10)';
    aiIntroCv.fillRect(gx, gy, gw, gh);
    const fillW = gw * (nd.bar / 100.0) * Math.min(1.0, (dt - popAt + 0.08) / 0.45);
    aiIntroCv.fillStyle = nd.col;
    aiIntroCv.fillRect(gx, gy, Math.max(4, fillW), gh);

    aiIntroCv.restore();
  });

  const lockAt = isCompactWin ? (span * 0.52) : 1.25;
  const hubMode = dt > lockAt ? 'star' : 'scan';
  if(window.renderCyberBull3D){
    window.renderCyberBull3D('hub-bull-cv', t, hubMode, { phase: 0.5, steamBoost: dt > (lockAt * 0.8), showRing: true });
  }
  const hp = document.getElementById('ai-hub-pill');
  if(hp){
    hp.style.borderColor = dt > lockAt ? '#ffd166' : '#00e5ff';
    hp.textContent = dt > lockAt ? 'AI LOCK-ON VERIFIED ★' : 'NEURAL SCANNING...';
  }
}
"""
# === END OF FILE ===