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
                        "FREE_CHANNEL_ID": "-100999888777",
                        "FREE_CHANNEL_URL": "https://t.me/example_free",
                    },
                    clear=False,
                ),
            ):
                res = rbvr.render_batch_from_payload(payload_p)

            self.assertTrue(res["ok"])
            self.assertEqual(res["mode"], "x_2coin")
            self.assertEqual(m_photo.call_count, 1)
            self.assertEqual(m_video.call_count, 1)
            self.assertEqual(m_video.call_args.args[0], "op_tok")
            self.assertEqual(m_msg.call_count, 0)

    def test_weekly_review_video_operator_only_and_protected_text_free_channel(self):
        cap, mk = dwr.build_weekly_review_caption(
            {"peak_move_avg_7d_display": "+16.4%", "avg_sl_display": "-6.0%"},
            [{"symbol": "SOLUSDT", "peak_pct_7d": 24.5}],
            [{"symbol": "ARBUSDT", "ref_price": 1.0, "sl_price": 0.94, "status": "SL_HIT"}],
            bot_username="bcs_pay_bot",
            date_label="2026-12-27",
        )
        self.assertNotIn("<pre>", cap)
        self.assertNotIn("<code>", cap)
        self.assertEqual(mk["inline_keyboard"][0][0]["url"], "https://t.me/bcs_pay_bot?start=weekly")

        with tempfile.TemporaryDirectory() as td:
            wp = os.path.join(td, "weekly.json")
            Path(wp).write_text(
                json.dumps(
                    {
                        "date_str": "2026-12-27",
                        "metrics": {"peak_move_avg_7d_display": "+16.4%", "avg_sl_display": "-6.0%"},
                        "top2": [{"symbol": "SOLUSDT", "peak_pct_7d": 24.5}],
                        "sl2": [{"symbol": "ARBUSDT", "ref_price": 1.0, "sl_price": 0.94, "status": "SL_HIT"}],
                    }
                ),
                encoding="utf-8",
            )
            calls = []

            def _fake_render(payload, out_mp4):
                Path(out_mp4).parent.mkdir(parents=True, exist_ok=True)
                Path(out_mp4).write_bytes(b"\x00" * 2048)
                return out_mp4

            def _fake_post(url, data=None, json=None, files=None, timeout=120):
                calls.append({"url": url, "data": data, "json": json})
                return mock.Mock(status_code=200)

            with (
                mock.patch.object(rwrr, "TMP_VIDEOS_DIR", os.path.join(td, "v")),
                mock.patch.object(rwrr, "render_weekly_mp4", side_effect=_fake_render),
                mock.patch.object(rwrr.requests, "post", side_effect=_fake_post),
                mock.patch.dict(
                    os.environ,
                    {
                        "TELEGRAM_BOT_TOKEN": "pay_tok",
                        "ADMIN_TELEGRAM_ID": "111222333",
                        "OPERATOR_BOT_TOKEN": "op_tok",
                        "OPERATOR_CHAT_ID": "111222333",
                        "FREE_CHANNEL_ID": "-100999888777",
                        "BOT_USERNAME": "example_bot",
                    },
                    clear=False,
                ),
            ):
                res = rwrr.run_weekly_render_and_post(wp)

            self.assertTrue(res["operator_video_sent"])
            self.assertTrue(res["free_text_sent"])
            self.assertEqual(len(calls), 2)
            self.assertIn("/botop_tok/sendVideo", calls[0]["url"])
            self.assertIn("/botpay_tok/sendMessage", calls[1]["url"])
            self.assertIs(calls[1]["json"]["protect_content"], True)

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


if __name__ == "__main__":
    unittest.main()
