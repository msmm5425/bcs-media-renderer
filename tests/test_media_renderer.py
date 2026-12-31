import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import api
import config as cfg
import dispatch_weekly_review as dwr
import render_batch_video_runner as rbvr
import render_weekly_review_runner as rwrr
import video_signal as _vsm
import video_signal_v2 as _v2m


class TestMediaRendererPublicRepo(unittest.TestCase):
    def test_zero_strategy_or_learning_files_in_public_repo(self):
        """Public media renderer MUST NEVER contain scanner strategy logic or learning DBs."""
        root = Path(__file__).resolve().parent.parent
        forbidden = (
            "analyzer.py",
            "scanner.py",
            "postmortem.py",
            "wave_engine.py",
            "orderflow_shield.py",
            "dual_universe.py",
            "paid_alerts.py",
            "structure_levels.py",
            "worker_sync.py",
            "run_scanner.py",
            "run_tracker.py",
            "shadow_learning.py",
            "top5_dna_profile.json",
            "postmortem_db.json",
            "analyzer_history.json",
        )
        for fname in forbidden:
            self.assertFalse((root / fname).exists(), f"Forbidden strategy file leaked into public repo: {fname}")

    def test_sanitize_public_log_masks_tokens(self):
        raw = "bot=123456789:AAFAKE_DUMMY_BOT_TOKEN_TEST_12345 pat=github_pat_DUMMY_TEST_123 yt=GOCSPX-DUMMY_TEST_123 ref=1//0eDUMMY_REFRESH_TOKEN_TEST_12345"
        masked = cfg.sanitize_public_log(raw)
        self.assertNotIn("AAFAKE_DUMMY", masked)
        self.assertNotIn("github_pat_", masked)
        self.assertNotIn("GOCSPX-", masked)
        self.assertNotIn("1//0eDUMMY", masked)

    def test_x_2coin_render_sends_only_photo_and_video_no_1st_reply_no_free_video(self):
        with tempfile.TemporaryDirectory() as td:
            payload_p = os.path.join(td, "x_payload.json")
            Path(payload_p).write_text(
                json.dumps(
                    {
                        "mode": "x_2coin",
                        "batch_id": "X2_TEST",
                        "items": [
                            {"symbol": "SOLUSDT", "exchange": "BINANCE", "ref_price": 180.0, "sl_price": 169.2, "candles_15m": []},
                            {"symbol": "ARBUSDT", "exchange": "BYBIT_EXCLUSIVE", "ref_price": 1.2, "sl_price": 1.128, "candles_15m": []},
                        ],
                    }
                ),
                encoding="utf-8",
            )

            def _fake_norm(src, dst):
                Path(dst).write_bytes(b"\x00" * 2048)
                return True, ""

            def _fake_concat(clips, dst):
                Path(dst).write_bytes(b"\x00" * 4096)
                return True, ""

            with (
                mock.patch.object(api, "fetch_klines", api.fetch_klines),
                mock.patch.object(api, "fetch_binance_klines_direct", api.fetch_binance_klines_direct),
                mock.patch.object(_vsm, "fetch_exact_bybit_klines", _vsm.fetch_exact_bybit_klines),
                mock.patch.object(_vsm, "_load_signal_chart_df", _vsm._load_signal_chart_df),
                mock.patch.object(rbvr, "TMP_VIDEOS_DIR", os.path.join(td, "tv")),
                mock.patch.object(rbvr, "TMP_CHARTS_DIR", os.path.join(td, "tc")),
                mock.patch.object(_v2m, "generate_signal_chart_video_bytes_v2", return_value={"video": b"\x00" * 2048, "thumb_bytes": b"\x89PNG" + b"\x00" * 64, "duration": 60.0}),
                mock.patch.object(rbvr, "normalize_clip_stream_uniform", side_effect=_fake_norm),
                mock.patch.object(rbvr, "concat_mp4_lossless_copy", side_effect=_fake_concat),
                mock.patch.object(rbvr, "probe_audio_duration_sec", return_value=60.0),
                mock.patch.object(rbvr, "ensure_mp4_under_max_bytes"),
                mock.patch.object(rbvr, "_tg_send_photo", return_value=True) as m_photo,
                mock.patch.object(rbvr, "_tg_send_video", return_value=True) as m_video,
                mock.patch.object(rbvr, "_tg_send_message", return_value=True) as m_msg,
                mock.patch.dict(
                    os.environ,
                    {
                        "TELEGRAM_BOT_TOKEN": "pay_tok",
                        "ADMIN_TELEGRAM_ID": "111222333",
                        "OPERATOR_BOT_TOKEN": "op_tok",
                        "OPERATOR_CHAT_ID": "111222333",
                        "TELEGRAM_SEND_DETECTION_VIDEO": "false",
                        "FREE_CHANNEL_ID": "-100999888777",
                        "FREE_CHANNEL_URL": "https://t.me/example_free",
                    },
                    clear=False,
                ),
            ):
                res = rbvr.render_batch_from_payload(payload_p)

            self.assertTrue(res["ok"])
            self.assertEqual(res["mode"], "x_2coin")
            self.assertFalse(res["operator_video_sent"])
            self.assertEqual(m_photo.call_count, 0)
            self.assertEqual(m_video.call_count, 0)
            self.assertEqual(m_msg.call_count, 0)

    def test_weekly_review_video_operator_only_and_protected_text_free_channel(self):
        import cinema_report_engine as cre

        cap, mk = dwr.build_weekly_review_caption(
            {"peak_move_avg_7d_display": "+16.4%", "avg_sl_display": "-6.0%"},
            [{"symbol": "SOLUSDT", "peak_pct_7d": 24.5}],
            [{"symbol": "ARBUSDT", "ref_price": 1.0, "sl_price": 0.94, "status": "SL_HIT"}],
            bot_username="bcs_pay_bot",
            date_label="2026-12-27",
            youtube_url="https://youtu.be/mon123",
            include_cta=True,
        )
        self.assertNotIn("<pre>", cap)
        self.assertNotIn("<code>", cap)
        self.assertNotIn("Peak Move Avg", cap)
        self.assertNotIn("Avg SL", cap)
        self.assertEqual(mk["inline_keyboard"][0][0]["url"], "https://youtu.be/mon123")
        self.assertEqual(mk["inline_keyboard"][1][0]["url"], "https://t.me/bcs_pay_bot?start=weekly")

        with tempfile.TemporaryDirectory() as td:
            wp = os.path.join(td, "weekly.json")
            Path(wp).write_text(
                json.dumps(
                    {
                        "date_str": "2026-12-21 ~ 2026-12-27",
                        "metrics": {"peak_move_avg_7d_display": "+16.4%", "avg_sl_display": "-6.0%"},
                        "top2": [
                            {"symbol": "SOLUSDT", "ref_price": 100.0, "sl_price": 94.0, "peak_pct_7d": 24.5, "hold_time": "14h 20m", "exchange": "BINANCE"},
                            {"symbol": "AVAXUSDT", "ref_price": 30.0, "sl_price": 28.2, "peak_pct_7d": 18.0, "hold_time": "9h 10m", "exchange": "BYBIT_EXCLUSIVE"},
                        ],
                        "sl2": [
                            {"symbol": "ARBUSDT", "ref_price": 1.0, "sl_price": 0.94, "sl_pct": -6.0, "post_high_pct": 12.5, "status": "SL_HIT"},
                            {"symbol": "OPUSDT", "ref_price": 2.0, "sl_price": 1.88, "sl_pct": -6.0, "post_high_pct": 4.0, "status": "SL_HIT"},
                        ],
                    }
                ),
                encoding="utf-8",
            )
            calls = []

            def _fake_cinema(bundle, items, out_dir, prefix="monday"):
                os.makedirs(out_dir, exist_ok=True)
                mp4 = os.path.join(out_dir, f"{prefix}.mp4")
                thm = os.path.join(out_dir, f"{prefix}.png")
                wav = os.path.join(out_dir, f"{prefix}.wav")
                Path(mp4).write_bytes(b"\x00" * 2048)
                Path(thm).write_bytes(b"\x89PNG" + b"\x00" * 64)
                Path(wav).write_bytes(b"\x00" * 64)
                return mp4, thm, wav

            def _fake_post(url, data=None, json=None, files=None, timeout=120):
                calls.append({"url": url, "data": data, "json": json})
                return mock.Mock(status_code=200)

            with (
                mock.patch.object(cre, "render_cinema_mp4_and_thumb", side_effect=_fake_cinema),
                mock.patch.object(cre, "_tg_send_photo", return_value=True) as m_photo,
                mock.patch.object(cre, "_tg_send_video", return_value=True) as m_video,
                mock.patch.object(cre, "_upload_cinema_report_to_youtube", return_value="https://youtu.be/mon123") as m_yt,
                mock.patch("requests.post", side_effect=_fake_post),
                mock.patch("time.sleep", return_value=None),
                mock.patch.dict(
                    os.environ,
                    {
                        "TELEGRAM_BOT_TOKEN": "pay_tok",
                        "ADMIN_TELEGRAM_ID": "111222333",
                        "OPERATOR_BOT_TOKEN": "op_tok",
                        "OPERATOR_CHAT_ID": "111222333",
                        "COMMERCIAL_CHANNEL_ID": "-100111",
                        "PAID_CH_SHORT_ID": "-100222",
                        "PAID_CH_SWING_ID": "-100333",
                        "FREE_CHANNEL_ID": "-100999888777",
                        "BOT_USERNAME": "example_bot",
                        "YT_VIDEO_FORMAT": "16x9",
                    },
                    clear=False,
                ),
            ):
                res = rwrr.run_weekly_render_and_post(wp)

            self.assertTrue(res["operator_video_sent"])
            self.assertTrue(res["free_text_sent"])
            self.assertEqual(res["youtube_url"], "https://youtu.be/mon123")
            self.assertEqual(m_photo.call_count, 1)
            self.assertEqual(m_video.call_count, 1)
            self.assertEqual(m_video.call_args.args[0], "op_tok")
            self.assertEqual(m_yt.call_count, 1)
            # Option 8-B: 4 channels notified strictly in order (Commercial -> Paid Short -> Paid Swing -> Free) with YT link button
            self.assertEqual(len(calls), 4)
            self.assertEqual([c["json"]["chat_id"] for c in calls], ["-100111", "-100222", "-100333", "-100999888777"])
            self.assertIs(calls[0]["json"]["protect_content"], False)
            self.assertIs(calls[1]["json"]["protect_content"], True)
            self.assertIs(calls[2]["json"]["protect_content"], True)
            self.assertIs(calls[3]["json"]["protect_content"], True)
            for idx_c, c in enumerate(calls):
                self.assertIn("/botpay_tok/sendMessage", c["url"])
                self.assertNotIn("Avg", c["json"]["text"])
                kb = c["json"]["reply_markup"]["inline_keyboard"]
                self.assertEqual(kb[0][0]["url"], "https://youtu.be/mon123")
                if idx_c < 3:
                    self.assertEqual(len(kb), 1)
                else:
                    self.assertEqual(len(kb), 2)
                    self.assertEqual(kb[1][0]["url"], "https://t.me/example_bot?start=weekly")

            # Option 8-B gate: if YouTube upload fails (yt_url=""), ZERO channel summary posts go out (Operator gets warning!)
            calls_fail = []
            def _fake_post_fail(url, data=None, json=None, files=None, timeout=120):
                calls_fail.append({"url": url, "json": json})
                return mock.Mock(status_code=200)

            with (
                mock.patch.object(cre, "render_cinema_mp4_and_thumb", side_effect=_fake_cinema),
                mock.patch.object(cre, "_tg_send_photo", return_value=True),
                mock.patch.object(cre, "_tg_send_video", return_value=True),
                mock.patch.object(cre, "_upload_cinema_report_to_youtube", return_value=""),
                mock.patch("requests.post", side_effect=_fake_post_fail),
                mock.patch.dict(
                    os.environ,
                    {
                        "TELEGRAM_BOT_TOKEN": "pay_tok",
                        "OPERATOR_BOT_TOKEN": "op_tok",
                        "OPERATOR_CHAT_ID": "111222333",
                        "COMMERCIAL_CHANNEL_ID": "-100111",
                        "PAID_CH_SHORT_ID": "-100222",
                        "PAID_CH_SWING_ID": "-100333",
                        "FREE_CHANNEL_ID": "-100999888777",
                        "BOT_USERNAME": "example_bot",
                        "YT_VIDEO_FORMAT": "16x9",
                    },
                    clear=False,
                ),
            ):
                res_fail = rwrr.run_weekly_render_and_post(wp)

            self.assertFalse(res_fail["free_text_sent"])
            self.assertEqual(res_fail["weekly_channels_sent"], {})
            self.assertEqual(len(calls_fail), 1)
            self.assertIn("/botop_tok/sendMessage", calls_fail[0]["url"])
            self.assertIn("YouTube", calls_fail[0]["json"]["text"])

    def test_youtube_notifier_routes_to_operator_and_public_repo_sanitized(self):
        import copy_master as cm
        import notifier as ntf

        sent = []

        def _fake_post(url, json=None, timeout=15):
            sent.append({"url": url, "json": json})
            return mock.Mock(status_code=200)

        with (
            mock.patch.dict(
                os.environ,
                {
                    "OPERATOR_BOT_TOKEN": "999:OP_YT_TOK",
                    "OPERATOR_CHAT_ID": "777888",
                    "TELEGRAM_BOT_TOKEN": "111:PAY_TOK",
                    "ADMIN_TELEGRAM_ID": "111222",
                },
                clear=False,
            ),
            mock.patch.object(ntf.requests, "post", side_effect=_fake_post),
        ):
            ok = ntf.send_telegram_single("<b>YouTube Uploaded</b> https://youtu.be/abc123")

        self.assertTrue(ok)
        self.assertEqual(len(sent), 1)
        self.assertIn("/bot999:OP_YT_TOK/sendMessage", sent[0]["url"])
        self.assertEqual(sent[0]["json"]["chat_id"], "777888")

        # YouTube description link uses Telegram Free Channel ONLY (no X link, no bybit-scanner URL)
        self.assertIn("https://t.me/bcs_scn_247", cm.YOUTUBE_SOCIAL_LINKS_EN)
        self.assertNotIn("x.com", cm.YOUTUBE_SOCIAL_LINKS_EN.lower())
        self.assertNotIn("bybit-scanner", cm.COPY_PAGE_BASE_URL.lower())

        # Public repo MUST NOT expose internal track names, exact trailing callbacks, or legacy URLs
        root = Path(__file__).resolve().parent.parent
        vs_txt = (root / "video_signal.py").read_text(encoding="utf-8")
        for leaked in ("TTM Squeeze", "24H Breakout", "Deep Pullback", "Track D6 Spring", "SFP Reversal", "Top5 DNA"):
            self.assertNotIn(leaked, vs_txt)
        pt_txt = (root / "post_templates.py").read_text(encoding="utf-8")
        self.assertNotIn("rumble.com/upload.php", pt_txt)
        cfg_txt = (root / "config.py").read_text(encoding="utf-8")
        self.assertNotIn("11.5", cfg_txt)
        self.assertNotIn("12.0", cfg_txt)

    def test_zero_tp_anywhere_in_video_html_thumbnail_tts_srt_and_youtube_meta(self):
        import re
        import copy_master as cm
        import mla_audio_builder as mab
        import youtube_uploader as ytu

        tp_re = re.compile(r"\bTP\s*[1-5]?\b|take[\s-]*profit", re.IGNORECASE)

        display_tps = []
        for idx in range(1, 6):
            pct = float(idx * 10.0)
            px = 100.0 * (1.0 + pct / 100.0)
            px_s = f"{px:.2f}"
            bundle = cm.build_signal_v2_tp_copy_bundle(idx, px_s, pct, idx * 1.5, is_long=False)
            display_tps.append({
                "tier": idx,
                "code": f"R{idx}",
                "price": px,
                "price_str": px_s,
                "pct": pct,
                "rr": idx * 1.5,
                **bundle,
            })

        # 1) Thumbnail copy & rendered thumbnail HTML
        thumb_copy = cm.get_signal_thumbnail_copy("en", tp5_pct=50.0)
        self.assertIn("R5 RESISTANCE", thumb_copy["tp_line"])
        self.assertIsNone(tp_re.search(json.dumps(thumb_copy, ensure_ascii=False)))
        thumb_html = mab.render_signal_thumbnail_html("SOLUSDT", "SOL", display_tps, {"sector": "Layer 1"})
        visible_thumb_text = re.sub(r"<(script|style)\b[^>]*>.*?</\1>", " ", thumb_html, flags=re.IGNORECASE | re.DOTALL)
        visible_thumb_text = re.sub(r"<[^>]+>", " ", visible_thumb_text)
        self.assertIn("R5 RESISTANCE +50%", visible_thumb_text)
        self.assertIsNone(tp_re.search(visible_thumb_text))

        # 2) TTS narration & cinema subtitles across ALL 10 locales
        segs = cm.build_signal_v2_segment_items("SOL", "SHORT-TERM", "단기", "Layer 1", "$80B", "$2B", "100.00", "94.00", display_tps)
        for sg in segs:
            for k, v in sg.items():
                if k in ("sub_en", "sub_ko_jp", "ko_meaning") or k.startswith("tts_"):
                    self.assertIsNone(tp_re.search(str(v)), f"TP leaked in segment {sg['key']}.{k}: {v}")

        # 3) On-screen V2 video HTML template (all visible HUD tags, badges, KPIs, pills)
        root = Path(__file__).resolve().parent.parent
        v2_src = (root / "video_signal_v2.py").read_text(encoding="utf-8")
        for forbidden_ui in ("TP1 +", "TP2 +", "TP3 +", "TP4 +", "TP5 +", "TP5 MAX", "TP1-TP5", "TP1-TP3", "TP4 ZOOM", "TP5 FULL", ">TP{t_idx}<", "· TP' + arrMax", "'TP' + arrMax"):
            self.assertNotIn(forbidden_ui, v2_src, f"Visible TP UI still in video_signal_v2.py: {forbidden_ui}")

        # 4) 14-language YouTube 4-coin pack & single metadata + youtube_uploader sanitizers
        pack_items = [
            {"symbol": "SOLUSDT", "base_coin": "SOL", "price": 100.0, "entry_low": 99.7, "entry_high": 100.2, "display_tps": display_tps},
            {"symbol": "ARBUSDT", "base_coin": "ARB", "price": 1.0, "entry_low": 0.997, "entry_high": 1.002, "display_tps": display_tps},
        ]
        all_langs = ["en"] + list(cm.get_active_yt_localization_locales("growth"))
        pack_meta = cm.build_capture_pack_youtube_meta_dict(pack_items, [{"t": 0.0, "label_en": "$SOL"}], langs=all_langs)
        for lc, blk in pack_meta.items():
            self.assertIsNone(tp_re.search(blk["title"]), f"TP leaked in pack title ({lc}): {blk['title']}")
            self.assertIsNone(tp_re.search(blk["description"]), f"TP leaked in pack desc ({lc}): {blk['description']}")
            self.assertIn("https://t.me/bcs_scn_247", blk["description"])
            self.assertNotIn("x.com/BCS_scanner", blk["description"])

        self.assertEqual(ytu.sanitize_youtube_title("SOL TP1-TP5 Take Profit Alert"), "SOL R1–R5 resistance level Alert")
        self.assertIsNone(tp_re.search(rbvr.relabel_non_advisory_copy("TP1-TP5 (TP) TP3 Take Profit")))

    def test_bcs_scn_handle_detection_candle_slicing_and_4h_resampling(self):
        """Official handle is @bcs_scn everywhere; detection-time slicing + real 4H candles/resampling + preserve_ref_price."""
        import copy_master as cm
        import video_assets_3d as va3

        self.assertEqual(va3.WATERMARK_HANDLE, "@bcs_scn")
        self.assertEqual(cm.X_PROFILE_URL, "https://x.com/bcs_scn")
        self.assertEqual(cm.YOUTUBE_CHANNEL_URL, "https://www.youtube.com/@bcs_scn")
        self.assertIn("https://t.me/bcs_scn_247", cm.YOUTUBE_SOCIAL_LINKS_EN)

        # Weekly overlay HTML contains @bcs_scn and zero TP
        w_html = rwrr.build_weekly_overlay_html({
            "date_str": "2026-12-27",
            "metrics": {"peak_move_avg_7d_display": "+16.4%", "avg_sl_display": "-6.0%"},
            "top2": [{"symbol": "SOLUSDT", "peak_pct_7d": 24.5}],
            "sl2": [{"symbol": "ARBUSDT", "ref_price": 1.0, "sl_price": 0.94, "status": "SL_HIT"}],
        })
        self.assertIn("@bcs_scn", w_html)

        # Slicing clips post-detection candles and resamples real 1H candles into real 4H candles
        det_ts = 1_800_000_000
        rows_1h = [
            [(det_ts - (40 - i) * 3600) * 1000, 100.0 + i, 102.0 + i, 99.0 + i, 101.0 + i, 500.0]
            for i in range(48)  # 40 before detection + 8 after detection
        ]
        df_1h = rbvr._candles_json_to_df(rows_1h)
        clipped = rbvr._slice_df_to_detection(df_1h, det_ts, min_rows=12)
        self.assertEqual(len(clipped), 41)
        self.assertLessEqual(int(clipped["timestamp"].max()), det_ts * 1000)

        res_4h = rbvr._resample_ohlcv_df(clipped, 4 * 3600 * 1000)
        self.assertGreaterEqual(len(res_4h), 10)
        self.assertAlmostEqual(float(res_4h["high"].max()), float(clipped["high"].max()))
        self.assertAlmostEqual(float(res_4h["low"].min()), float(clipped["low"].min()))

    def test_top4_profit_replay_renderer_zero_tp_bcs_scn_and_operator_delivery(self):
        """TOP 4 & Monday Cinema Report Engine: LightweightCharts HTML, Heart-Bull Thumbnail, X post, 14-Lang YT meta & Operator DM carry @bcs_scn and ZERO TP/Win Rate/Track/Trailing leaks."""
        import re
        import cinema_report_engine as cre
        import copy_master as cm
        import mla_audio_builder as mab
        import render_top4_profit_runner as rt4

        tp_re = re.compile(r"\bTP\s*[1-5]?\b|take[\s-]*profit|\bwin[\s-]*rate\b|\btrack\s*[a-h]\b|\btrailing\b|close\s*ref|close:", re.IGNORECASE)
        det_ts = 1_800_000_000
        sample_candles = [
            [(det_ts + i * 900) * 1000, 10.0 + i * 0.1, 10.2 + i * 0.12, 9.9 + i * 0.08, 10.1 + i * 0.1, 1000.0]
            for i in range(24)
        ]
        payload = {
            "mode": "top4_profit",
            "pack_id": "TOP4_20261225T120000Z",
            "date_str": "2026-12-25",
            "items": [
                {
                    "signal_id": f"S{i}",
                    "symbol": f"WIN{i}USDT",
                    "exchange": "BINANCE" if i % 2 else "BYBIT_EXCLUSIVE",
                    "sector": "AI",
                    "channel_type": "SHORT_TERM",
                    "track_id": "ENGINE",
                    "direction": "LONG",
                    "confluence_tag": "Breakout + Flow",
                    "confluence_score": 4,
                    "hold_time": f"{6 + i}h 30m",
                    "ref_price": 10.0,
                    "sl_price": 9.4,
                    "peak_price_7d": 10.0 * (1.0 + (35 - i * 5) / 100.0),
                    "peak_pct_7d": float(35 - i * 5),
                    "highest_level_reached": 3,
                    "levels": [
                        {"label": "R1", "price": 10.8, "pct": 8.0},
                        {"label": "R2", "price": 11.6, "pct": 16.0},
                        {"label": "R3", "price": 12.5, "pct": 25.0},
                    ],
                    "detected_at": det_ts,
                    "closed_at": det_ts + 21600,
                    "candles_15m": sample_candles,
                    "candles_1h": [],
                }
                for i in range(1, 5)
            ],
        }

        # 1) Full cinema engine bundle + LightweightCharts HTML + Heart-Bull Thumbnail + X post + 14-Lang YT meta (TOP4 & MONDAY)
        bundle_t4, items_t4 = cre.build_cinema_script_bundle("top4", payload)
        html_t4 = cre.render_cinema_report_html(bundle_t4, items_t4)
        thumb_t4 = rbvr.relabel_non_advisory_copy(mab.render_report_thumbnail_html(bundle_t4, mode="top3", lang="en"))
        x_t4 = cre.build_cinema_x_post("top4", bundle_t4, items_t4)

        self.assertIn("LightweightCharts", html_t4)
        self.assertIn("@bcs_scn", html_t4)
        self.assertIn("R1", html_t4)
        self.assertIn("Hold 7h 30m", x_t4)
        self.assertNotIn("http", x_t4.lower())
        self.assertIsNone(tp_re.search(x_t4))
        self.assertIsNone(tp_re.search(re.sub(r"<[^>]+>", " ", re.sub(r"<(script|style)\b[^>]*>.*?</\1>", " ", thumb_t4, flags=re.I | re.S))))

        # 14-Lang report YouTube metadata has ZERO TP across all locales
        all_langs = ["en"] + list(cm.get_active_yt_localization_locales("growth"))
        yt_all = cm.build_report_youtube_meta_dict(bundle_t4, mode="top3", langs=all_langs)
        for lc, blk in yt_all.items():
            self.assertIsNone(tp_re.search(blk["title"]), f"TP leaked in report title ({lc}): {blk['title']}")
            self.assertIsNone(tp_re.search(blk["description"]), f"TP leaked in report desc ({lc}): {blk['description']}")
        self.assertIn("https://t.me/bcs_scn_247", yt_all["en"]["description"])

        # Monday cinema bundle + HTML + Thumbnail + X post
        mon_pl = {
            "date_str": "2026-12-21 ~ 2026-12-27",
            "metrics": {"peak_move_avg_7d_display": "+21.4%", "avg_sl_display": "-6.0%"},
            "top2": payload["items"][:2],
            "sl2": [
                {"symbol": "SL1USDT", "ref_price": 10.0, "sl_price": 9.4, "sl_pct": -6.0, "post_high_pct": 14.2, "candles_15m": sample_candles},
                {"symbol": "SL2USDT", "ref_price": 20.0, "sl_price": 18.8, "sl_pct": -6.0, "post_high_pct": 3.5, "candles_15m": sample_candles},
            ],
        }
        bundle_m, items_m = cre.build_cinema_script_bundle("monday", mon_pl)
        html_m = cre.render_cinema_report_html(bundle_m, items_m)
        thumb_m = rbvr.relabel_non_advisory_copy(mab.render_report_thumbnail_html(bundle_m, mode="monday", lang="en"))
        x_m = cre.build_cinema_x_post("monday", bundle_m, items_m)
        self.assertIn("BTC Macro Context", html_m)
        self.assertIn("POST +14%", thumb_m)
        self.assertIn("@bcs_scn", x_m)
        self.assertIsNone(tp_re.search(x_m))

        # 2) End-to-end delivery through render_top4_profit_runner -> cinema_report_engine -> Operator DM + YouTube
        with tempfile.TemporaryDirectory() as td:
            pp = os.path.join(td, "top4.json")
            Path(pp).write_text(json.dumps(payload), encoding="utf-8")

            def _fake_cinema(bundle, items, out_dir, prefix="top4"):
                os.makedirs(out_dir, exist_ok=True)
                mp4_p = os.path.join(out_dir, f"{prefix}.mp4")
                th_p = os.path.join(out_dir, f"{prefix}.png")
                wav_p = os.path.join(out_dir, f"{prefix}.wav")
                Path(mp4_p).write_bytes(b"\x00" * 4096)
                Path(th_p).write_bytes(b"\x89PNG" + b"\x00" * 64)
                Path(wav_p).write_bytes(b"\x00" * 64)
                return mp4_p, th_p, wav_p

            with (
                mock.patch.object(cre, "render_cinema_mp4_and_thumb", side_effect=_fake_cinema),
                mock.patch.object(cre, "_tg_send_photo", return_value=True) as m_photo,
                mock.patch.object(cre, "_tg_send_video", return_value=True) as m_video,
                mock.patch.object(cre, "_upload_cinema_report_to_youtube", return_value="https://youtu.be/t4vid") as m_yt,
                mock.patch.dict(
                    os.environ,
                    {
                        "TELEGRAM_BOT_TOKEN": "pay_tok",
                        "ADMIN_TELEGRAM_ID": "111222",
                        "OPERATOR_BOT_TOKEN": "op_tok",
                        "OPERATOR_CHAT_ID": "8063699859",
                        "YT_AUTO_UPLOAD_ENABLED": "true",
                        "YT_VIDEO_FORMAT": "16x9",
                    },
                    clear=False,
                ),
            ):
                res = rt4.run_top4_render_and_deliver(pp)

            self.assertTrue(res["ok"])
            self.assertTrue(res["operator_video_sent"])
            self.assertEqual(res["youtube_url"], "https://youtu.be/t4vid")
            self.assertEqual(m_photo.call_count, 1)
            self.assertEqual(m_video.call_count, 1)
            self.assertEqual(m_video.call_args.args[0], "op_tok")
            self.assertEqual(m_video.call_args.args[1], "8063699859")
            self.assertEqual(m_yt.call_count, 1)

    def test_pack_thumbnails_cdn_icons_cinema_visuals_and_unified_yt_concurrency(self):
        """Multi-coin capture pack thumbnails, multi-CDN coin icon fallback, restored cinema visuals (icons/chapbar/zones/Monday KPIs), and unified bcs-yt-upload workflow concurrency."""
        import base64
        import re
        import cinema_report_engine as cre
        import coin_meta_fetcher as cmf
        import mla_audio_builder as mab

        tp_re = re.compile(r"\bTP\s*[1-5]?\b|take[\s-]*profit|\bwin[\s-]*rate\b|\btrack\s*[a-h]\b|\btrailing\b", re.IGNORECASE)
        fake_png = b"\x89PNG\r\n\x1a\n" + (b"\x00" * 128)
        fake_b64_uri = "data:image/png;base64," + base64.b64encode(fake_png).decode("ascii")

        # 1) Multi-CDN fallback succeeds when primary CoinGecko icon_url is empty/429
        seen_urls = []

        def _fake_icon_get(url, headers=None, timeout=4.0):
            seen_urls.append(url)
            if "coincap.io" in url:
                return mock.Mock(status_code=200, content=fake_png, headers={"Content-Type": "image/png"})
            return mock.Mock(status_code=404, content=b"<html>404</html>", headers={"Content-Type": "text/html"})

        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(cmf.requests, "get", side_effect=_fake_icon_get):
                res_uri = cmf.download_coin_icon_b64("", cache_dir=td, base_coin="AERO")
        self.assertIsNotNone(res_uri)
        self.assertTrue(res_uri.startswith("data:image/png;base64,"))
        self.assertTrue(any("coincap.io/assets/icons/aero@2x.png" in u for u in seen_urls))

        # 2) Multi-coin 2-coin (X) & 4-coin (YT) capture pack thumbnails display ALL tickers + official logos + Heart-Bull, ZERO TP/Track
        sample_tps = [{"tier": i, "code": f"R{i}", "price": 100.0 + i * 10, "price_str": f"{100 + i * 10}.00", "pct": float(i * 10)} for i in range(1, 6)]
        pack2 = [
            {"symbol": "AEROUSDT", "base_coin": "AERO", "exchange": "BINANCE", "sector": "DeFi", "display_tps": sample_tps, "icon_b64": fake_b64_uri},
            {"symbol": "SANDUSDT", "base_coin": "SAND", "exchange": "BYBIT_EXCLUSIVE", "sector": "Gaming", "display_tps": sample_tps, "icon_b64": fake_b64_uri},
        ]
        html2 = mab.render_capture_pack_thumbnail_html(pack2, lang="en")
        vis2 = re.sub(r"<[^>]+>", " ", re.sub(r"<(script|style)\b[^>]*>.*?</\1>", " ", html2, flags=re.I | re.S))
        self.assertIn("2-COIN SCAN PACK", vis2)
        self.assertIn("$AERO", vis2)
        self.assertIn("$SAND", vis2)
        self.assertIn("R5 +50%", vis2)
        self.assertIn("BYBIT EXCL", vis2)
        self.assertIn("@bcs_scn", vis2)
        self.assertIn("<img src=\"data:image/png;base64,", html2)
        self.assertIn("bull-thumb-cv", html2)
        self.assertIsNone(tp_re.search(vis2))

        pack4 = pack2 + [
            {"symbol": "LINKUSDT", "base_coin": "LINK", "exchange": "BINANCE", "sector": "Oracle", "display_tps": sample_tps, "icon_b64": fake_b64_uri},
            {"symbol": "AVAXUSDT", "base_coin": "AVAX", "exchange": "BINANCE", "sector": "Layer 1", "display_tps": sample_tps, "icon_b64": fake_b64_uri},
        ]
        html4 = mab.render_capture_pack_thumbnail_html(pack4, lang="en")
        vis4 = re.sub(r"<[^>]+>", " ", re.sub(r"<(script|style)\b[^>]*>.*?</\1>", " ", html4, flags=re.I | re.S))
        self.assertIn("4-COIN SCAN PACK", vis4)
        for t in ("$AERO", "$SAND", "$LINK", "$AVAX"):
            self.assertIn(t, vis4)
        self.assertIsNone(tp_re.search(vis4))

        # 3) Cinema Report Engine restores official coin iconB64, .chapbar progress strip, #zone-overlay JS, and Monday 7D KPI scorecard
        det_ts = 1_800_000_000
        candles = [[(det_ts + i * 900) * 1000, 10.0 + i * 0.1, 10.2 + i * 0.1, 9.9 + i * 0.08, 10.1 + i * 0.1, 900.0] for i in range(24)]
        mon_pl = {
            "date_str": "2026-12-21 ~ 2026-12-27",
            "metrics": {"peak_move_avg_7d_display": "+22.8%", "avg_sl_display": "-6.0%"},
            "top2": [
                {"symbol": "AEROUSDT", "ref_price": 1.0, "sl_price": 0.94, "peak_price_7d": 1.28, "peak_pct_7d": 28.0, "hold_time": "12h 10m", "icon_b64": fake_b64_uri, "candles_15m": candles},
                {"symbol": "SANDUSDT", "ref_price": 1.0, "sl_price": 0.94, "peak_price_7d": 1.18, "peak_pct_7d": 18.0, "hold_time": "9h 20m", "icon_b64": fake_b64_uri, "candles_15m": candles},
            ],
            "sl2": [
                {"symbol": "SL1USDT", "ref_price": 10.0, "sl_price": 9.4, "sl_pct": -6.0, "post_high_pct": 11.5, "icon_b64": fake_b64_uri, "candles_15m": candles},
                {"symbol": "SL2USDT", "ref_price": 20.0, "sl_price": 18.8, "sl_pct": -6.0, "post_high_pct": 2.0, "icon_b64": fake_b64_uri, "candles_15m": candles},
            ],
        }
        with mock.patch.dict(os.environ, {"BCS_OFFLINE_TEST": "1"}, clear=False):
            b_mon, it_mon = cre.build_cinema_script_bundle("monday", mon_pl)
            h_mon = cre.render_cinema_report_html(b_mon, it_mon)
            th_mon = mab.render_report_thumbnail_html(b_mon, mode="monday", lang="en")
        self.assertIn('id="chapbar"', h_mon)
        self.assertIn("syncChapBar", h_mon)
        self.assertIn("updateCinemaZones", h_mon)
        self.assertIn("tv-zone-green", h_mon)
        self.assertIn("tv-zone-red", h_mon)
        # User explicitly removed averages from Weekly Top 2 + SL 2 video, TTS, subtitles & X post
        self.assertNotIn("7D PEAK MOVE AVG", h_mon)
        self.assertNotIn("AVG SL", h_mon)
        self.assertNotIn("average", b_mon["segments"][0]["tts_en"].lower())
        self.assertNotIn("평균", b_mon["segments"][0]["sub_ja"])
        self.assertNotIn("平均", b_mon["segments"][0]["sub_ja"])
        self.assertNotIn("Promedio", b_mon["segments"][0]["sub_es"])
        self.assertNotIn("Média", b_mon["segments"][0]["sub_pt_br"])
        self.assertIn("iconB64", h_mon)
        self.assertIn(fake_b64_uri, h_mon)
        self.assertIn(fake_b64_uri, th_mon)

        # 4) All 3 GitHub Actions media workflows share unified concurrency group `bcs-yt-upload` (zero quota cache race)
        wf_dir = Path(__file__).resolve().parent.parent / ".github" / "workflows"
        for wf_name in ("render_batch_video.yml", "render_top4_profit.yml", "render_weekly_review.yml"):
            wf_txt = (wf_dir / wf_name).read_text(encoding="utf-8")
            self.assertIn("group: bcs-yt-upload", wf_txt, f"Unified concurrency group missing in {wf_name}")
            self.assertIn("cancel-in-progress: false", wf_txt, f"cancel-in-progress: false missing in {wf_name}")

        # 5) Option 1-A: X & YouTube capture pack copy explicitly states 12h+ delayed & selected highlights only (ZERO TP/links)
        import copy_master as cm
        x_main, _ = rbvr.build_x_dm_copy_pair(
            [{"symbol": "AEROUSDT", "exchange": "BINANCE", "ref_price": 1.0, "sl_price": 0.94}],
            1, "", "https://t.me/bcs_scn_247", delay_hours=12, total_parts=1,
        )
        self.assertIn("12h+ delayed review — selected highlights only", x_main)
        self.assertIn("Members-Only", x_main)
        self.assertNotIn("http", x_main.lower())
        yt_pack_meta = cm.build_capture_pack_youtube_meta_dict(
            [
                {"symbol": "AEROUSDT", "base_coin": "AERO", "price": 1.0, "display_tps": sample_tps},
                {"symbol": "SANDUSDT", "base_coin": "SAND", "price": 1.0, "display_tps": sample_tps},
            ],
            [{"t": 0.0, "label_en": "$AERO"}],
            langs=["en", "es"],
        )
        self.assertIn("selected Short-Term highlights only", yt_pack_meta["en"]["description"])
        self.assertIn("12h+ Delayed Archive", yt_pack_meta["es"]["description"])
        self.assertNotIn("#Bybit", yt_pack_meta["es"]["description"])
        self.assertNotIn("Detecciones en Vivo", yt_pack_meta["es"]["title"])
        self.assertIsNone(tp_re.search(yt_pack_meta["en"]["description"]))

        # 6) Public-repo IP & security audit: ZERO secret strategy specs in post_templates.py / video_signal.py,
        #    ZERO TARGET/TRACK ENGINE in video_assets_3d nodes, 0-SL Monday dynamic timeline + localized ES/PT/JA SRTs,
        #    and local LightweightCharts bundle present!
        import video_assets_3d as va3
        import video_signal as vs_mod

        root_dir = Path(__file__).resolve().parent.parent
        self.assertTrue((root_dir / "assets" / "lightweight-charts.standalone.production.js").exists())
        self.assertIn("lightweight-charts.standalone.production.js", vs_mod._get_lw_charts_script_tags())

        pt_src = (root_dir / "post_templates.py").read_text(encoding="utf-8")
        for leaked in ("TRACK_A", "TRACK_C", "TRACK_D", "TTM Squeeze", "고래우위", "oi_mc_pct", "trail_drop_pct", "RUMBLE_DISCLAIMER"):
            self.assertNotIn(leaked, pt_src, f"Strategy IP leaked in public post_templates.py: {leaked}")

        nodes = va3.build_coin_real_agent_nodes({"symbol": "AEROUSDT", "price": 1.0, "sl_pct": 6})
        node_names = [n["name"] for n in nodes]
        self.assertNotIn("TARGET / SL", node_names)
        self.assertNotIn("TRACK ENGINE", node_names)
        self.assertIn("BULL ENGINE", node_names)

        # 0-SL Monday week: dynamic timeline has ONLY 2 win slots (ZERO fake SL slots, ZERO painting winners red!)
        mon_zero_sl = {
            "date_str": "2026-12-21 ~ 2026-12-27",
            "metrics": {"peak_move_avg_7d_display": "+24.0%", "avg_sl_display": "N/A (0 SL Hits)"},
            "top2": mon_pl["top2"],
            "sl2": [],
        }
        with mock.patch.dict(os.environ, {"BCS_OFFLINE_TEST": "1"}, clear=False):
            b_z, it_z = cre.build_cinema_script_bundle("monday", mon_zero_sl)
            h_z = cre.render_cinema_report_html(b_z, it_z)
        self.assertEqual(len(b_z["timeline_slots"]), 2)
        self.assertTrue(all(s["kind"] == "win" for s in b_z["timeline_slots"]))
        self.assertAlmostEqual(b_z["outro_start"], 120.0)  # 20 intro + 2*50 win = 120s (zero 90s silent gap!)
        self.assertNotIn("mPool", h_z)
        # Localized ES / PT-BR / JA captions are genuinely translated (NOT identical to English!)
        self.assertNotEqual(b_z["segments"][0]["sub_es"], b_z["segments"][0]["sub_en"])
        self.assertNotEqual(b_z["segments"][0]["sub_pt_br"], b_z["segments"][0]["sub_en"])
        self.assertNotEqual(b_z["segments"][0]["sub_ja"], b_z["segments"][0]["sub_en"])

    def test_x_4x5_premium_cards_variants_compliance_and_delivery_guards(self):
        import re
        import render_x_card_runner as rx

        det_ts = 1_798_416_000
        candles = [[(det_ts - (40 - i) * 900) * 1000, 100.0 + i * 0.4, 101.2 + i * 0.4, 99.5 + i * 0.35, 100.5 + i * 0.4, 5000.0 + i * 50] for i in range(52)]
        levels = [
            {"label": "R1", "price": 108.0, "pct": 8.0},
            {"label": "R2", "price": 115.0, "pct": 15.0},
            {"label": "R3", "price": 122.0, "pct": 22.0},
            {"label": "R4", "price": 130.0, "pct": 30.0},
            {"label": "R5", "price": 140.0, "pct": 40.0},
        ]

        # 1) Binance RESISTANCE_MAP + Bybit EARLY_R2 + Numeric 4USDT EARLY_PEAK (monogram fallback!)
        samples = [
            {"symbol": "SOLUSDT", "exchange": "BINANCE", "card_type": "RESISTANCE_MAP", "detected_at": det_ts, "ref_price": 100.0, "sl_price": 94.0, "levels": levels, "candles_15m": candles},
            {"symbol": "AEROUSDT", "exchange": "BYBIT_EXCLUSIVE", "card_type": "EARLY_R2", "detected_at": det_ts, "ref_price": 100.0, "sl_price": 94.0, "peak_price_7d": 116.5, "peak_pct_7d": 16.5, "highest_level_crossed": 2, "levels": levels, "candles_15m": candles},
            {"symbol": "4USDT", "exchange": "BINANCE", "card_type": "EARLY_PEAK", "detected_at": det_ts, "closed_at": det_ts + 11 * 3600, "ref_price": 0.04, "sl_price": 0.0376, "peak_price_7d": 0.052, "peak_pct_7d": 30.0, "highest_level_crossed": 4, "levels": [{"label": f"R{i}", "price": 0.04 * (1 + p / 100), "pct": p} for i, p in enumerate((8, 15, 22, 30, 40), 1)], "candles_15m": candles, "candles_1h": candles[:30]},
        ]
        with mock.patch.dict(os.environ, {"BCS_OFFLINE_TEST": "1"}, clear=False):
            items = [rx.normalize_x_card_item(s, fetch_icon=False) for s in samples]

        self.assertEqual(items[0]["exchange"], "BINANCE")
        self.assertEqual(items[1]["exchange"], "BYBIT")
        self.assertEqual(items[2]["monogram"], "4")
        self.assertEqual(items[2]["tf_label"], "1H")

        for it in items:
            html_out = rx.build_x_card_html(it)
            vis = re.sub(r"<[^>]+>", " ", re.sub(r"<(script|style)\b[^>]*>.*?</\1>", " ", html_out, flags=re.I | re.S))
            # ZERO 12H DELAYED, ZERO SL, ZERO TP inside image
            self.assertNotIn("12H DELAYED", vis.upper())
            self.assertIsNone(re.search(r"\bSL\b|\bTP\d?\b", vis, flags=re.I))
            self.assertIn("SCAN:", vis)
            self.assertIn("BULL SCANNER", vis)
            self.assertIn("@bcs_scn", vis)
            self.assertIn("INVALIDATION", vis.upper())

            spec = rx.build_operator_card_delivery_spec(it)
            self.assertIn("Real-Time Scanner Alert · 12h Delayed Release", spec["post_text"])
            self.assertIn("Free trial event is now live.", spec["post_text"])
            self.assertNotIn("YouTube peak recap", spec["post_text"])
            self.assertIn("real-time access guide" if it["variant"] != "RESISTANCE_MAP" else "Need real-time alerts?", spec["post_text"])
            self.assertLessEqual(len(spec["intent_url"].encode("utf-8")), rx.X_INTENT_URL_MAX_BYTES)
            self.assertLessEqual(len(spec["photo_caption"]), rx.TELEGRAM_PHOTO_CAPTION_SAFE_MAX)
            self.assertTrue(spec["intent_url"].startswith("https://x.com/intent/tweet?text="))
            self.assertEqual(spec["reply_markup"]["inline_keyboard"][0][0]["text"], "✍️ X 원문 작성")

        # 3-A / 2-A alignment check + v6 pro typography, dual EMA 9/20, custom Y-axis pills & official emblem
        p0 = rx.build_x_card_post_text(items[0])
        self.assertIn("Bull Engine Live Dashboard", p0)
        self.assertNotIn("Near-term resistance", p0)
        self.assertNotIn("Key mid-range supply", p0)
        h0 = rx.build_x_card_html(items[0])
        h1 = rx.build_x_card_html(items[1])
        h2 = rx.build_x_card_html(items[2])
        self.assertIn("data:image/png;base64,", h0)
        self.assertIn("Plus Jakarta Sans", h0)
        self.assertIn("JetBrains Mono", h0)
        self.assertIn("EMA 9", h0)
        self.assertIn("EMA 20", h0)
        self.assertIn("rp-pill", h0)
        self.assertIn("left-time-mask", h0)
        self.assertIn("right-vol-mask", h0)
        self.assertIn("scan-ref-box", h0)
        self.assertIn("r1Ceil", h0)
        self.assertIn("maxBoxH = 86", h0)
        self.assertIn("cta-outline-gold", h0)
        self.assertIn("frame-gold", h0)
        self.assertIn("scan-time-pill", h0)
        self.assertIn("rgba(0, 0, 0, 0)", h0)
        self.assertIn("title: 'INV'", h0)
        self.assertIn("title: 'REF'", h0)
        self.assertIn("glow-emerald", h1)
        self.assertIn("frame-emerald", h1)
        self.assertIn("addAreaSeries", h1)
        self.assertIn("cta-solid-gold", h2)
        self.assertIn("frame-gold", h2)
        self.assertIn("coin-monogram", h2)

        # Option 3-B (early_trigger) & Option 5-A (MILESTONE_R2, MILESTONE_PEAK) variants + numeric ticker search fallback
        ms_samples = [
            {"symbol": "BANKUSDT", "exchange": "BINANCE", "card_type": "EARLY_R2", "early_trigger": True, "detected_at": det_ts, "updated_at": det_ts + 4 * 3600, "ref_price": 0.01354, "sl_price": 0.012728, "peak_price_7d": 0.0186, "peak_pct_7d": 37.5, "highest_level_crossed": 2, "levels": [{"label": f"R{i}", "price": 0.01354 * (1 + p / 100), "pct": p} for i, p in enumerate((8, 15, 22, 30, 40), 1)], "candles_15m": candles},
            {"symbol": "4USDT", "exchange": "BINANCE", "card_type": "MILESTONE_R2", "detected_at": det_ts, "updated_at": det_ts + 20 * 3600, "ref_price": 0.04, "sl_price": 0.0376, "peak_price_7d": 0.047, "peak_pct_7d": 17.5, "highest_level_crossed": 2, "levels": [{"label": f"R{i}", "price": 0.04 * (1 + p / 100), "pct": p} for i, p in enumerate((8, 15, 22, 30, 40), 1)], "candles_15m": candles, "candles_1h": candles[:30]},
            {"symbol": "SOLUSDT", "exchange": "BYBIT_EXCLUSIVE", "card_type": "MILESTONE_PEAK", "detected_at": det_ts, "closed_at": det_ts + 30 * 3600, "ref_price": 100.0, "sl_price": 94.0, "peak_price_7d": 136.0, "peak_pct_7d": 36.0, "highest_level_crossed": 4, "levels": levels, "candles_15m": candles, "candles_1h": candles[:30]},
        ]
        with mock.patch.dict(os.environ, {"BCS_OFFLINE_TEST": "1"}, clear=False):
            ms_items = [rx.normalize_x_card_item(s, fetch_icon=False) for s in ms_samples]
        sp_3b = rx.build_operator_card_delivery_spec(ms_items[0])
        self.assertIn("Early R2 Breakout", sp_3b["post_text"])
        self.assertIn("ahead of our 12h delayed X release", sp_3b["post_text"])
        sp_mr2 = rx.build_operator_card_delivery_spec(ms_items[1])
        self.assertEqual(ms_items[1]["visual_variant"], "EARLY_R2")
        self.assertEqual(ms_items[1]["tf_label"], "1H")
        self.assertIn("R2 Resistance Reached", sp_mr2["post_text"])
        self.assertNotIn("before our 12h delayed", sp_mr2["post_text"])
        # Option 1: Milestone cards have ZERO buttons under the PNG card; buttons live on the followup text alert!
        self.assertIsNone(sp_mr2["reply_markup"])
        self.assertTrue(bool(sp_mr2["followup_text"]))
        self.assertEqual(len(sp_mr2["followup_reply_markup"]["inline_keyboard"]), 2)
        self.assertIn("4USDT", sp_mr2["followup_reply_markup"]["inline_keyboard"][1][0]["url"])
        self.assertNotIn("%244", sp_mr2["followup_reply_markup"]["inline_keyboard"][1][0]["url"])
        sp_mpk = rx.build_operator_card_delivery_spec(ms_items[2])
        self.assertEqual(ms_items[2]["visual_variant"], "EARLY_PEAK")
        self.assertIn("Strategy Closed · Peak +36.0%", sp_mpk["post_text"])
        self.assertNotIn("before our 12h delayed", sp_mpk["post_text"])
        self.assertIsNone(sp_mpk["reply_markup"])
        self.assertEqual(len(sp_mpk["followup_reply_markup"]["inline_keyboard"]), 2)
        self.assertIn("%24SOL", sp_mpk["followup_reply_markup"]["inline_keyboard"][1][0]["url"])
        for mit in ms_items:
            m_html = rx.build_x_card_html(mit)
            self.assertIn("rp-pill", m_html)
            self.assertIn("#131D31", m_html)
        self.assertEqual((rx.CARD_OUTPUT_WIDTH, rx.CARD_OUTPUT_HEIGHT), (3200, 4000))
        self.assertAlmostEqual(rx.CARD_SCALE_FACTOR, 8.0 / 3.0, places=5)
        self.assertNotIn("chartEl.appendChild(snap)", h0)
        self.assertTrue(callable(rx._send_operator_document))
        self.assertNotIn("<code>", sp_3b["photo_caption"])
        self.assertIn("3200×4000", sp_3b["photo_caption"])
        self.assertFalse(sp_3b["split"])

        # Option 2-A: display-only context badges (strict allowlist + OMIT None + chart top-left status pill)
        ctx_sample = dict(ms_samples[0])
        ctx_sample["context_badges"] = {
            "FLOW": "ALIGN",
            "CROWD": "BAL",
            "RS": "LAG",
            "TAKER": None,
            "raw_leak": "0.1234",
            "track_id": "TRACK_A",
        }
        with mock.patch.dict(os.environ, {"BCS_OFFLINE_TEST": "1"}, clear=False):
            ctx_item = rx.normalize_x_card_item(ctx_sample, fetch_icon=False)
        self.assertEqual(ctx_item["context_badges"], [("FLOW", "ALIGN"), ("CROWD", "BAL"), ("RS", "LAG")])
        ctx_html = rx.build_x_card_html(ctx_item)
        self.assertIn("chart-status-pill", ctx_html)
        self.assertIn("ctx-grid", ctx_html)
        self.assertIn("FLOW:", ctx_html)
        self.assertIn("ALIGN", ctx_html)
        self.assertNotIn("TAKER:", ctx_html)
        self.assertNotIn("raw_leak", ctx_html)
        self.assertNotIn("TRACK_A", ctx_html)

        # Single lossless sendDocument delivery per coin (zero redundant sendPhoto!)
        with tempfile.TemporaryDirectory() as td_doc:
            pl_doc = Path(td_doc) / "pl.json"
            pl_doc.write_text(json.dumps({"items": [ms_samples[0]]}), encoding="utf-8")
            with (
                mock.patch.dict(os.environ, {"BCS_OFFLINE_TEST": "1", "OPERATOR_BOT_TOKEN": "op:tok", "OPERATOR_CHAT_ID": "999", "OPERATOR_DM_ENABLED": "true"}, clear=False),
                mock.patch.object(rx, "render_x_card_png", side_effect=lambda _it, p: Path(p).write_bytes(b"\x89PNG\r\n\x1a\n") and p),
                mock.patch.object(rx, "_send_operator_photo", return_value=True) as m_photo,
                mock.patch.object(rx, "_send_operator_document", return_value=True) as m_doc,
            ):
                r_doc = rx.run_x_cards_from_payload(str(pl_doc))
            self.assertEqual(r_doc["sent"], 1)
            self.assertEqual(m_photo.call_count, 0)
            self.assertEqual(m_doc.call_count, 1)
            self.assertIn("inline_keyboard", m_doc.call_args.args[5])

        # Option 1 Milestone ordering: PNG card FIRST with ZERO buttons -> bundled R2 text+3buttons SECOND!
        with tempfile.TemporaryDirectory() as td_ms:
            ms_r2_pl = dict(ms_samples[1])
            ms_r2_pl["followup_alert_text"] = "📍 <b>$4USDT · R2 저항 도달 (+17.5%)</b>"
            ms_r2_pl["followup_reply_markup"] = {"inline_keyboard": [[{"text": "📋 영문 X 인용 원문 복사"}], [{"text": "🔍 검색"}], [{"text": "✍️ 단독 작성"}]]}
            pl_ms = Path(td_ms) / "ms.json"
            pl_ms.write_text(json.dumps({"items": [ms_r2_pl]}), encoding="utf-8")
            order_log = []
            with (
                mock.patch.dict(os.environ, {"BCS_OFFLINE_TEST": "1", "OPERATOR_BOT_TOKEN": "op:tok", "OPERATOR_CHAT_ID": "999", "OPERATOR_DM_ENABLED": "true"}, clear=False),
                mock.patch.object(rx, "render_x_card_png", side_effect=lambda _it, p: Path(p).write_bytes(b"\x89PNG\r\n\x1a\n") and p),
                mock.patch.object(rx, "_send_operator_document", side_effect=lambda *a: order_log.append(("doc", a[5])) or True),
                mock.patch.object(rx, "_send_operator_message", side_effect=lambda *a: order_log.append(("msg", a[2], a[3])) or True),
            ):
                r_ms = rx.run_x_cards_from_payload(str(pl_ms))
            self.assertEqual(r_ms["sent"], 1)
            self.assertEqual(len(order_log), 2)
            self.assertEqual(order_log[0][0], "doc")
            self.assertIsNone(order_log[0][1])  # ZERO buttons under milestone PNG card!
            self.assertEqual(order_log[1][0], "msg")
            self.assertIn("R2 저항 도달", order_log[1][1])
            self.assertEqual(len(order_log[1][2]["inline_keyboard"]), 3)

        # Transient write timeout retry recovery on 4K sendDocument
        with tempfile.TemporaryDirectory() as td_retry:
            fake_png = Path(td_retry) / "card_4k.png"
            fake_png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
            ok_resp = mock.MagicMock(status_code=200, text="ok")
            with (
                mock.patch.object(rx.time, "sleep", return_value=None),
                mock.patch.object(rx.requests, "post", side_effect=[TimeoutError("write timed out"), ok_resp]) as m_post,
            ):
                self.assertTrue(rx._send_operator_document("op:tok", "999", str(fake_png), "card_4k.png", "cap"))
                self.assertEqual(m_post.call_count, 2)

        # Workflow isolation & K-1 KV primary / Git commit_sha fallback check + 3-2 per-batch concurrency group
        wf_x = (Path(__file__).resolve().parent.parent / ".github" / "workflows" / "render_x_cards.yml").read_text(encoding="utf-8")
        self.assertIn("group: bcs-x-cards-${{ github.event.client_payload.payload_id || github.event.client_payload.commit_sha || github.run_id }}", wf_x)
        self.assertIn("client_payload.payload_id", wf_x)
        self.assertIn("X-Media-Queue-Secret", wf_x)
        self.assertIn("client_payload.commit_sha", wf_x)
        self.assertIn("?ref=${PAYLOAD_REF}", wf_x)

        # Tier 1 critical bug/crash/drop regression guards (2-1, 2-2, 2-3, 2-4, 2-5, 2-6, 2-8, 2-9, 3-3, 3-7)
        # 2-1: Production refuses empty/synthetic candles (< 6 real bars)
        with self.assertRaises(ValueError):
            rx.normalize_x_card_item(
                {"symbol": "NOCANDLEUSDT", "card_type": "RESISTANCE_MAP", "detected_at": det_ts, "ref_price": 1.0, "sl_price": 0.94, "candles_15m": []},
                fetch_icon=False,
                allow_synthetic=False,
            )

        # 2-2: SL*/TP* tickers (SLERF, SLOTH, TPRO, literal SLUSDT) NEVER crash compliance on monogram fallback
        self.assertEqual(rx._monogram_label("SLERF"), "SLE")
        self.assertEqual(rx._monogram_label("TPRO"), "TPR")
        for risky_sym in ("SLERFUSDT", "TPROUSDT", "SLUSDT", "TPUSDT"):
            it_risky = rx.normalize_x_card_item(
                {"symbol": risky_sym, "exchange": "BINANCE", "card_type": "RESISTANCE_MAP", "detected_at": det_ts, "ref_price": 1.0, "sl_price": 0.94, "levels": levels, "candles_15m": candles},
                fetch_icon=False,
                allow_synthetic=False,
            )
            html_risky = rx.build_x_card_html(it_risky)
            self.assertIn(f"${it_risky['ticker']}", html_risky)
            post_risky = rx.build_x_card_post_text(it_risky)
            self.assertIn(risky_sym, post_risky)

        # 2-3 & 2-4: R1-only (or sub-R1 +8.5%) EARLY_PEAK preserves TRUE peak_pct (no R1 inflation!) and checks ONLY reached R levels
        it_r1_peak = rx.normalize_x_card_item(
            {
                "symbol": "R1PEAKUSDT", "exchange": "BINANCE", "card_type": "EARLY_PEAK",
                "detected_at": det_ts, "closed_at": det_ts + 4 * 3600, "early_trigger": True,
                "ref_price": 100.0, "sl_price": 94.0, "peak_price_7d": 108.5, "peak_pct_7d": 8.5,
                "highest_level_crossed": 0,
                "levels": [{"label": "R1", "price": 110.0, "pct": 10.0}, {"label": "R2", "price": 118.0, "pct": 18.0}, {"label": "R3", "price": 126.0, "pct": 26.0}, {"label": "R4", "price": 135.0, "pct": 35.0}, {"label": "R5", "price": 145.0, "pct": 45.0}],
                "candles_15m": candles,
            },
            fetch_icon=False,
            allow_synthetic=False,
        )
        self.assertEqual(it_r1_peak["peak_pct"], 8.5)
        self.assertAlmostEqual(it_r1_peak["peak_price"], 108.5, places=4)
        self.assertEqual(it_r1_peak["highest_lv"], 0)
        html_r1_peak = rx.build_x_card_html(it_r1_peak)
        self.assertIn('"highestLv":0', html_r1_peak)
        self.assertIn("CFG.highestLv >= 2 ? '✓ R2' : 'R2'", html_r1_peak)
        # 2-6: early_trigger=True on EARLY_PEAK uses Early Peak Close wording (NOT 12h Delayed Release!)
        sp_ep_early = rx.build_operator_card_delivery_spec(it_r1_peak)
        self.assertIn("Early Peak Close", sp_ep_early["post_text"])
        self.assertIn("ahead of our 12h delayed X release", sp_ep_early["post_text"])
        self.assertIn("조기 전략종료 즉시 카드", sp_ep_early["photo_caption"])
        self.assertNotIn("12시간 지연 공개", sp_ep_early["photo_caption"])

        # 2-5: >85h hold span switches to 4H candles so T0 & PEAK stay inside chart across 14D lifecycle
        candles_4h = [[(det_ts - 8 * 14400 + i * 14400) * 1000, 100.0 + i * 0.5, 101.0 + i * 0.5, 99.5 + i * 0.5, 100.5 + i * 0.5, 9000.0] for i in range(48)]
        it_4h = rx.normalize_x_card_item(
            {
                "symbol": "HOLD6DUSDT", "exchange": "BINANCE", "card_type": "MILESTONE_PEAK",
                "detected_at": det_ts, "closed_at": det_ts + 6 * 86400,
                "ref_price": 100.0, "sl_price": 94.0, "peak_price_7d": 124.0, "peak_pct_7d": 24.0,
                "highest_level_crossed": 3, "levels": levels, "candles_15m": candles, "candles_1h": candles[:30], "candles_4h": candles_4h,
            },
            fetch_icon=False,
            allow_synthetic=False,
        )
        self.assertEqual(it_4h["tf_label"], "4H")
        self.assertIn("HOLD6DUSDT · 4H", rx.build_x_card_html(it_4h))

        # 2-8: RESISTANCE_MAP strictly excludes post-T0 candles even when pre-T0 count is between 6 and 15
        mixed_15m = [[(det_ts - (10 - i) * 900) * 1000, 100.0, 101.0, 99.0, 100.5, 1000.0] for i in range(25)]
        it_new = rx.normalize_x_card_item(
            {"symbol": "NEWLISTUSDT", "exchange": "BINANCE", "card_type": "RESISTANCE_MAP", "detected_at": det_ts, "ref_price": 100.0, "sl_price": 94.0, "levels": levels, "candles_15m": mixed_15m},
            fetch_icon=False,
            allow_synthetic=False,
        )
        self.assertTrue(all(c["time"] <= det_ts + 900 for c in it_new["candles"]))
        self.assertEqual(len(it_new["candles"]), 12)

        # 2-9: EARLY_R2 without any bar near R2 does NOT draw floating mid-air R2 beacon
        flat_bars = [[(det_ts - (20 - i) * 900) * 1000, 100.0, 102.0, 99.0, 101.0, 1000.0] for i in range(30)]
        it_no_r2 = rx.normalize_x_card_item(
            {"symbol": "GAPUSDT", "exchange": "BINANCE", "card_type": "EARLY_R2", "detected_at": det_ts, "ref_price": 100.0, "sl_price": 94.0, "peak_price_7d": 116.0, "peak_pct_7d": 16.0, "highest_level_crossed": 2, "levels": levels, "candles_15m": flat_bars},
            fetch_icon=False,
            allow_synthetic=False,
        )
        self.assertIn('"r2HitTime":null', rx.build_x_card_html(it_no_r2))

        # 3-7: HTTP 429 respects Telegram parameters.retry_after (+1s buffer)
        with tempfile.TemporaryDirectory() as td_429:
            fake_png429 = Path(td_429) / "c429.png"
            fake_png429.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
            resp_429 = mock.MagicMock(status_code=429, text='{"ok":false,"parameters":{"retry_after":19}}')
            resp_429.json.return_value = {"ok": False, "parameters": {"retry_after": 19}}
            resp_200 = mock.MagicMock(status_code=200, text="ok")
            sleeps = []
            with (
                mock.patch.object(rx.time, "sleep", side_effect=lambda s: sleeps.append(s)),
                mock.patch.object(rx.requests, "post", side_effect=[resp_429, resp_200]),
            ):
                self.assertTrue(rx._send_operator_document("op:tok", "999", str(fake_png429), "c429.png", "cap"))
            self.assertEqual(sleeps, [20.0])

        # 3-3: Milestone PNG send failure still delivers emergency followup text+buttons so alert is never lost!
        with tempfile.TemporaryDirectory() as td_fb:
            ms_fail_pl = dict(ms_samples[1])
            ms_fail_pl["followup_alert_text"] = "📍 <b>$4USDT · R2 저항 도달 (+17.5%)</b>"
            ms_fail_pl["followup_reply_markup"] = {"inline_keyboard": [[{"text": "📋 복사"}], [{"text": "🔍 검색"}], [{"text": "✍️ 작성"}]]}
            pl_fb = Path(td_fb) / "fb.json"
            pl_fb.write_text(json.dumps({"items": [ms_fail_pl]}), encoding="utf-8")
            sent_fb_msgs = []
            with (
                mock.patch.dict(os.environ, {"BCS_OFFLINE_TEST": "1", "OPERATOR_BOT_TOKEN": "op:tok", "OPERATOR_CHAT_ID": "999", "OPERATOR_DM_ENABLED": "true"}, clear=False),
                mock.patch.object(rx, "render_x_card_png", side_effect=lambda _it, p: Path(p).write_bytes(b"\x89PNG\r\n\x1a\n") and p),
                mock.patch.object(rx, "_send_operator_document", return_value=False),
                mock.patch.object(rx, "_send_operator_message", side_effect=lambda *a, **kw: sent_fb_msgs.append((a[2], a[3] if len(a) > 3 else kw.get("reply_markup"))) or True),
            ):
                res_fb = rx.run_x_cards_from_payload(str(pl_fb))
            self.assertEqual(res_fb["sent"], 0)
            self.assertEqual(len(sent_fb_msgs), 2)
            self.assertIn("카드 PNG 전송 실패", sent_fb_msgs[0][0])
            self.assertIn("R2 저항 도달", sent_fb_msgs[0][0])
            self.assertEqual(len(sent_fb_msgs[0][1]["inline_keyboard"]), 3)
            self.assertIn("X 카드 렌더/전송 일부 오류", sent_fb_msgs[1][0])

        # R-1 (@bcs_scn BIO + X SVG badge across all 3 variants), R-5 (R1 already touched peak note), E-3 (per-item error isolation)
        for v_name in ("RESISTANCE_MAP", "EARLY_R2", "EARLY_PEAK"):
            sample_v = dict(ms_samples[0], card_type=v_name, highest_level_crossed=1 if v_name == "RESISTANCE_MAP" else 2, peak_pct_7d=11.4 if v_name == "RESISTANCE_MAP" else 32.0)
            norm_v = rx.normalize_x_card_item(sample_v, fetch_icon=False)
            html_v = rx.build_x_card_html(norm_v)
            self.assertIn("cta-x-pill", html_v)
            self.assertIn("@bcs_scn BIO", html_v)
            self.assertIn("cta-x-ico", html_v)
            if v_name == "RESISTANCE_MAP":
                spec_r1 = rx.build_operator_card_delivery_spec(norm_v)
                self.assertIn("12h 내 R1 이미 도달", spec_r1["photo_caption"])
                self.assertIn("+11.4%", spec_r1["photo_caption"])

        with tempfile.TemporaryDirectory() as td_iso:
            pl_iso = Path(td_iso) / "iso.json"
            pl_iso.write_text(json.dumps({"items": [{"symbol": "BADUSDT"}, ms_samples[0]]}), encoding="utf-8")
            render_calls = []

            def _fake_render(it_arg, p_arg):
                render_calls.append(it_arg["symbol"])
                if it_arg["symbol"] == "BADUSDT":
                    raise RuntimeError("simulated corrupt candle payload")
                Path(p_arg).write_bytes(b"\x89PNG\r\n\x1a\n")
                return p_arg

            err_alerts_iso = []
            with (
                mock.patch.dict(os.environ, {"BCS_OFFLINE_TEST": "1", "OPERATOR_BOT_TOKEN": "op:tok", "OPERATOR_CHAT_ID": "999", "OPERATOR_DM_ENABLED": "true"}, clear=False),
                mock.patch.object(rx, "render_x_card_png", side_effect=_fake_render),
                mock.patch.object(rx, "_send_operator_document", return_value=True) as m_doc_iso,
                mock.patch.object(rx, "_send_operator_message", side_effect=lambda *a: err_alerts_iso.append(a[2]) or True),
            ):
                res_iso = rx.run_x_cards_from_payload(str(pl_iso))
            self.assertTrue(res_iso["ok"])
            self.assertEqual(res_iso["rendered"], 1)
            self.assertEqual(res_iso["sent"], 1)
            self.assertEqual(m_doc_iso.call_count, 1)
            self.assertEqual(len(res_iso["errors"]), 1)
            self.assertIn("BADUSDT", res_iso["errors"][0])
            # 3-1: Isolated render/send failure notifies Operator with a concise 1-line warning!
            self.assertEqual(len(err_alerts_iso), 1)
            self.assertIn("X 카드 렌더/전송 일부 오류", err_alerts_iso[0])
            self.assertIn("BADUSDT", err_alerts_iso[0])

        # P1 (2-7: direct R3-R5 jump showcases actual tier & peak % without leaking R3-R5 target prices) & P4 (pullback & near-SL operator notes)
        it_r4_jump = rx.normalize_x_card_item(
            {
                "symbol": "JUMPUSDT", "exchange": "BINANCE", "card_type": "MILESTONE_R2",
                "detected_at": det_ts, "updated_at": det_ts + 20 * 3600,
                "ref_price": 100.0, "sl_price": 94.0, "live_price": 110.0,
                "peak_price_7d": 142.0, "peak_pct_7d": 42.0, "highest_level_crossed": 4,
                "levels": levels, "candles_15m": candles, "candles_1h": candles[:30],
                "context_badges": {"FLOW": "ALIGN", "CROWD": "BAL", "RS": "LEAD", "TAKER": "BID"},
            },
            fetch_icon=False,
            allow_synthetic=False,
        )
        html_r4 = rx.build_x_card_html(it_r4_jump)
        self.assertIn("R4 RESISTANCE REACHED", html_r4)
        self.assertIn("+42.0% · R4 REACHED", html_r4)
        self.assertIn("R4 Reached", html_r4)
        self.assertIn("+42.0% PEAK", html_r4)
        # R4 exact target price (130.000) remains gated behind Live Dashboard!
        self.assertNotIn("130.000", html_r4)
        sp_r4 = rx.build_operator_card_delivery_spec(it_r4_jump)
        self.assertIn("R4 Resistance Reached (Peak +42.0%)", sp_r4["post_text"])
        self.assertIn("R4 도달 마일스톤 카드 (+42.0%)", sp_r4["photo_caption"])
        # P4 (1-5 / 1-11): live_price 110 < R2 115*0.985 adds pullback operator reference note
        self.assertIn("조정 중", sp_r4["photo_caption"])

        # P4 (1-9): RESISTANCE_MAP at live_pct <= -3.5% adds near-invalidation operator check warning (NOT inside image!)
        it_near_sl = rx.normalize_x_card_item(
            {
                "symbol": "DIPUSDT", "exchange": "BINANCE", "card_type": "RESISTANCE_MAP",
                "detected_at": det_ts, "ref_price": 100.0, "sl_price": 94.0, "live_price": 95.2,
                "levels": levels, "candles_15m": candles,
            },
            fetch_icon=False,
            allow_synthetic=False,
        )
        sp_near_sl = rx.build_operator_card_delivery_spec(it_near_sl)
        self.assertIn("12h 현재가 -4.8%", sp_near_sl["photo_caption"])
        self.assertIn("게시 전 확인 권장", sp_near_sl["photo_caption"])
        self.assertNotIn("-4.8%", rx.build_x_card_html(it_near_sl))

        root_assets = Path(__file__).resolve().parent.parent / "assets"
        self.assertTrue((root_assets / "bull_logo.png").exists())
        self.assertTrue((root_assets / "bull_logo.svg").exists())
        for fn in (
            "plus-jakarta-sans-600.woff2",
            "plus-jakarta-sans-700.woff2",
            "plus-jakarta-sans-800.woff2",
            "jetbrains-mono-500.woff2",
            "jetbrains-mono-700.woff2",
            "jetbrains-mono-800.woff2",
        ):
            self.assertTrue((root_assets / "fonts" / fn).exists(), f"Missing local font: {fn}")

    def test_2k_shorts_production_cutover_l2_quota_and_config_a_delivery(self):
        """Option S-A + L-2 + Config A: Stage 1 (YT-only, 0 Op MP4), Stage 2/3 (Op MP4 + YT + Weekly 4-ch), L-2=50/day, Free trial CTA, workflow pinning."""
        import copy_master as cm
        import render_batch_video_runner as rbvr
        import render_top4_profit_runner as rt4
        import render_weekly_review_runner as rwrr
        import shorts_capture_v1 as sc1
        import shorts_report_engine_v1 as sre
        import youtube_uploader as yu

        # 1) Copy master Free Trial CTA across EN + 14 localizations + Shorts metadata guards
        self.assertIn("https://t.me/bcs_scn_247", cm.YOUTUBE_SOCIAL_LINKS_EN)
        self.assertIn("Free trial event is now live.", cm.YOUTUBE_SOCIAL_LINKS_EN)
        s1_meta = cm.build_shorts_capture_youtube_meta_dict(
            {
                "symbol": "SOLUSDT",
                "base_coin": "SOL",
                "entry_price": 142.8,
                "levels": [{"price": 153.5, "pct": 7.5}, {"price": 164.2, "pct": 15.0}, {"price": 182.8, "pct": 28.0}, {"price": 207.0, "pct": 45.0}, {"price": 234.5, "pct": 64.2}],
            },
            langs=["en", "es", "ja"],
        )
        self.assertIn("#Shorts", s1_meta["en"]["title"])
        self.assertIn("12h Delayed", s1_meta["en"]["title"])
        self.assertIn("Free trial event is now live.", s1_meta["en"]["description"])
        self.assertIn("Free trial event is now live.", s1_meta["es"]["description"])
        self.assertNotIn("#Bybit", s1_meta["en"]["description"])
        self.assertNotIn(" SL", s1_meta["en"]["description"])

        # 2) L-2 quota defaults (50/day) + Shorts uses only 50u general-pool reserve (0 thumbs, 0 captions -> succeeds even at 9900/10000!)
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("YT_DAILY_MAX_UPLOADS", None)
            os.environ.pop("YT_CAPTURE_DAILY_MAX_UPLOADS", None)
            self.assertEqual(yu.get_yt_daily_max_uploads(), 50)
            self.assertEqual(yu.get_yt_capture_daily_max_uploads(), 50)

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td_q:
            q_path = os.path.join(td_q, "yt_quota.json")
            vid_p = os.path.join(td_q, "short.mp4")
            Path(vid_p).write_bytes(b"\x00" * 4096)
            yu.save_yt_quota_state({"pt_date": yu.get_pacific_date_str(), "uploads": 12, "capture_uploads": 10, "general_units": 9100, "uploaded_keys": []}, state_path=q_path)
            mp = cm.build_youtube_meta_i18n_json_payload(
                upload_key="SHORT1_SOL_TEST",
                symbol="SOLUSDT",
                video_path=vid_p,
                thumbnail_path="",
                meta_by_lang=s1_meta,
                subtitle_paths_by_lang={},
                locale_mode="growth",
                upload_category="capture",
                is_shorts=True,
            )
            mj_p = cm.write_youtube_meta_i18n_json(mp, os.path.join(td_q, "meta.json"))
            fake_yt = mock.MagicMock()
            fake_yt.videos.return_value.insert.return_value.execute.return_value = {"id": "sh_vid_01"}
            fake_yt.videos.return_value.insert.return_value._use_direct_execute = True
            tg_msgs = []
            fake_notif = mock.Mock(send_telegram_single=lambda txt, **kw: tg_msgs.append(txt))
            with mock.patch.dict(os.environ, {"YT_AUTO_UPLOAD_ENABLED": "true", "YT_PRIVACY_STATUS": "public"}, clear=False):
                up_res = yu.upload_from_meta_json(mj_p, youtube_service=fake_yt, quota_state_path=q_path, notif_mod=fake_notif, cleanup_temp_files=False)
            # Release MediaFileUpload file handle cleanly on Windows before TemporaryDirectory cleanup
            try:
                mb = (fake_yt.videos.return_value.insert.call_args.kwargs or {}).get("media_body")
                if mb is not None and getattr(mb, "_fd", None) is not None:
                    mb._fd.close()
            except Exception:
                pass
            self.assertTrue(up_res["ok"])
            self.assertEqual(up_res["units_used"], 0)
            self.assertEqual(up_res["daily_uploads"], 13)
            self.assertEqual(len(tg_msgs), 1)
            self.assertIn("2K 9:16 Shorts", tg_msgs[0])
            self.assertIn("13/50편", tg_msgs[0])

        # 3) Stage 1 Capture 1-coin Shorts: YouTube ONLY, ZERO Operator DM MP4 (Config A!)
        det_ts = 1_798_416_000
        bars = [[(det_ts - (30 - i) * 900) * 1000, 100.0 + i * 0.2, 101.0 + i * 0.2, 99.5 + i * 0.2, 100.4 + i * 0.2, 5000.0] for i in range(30)]
        with tempfile.TemporaryDirectory() as td_s1:
            p1 = os.path.join(td_s1, "yt_short_payload.json")
            Path(p1).write_text(json.dumps({
                "mode": "yt_short_1coin",
                "video_format": "shorts_2k",
                "batch_id": "SHORT1_20261230",
                "items": [{
                    "symbol": "SOLUSDT", "exchange": "BINANCE", "detected_at": det_ts,
                    "ref_price": 142.8, "sl_price": 134.2, "sl_pct": -6.0,
                    "levels": [{"label": f"R{i}", "price": 142.8 * (1 + p / 100), "pct": p} for i, p in enumerate((8, 15, 28, 45, 64), 1)],
                    "context_badges": {"FLOW": "ALIGN", "CROWD": "BAL", "RS": "LEAD", "TAKER": "BID"},
                    "candles_15m": bars,
                }],
            }), encoding="utf-8")

            def _fake_s1_render(pl, out_dir, save_keyframes=False):
                os.makedirs(out_dir, exist_ok=True)
                mp4_p = os.path.join(out_dir, "s1.mp4")
                Path(mp4_p).write_bytes(b"\x00" * 4096)
                return {"mp4_path": mp4_p, "actual_mp4_sec": 49.0}

            with (
                mock.patch.object(sc1, "render_stage1_capture_shorts", side_effect=_fake_s1_render),
                mock.patch.object(rbvr, "_tg_send_video", return_value=True) as m_s1_vid,
                mock.patch.object(yu, "upload_from_meta_json", return_value={"ok": True, "video_id": "s1_abc"}) as m_s1_yt,
                mock.patch.dict(os.environ, {"YT_AUTO_UPLOAD_ENABLED": "true", "YT_VIDEO_FORMAT": "shorts_2k"}, clear=False),
            ):
                r_s1 = rbvr.render_batch_from_payload(p1)
            self.assertTrue(r_s1["ok"])
            self.assertEqual(r_s1["mode"], "yt_short_1coin")
            self.assertFalse(r_s1["operator_video_sent"])
            self.assertEqual(m_s1_vid.call_count, 0)
            self.assertEqual(m_s1_yt.call_count, 1)
            self.assertEqual(r_s1["youtube_url"], "https://youtu.be/s1_abc")

        # 4) Stage 2 TOP 4 & Stage 3 Weekly default (YT_VIDEO_FORMAT=shorts_2k): Operator DM MP4 + X button + YouTube (+ 4-ch Weekly)
        with tempfile.TemporaryDirectory() as td_r:
            top4_p = os.path.join(td_r, "top4.json")
            wk_p = os.path.join(td_r, "weekly.json")
            top4_items = [
                {"symbol": f"COIN{i}USDT", "exchange": "BINANCE", "detected_at": det_ts, "ref_price": 10.0, "sl_price": 9.4, "peak_price_7d": 13.0, "peak_pct_7d": 30.0, "hold_time": "12h", "highest_level_reached": 3, "candles_15m": bars}
                for i in range(1, 5)
            ]
            Path(top4_p).write_text(json.dumps({"pack_id": "TOP4_S2", "date_str": "2026-12-30", "items": top4_items}), encoding="utf-8")
            Path(wk_p).write_text(json.dumps({
                "review_id": "WEEKLY_S3", "date_str": "2026-12-21 ~ 2026-12-27",
                "metrics": {}, "top2": top4_items[:2],
                "sl2": [{"symbol": "INV1USDT", "exchange": "BINANCE", "detected_at": det_ts, "ref_price": 10.0, "sl_price": 9.4, "sl_pct": -6.0, "peak_pct_7d": 3.0, "post_high_pct": 12.0, "candles_15m": bars}],
            }), encoding="utf-8")

            def _fake_rep_render(m_arg, pl_arg, out_dir, save_keyframes=False, filename=None):
                os.makedirs(out_dir, exist_ok=True)
                mp4_p = os.path.join(out_dir, filename or f"{m_arg}.mp4")
                Path(mp4_p).write_bytes(b"\x00" * 4096)
                return {"mp4_path": mp4_p, "actual_mp4_sec": 110.0}

            wk_ch_calls = []
            with (
                mock.patch.object(sre, "render_report_shorts_2k", side_effect=_fake_rep_render),
                mock.patch.object(rbvr, "_tg_send_video", return_value=True) as m_rep_vid,
                mock.patch.object(yu, "upload_from_meta_json", return_value={"ok": True, "video_id": "rep_yt1"}) as m_rep_yt,
                mock.patch("requests.post", side_effect=lambda u, **kw: wk_ch_calls.append(kw.get("json")) or mock.Mock(status_code=200)),
                mock.patch("time.sleep", return_value=None),
                mock.patch.dict(os.environ, {
                    "TELEGRAM_BOT_TOKEN": "pay_tok", "ADMIN_TELEGRAM_ID": "111", "OPERATOR_BOT_TOKEN": "op_tok",
                    "OPERATOR_CHAT_ID": "999", "COMMERCIAL_CHANNEL_ID": "-1001", "PAID_CH_SHORT_ID": "-1002",
                    "PAID_CH_SWING_ID": "-1003", "FREE_CHANNEL_ID": "-1004", "BOT_USERNAME": "bcs_pay_bot",
                    "YT_AUTO_UPLOAD_ENABLED": "true", "YT_VIDEO_FORMAT": "shorts_2k",
                }, clear=False),
            ):
                r_t4 = rt4.run_top4_render_and_deliver(top4_p)
                r_wk = rwrr.run_weekly_render_and_post(wk_p)

            self.assertTrue(r_t4["ok"] and r_t4["operator_video_sent"])
            self.assertEqual(r_t4["video_format"], "shorts_2k")
            self.assertEqual(r_t4["youtube_url"], "https://youtu.be/rep_yt1")
            self.assertTrue(r_wk["ok"] and r_wk["operator_video_sent"] and r_wk["free_text_sent"])
            self.assertEqual(r_wk["video_format"], "shorts_2k")
            self.assertEqual(m_rep_vid.call_count, 2)
            self.assertEqual(m_rep_yt.call_count, 2)
            self.assertEqual(len(wk_ch_calls), 4)
            # X posts for TOP 4 & Weekly include Free trial event CTA
            self.assertIn("Free trial event is now live.", sre.build_report_shorts_x_post("top4", json.loads(Path(top4_p).read_text(encoding="utf-8"))))
            self.assertIn("Free trial event is now live.", sre.build_report_shorts_x_post("weekly", json.loads(Path(wk_p).read_text(encoding="utf-8"))))

        # 5) All 4 media workflows enforce K-1 KV primary fetch + Git commit_sha fallback, YT_VIDEO_FORMAT=shorts_2k, and L-2=50/day
        wf_dir = Path(__file__).resolve().parent.parent / ".github" / "workflows"
        for wf_name in ("render_x_cards.yml", "render_batch_video.yml", "render_top4_profit.yml", "render_weekly_review.yml"):
            wf_txt = (wf_dir / wf_name).read_text(encoding="utf-8")
            self.assertIn("client_payload.payload_id", wf_txt, f"KV payload_id missing in {wf_name}")
            self.assertIn("MEDIA_QUEUE_READ_SECRET", wf_txt, f"KV read secret missing in {wf_name}")
            self.assertIn("X-Media-Queue-Secret", wf_txt, f"KV auth header missing in {wf_name}")
            self.assertIn("WORKER_MEDIA_QUEUE_URL", wf_txt, f"KV worker url missing in {wf_name}")
            self.assertIn("client_payload.commit_sha", wf_txt)
            self.assertIn("?ref=${PAYLOAD_REF}", wf_txt)
            if wf_name != "render_x_cards.yml":
                self.assertIn("YT_VIDEO_FORMAT", wf_txt)
                self.assertIn("YT_DAILY_MAX_UPLOADS", wf_txt)


if __name__ == "__main__":
    unittest.main()
