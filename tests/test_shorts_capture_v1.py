"""Unit tests for Stage 1 standalone 9:16 Capture Shorts module (shorts_capture_v1.py)."""

import pytest

import shorts_capture_v1 as sc


def test_stage1_copy_option_2a_zero_forbidden_terms():
    payload = sc.build_sample_sol_payload()
    segments, levels = sc.build_stage1_copy_segments(payload)
    assert len(segments) == 11
    assert len(levels) == 5
    keys = [s["key"] for s in segments]
    assert keys == ["hook", "profile", "zone", "tp1", "tp2", "tp3", "tp4", "tp5", "summary", "teaser", "exit"]

    joined = " ".join(s["sub_en"] + " " + s["tts_en"] for s in segments)
    sc.assert_shorts_copy_compliant(joined, "all_segments")
    assert "Fibonacci" not in joined
    assert "high-volume node" not in joined.lower()
    assert "neural telemetry" not in joined.lower()
    assert "invalidation" in joined.lower()
    assert "times risk" in joined
    assert " R " not in joined  # Prevent ASR mishearing "1.3 R" as "1.3 are"
    assert "@bcs_scn_247" in joined
    exit_seg = next(s for s in segments if s["key"] == "exit")
    assert "telegram" in exit_seg["tts_en"].lower()
    assert "@bcs_scn_247" in exit_seg["sub_en"]
    assert "free trial event live" in exit_seg["sub_en"].lower()
    assert "free trial event is now live" in exit_seg["tts_en"].lower()


def test_stage1_spoken_price_trims_trailing_zeros():
    assert sc._fmt_price_spoken(142.800) == "142.8"
    assert sc._fmt_price_spoken(153.510) == "153.51"
    assert sc._fmt_price_spoken(100.000) == "100"
    assert sc._fmt_price_spoken(0.08817) == "0.0882"


def test_stage1_compliance_guard_blocks_forbidden_words():
    for bad in ("TP1 reached", "SL hit", "Take Profit zone", "Fibonacci 1.618", "1H high-volume node", "12H DELAYED", "Track A"):
        with pytest.raises(ValueError):
            sc.assert_shorts_copy_compliant(bad)


def test_stage1_timeline_order_and_under_60s():
    payload = sc.build_sample_sol_payload()
    segments, _ = sc.build_stage1_copy_segments(payload)
    tl = sc.plan_stage1_timeline(segments)

    assert tl["total_sec"] < 65.0
    pb = tl["phase_bounds"]
    tp_t = tl["tp_timings"]
    assert pb["profileEnd"] < pb["detectAt"]
    assert pb["detectAt"] < tp_t[1]["drawStart"] < tp_t[1]["arrivedAt"]
    for tier in range(2, 6):
        assert tp_t[tier - 1]["voiceEnd"] < tp_t[tier]["drawStart"] < tp_t[tier]["arrivedAt"]
    assert tp_t[5]["voiceEnd"] < pb["summaryStart"] < pb["teaserStart"] < pb["exitStart"] < tl["total_sec"]

    # Confirm 4H and 1D macro switches trigger whoosh SFX
    sfx_keys = [x["key"] for x in tl["sfx_schedule"]]
    assert "lock" in sfx_keys
    assert sfx_keys.count("whoosh") == 2
    assert "tick" in sfx_keys


def test_stage1_upload_spacing_30min_and_12h_delay():
    scan_ts = 1_700_000_000
    # Before 12h delay expires -> blocked
    ok, reason, wait_s = sc.is_capture_eligible_for_shorts_upload(scan_ts, scan_ts + 11 * 3600)
    assert not ok
    assert reason == "delay_gate_pending"
    assert wait_s == 3600

    # After 12h delay, no prior upload -> ready
    now_ok = scan_ts + 12 * 3600
    ok2, reason2, wait2 = sc.is_capture_eligible_for_shorts_upload(scan_ts, now_ok, last_upload_ts=None)
    assert ok2 and reason2 == "ready" and wait2 == 0

    # After 12h delay, last upload was only 10 min ago -> must wait 20 min (1200s)
    ok3, reason3, wait3 = sc.is_capture_eligible_for_shorts_upload(scan_ts, now_ok, last_upload_ts=now_ok - 600)
    assert not ok3
    assert reason3 == "upload_spacing_cooldown"
    assert wait3 == 1200

    # Exactly 30 min (1800s) elapsed -> ready
    ok4, reason4, wait4 = sc.is_capture_eligible_for_shorts_upload(scan_ts, now_ok, last_upload_ts=now_ok - 1800)
    assert ok4 and reason4 == "ready" and wait4 == 0


def test_stage1_html_builds_cleanly_with_all_timeframes_and_badges():
    payload = sc.build_sample_sol_payload()
    # Inject an invalid decimal context value to confirm strict display-only allowlist drops it
    payload["context_badges"]["RAW_DEC"] = "1.2345"
    segments, levels = sc.build_stage1_copy_segments(payload)
    tl = sc.plan_stage1_timeline(segments)
    html_doc = sc.build_stage1_shorts_html(payload, levels, tl)

    assert "window.__renderFrame" in html_doc
    assert "window.__SHORTS_READY = true" in html_doc
    assert '"15m"' in html_doc and '"4h"' in html_doc and '"1d"' in html_doc
    assert "RAW_DEC" not in html_doc
    assert "1.2345" not in html_doc
    assert "BULL SCANNER" in html_doc
    assert "@bcs_scn_247" in html_doc
    assert "tg-handle-pill" in html_doc
    assert "#2AABEE" in html_doc
    assert "#B45309" in html_doc  # Metallic Gold rocket shaft (replaces emerald)
    assert "const shaftW = 8;" in html_doc
    assert "r1Ceil" in html_doc
    assert (sc.SHORTS_OUT_W, sc.SHORTS_OUT_H) == (1440, 2560)
    assert abs(sc.SHORTS_SCALE_FACTOR - (4.0 / 3.0)) < 1e-6
    summary_seg = next(s for s in segments if s["key"] == "summary")
    assert "level R1 to level R5" in summary_seg["tts_en"]
