"""Unit tests for Stage 2 (TOP 4 Peak) & Stage 3 (Weekly TOP 2 + 2 Invalidation) 2K Shorts."""

import pytest

import shorts_peak_v1 as sp2
import shorts_report_engine_v1 as sre
import shorts_weekly_v1 as sw3


def test_stage2_top4_full_content_compliance_and_under_180s():
    payload = sp2.build_sample_top4_payload()
    plan, items = sre.build_report_shorts_plan("top4", payload)

    assert len(items) == 4
    # 1 intro + 4 coins x 3 phases (before, replay, reveal) + 1 exit = 14 segments
    assert len(plan["segments"]) == 14
    assert plan["total_sec"] < 175.0

    joined = " ".join(s["sub_en"] + " " + s["tts_en"] for s in plan["segments"])
    sre.assert_report_shorts_compliant(joined, "stage2_all")
    assert "@bcs_scn_247" in joined
    assert "detection criteria" in joined.lower()
    assert "telegram" in plan["segments"][-1]["tts_en"].lower()
    assert "free trial event live" in plan["segments"][-1]["sub_en"].lower()
    assert "free trial event is now live" in plan["segments"][-1]["tts_en"].lower()

    html_doc = sre.build_report_shorts_html(plan, items)
    assert "window.__renderFrame" in html_doc
    assert "window.__SHORTS_REPORT_READY = true" in html_doc
    assert "tg-handle-pill" in html_doc
    assert "#2AABEE" in html_doc
    assert "TOP 4 PEAK REPLAY" in html_doc


def test_stage3_weekly_zero_averages_24h_rebound_and_under_180s():
    payload = sw3.build_sample_weekly_payload()
    plan, items = sre.build_report_shorts_plan("weekly", payload)

    assert len(items) == 4
    assert plan["n_top"] == 2 and plan["n_inv"] == 2
    # 1 intro + 2 winners x 3 phases + 2 invalidations x 2 phases + 1 exit = 12 segments
    assert len(plan["segments"]) == 12
    assert plan["total_sec"] < 175.0

    joined = " ".join(s["sub_en"] + " " + s["tts_en"] for s in plan["segments"])
    sre.assert_report_shorts_compliant(joined, "stage3_all")
    assert "24-hour rebound" in joined.lower()
    assert "autopsy" in joined.lower()
    assert "avg" not in joined.lower()
    assert "average" not in joined.lower()
    assert "win rate" not in joined.lower()
    assert "free trial event live" in plan["segments"][-1]["sub_en"].lower()
    assert "free trial event is now live" in plan["segments"][-1]["tts_en"].lower()

    html_doc = sre.build_report_shorts_html(plan, items)
    assert "frame-ring-red" in html_doc
    assert "WEEKLY TECHNICAL REVIEW" in html_doc
    assert "24H POST" in html_doc
    assert "INVALIDATION AUTOPSY" in html_doc


def test_stage2_3_asr_sanitizer_and_no_r_chip_duplication():
    p2 = sp2.build_sample_top4_payload()
    plan2, items2 = sre.build_report_shorts_plan("top4", p2)
    intro_tts = plan2["segments"][0]["tts_en"]
    assert "and PENDLE" in intro_tts
    all_tts2 = " ".join(s["tts_en"] for s in plan2["segments"])
    assert "four-hour structure reclaim" in all_tts2.lower()
    assert "open interest flow" in all_tts2.lower()

    p3 = sw3.build_sample_weekly_payload()
    plan3, _ = sre.build_report_shorts_plan("weekly", p3)
    all_tts3 = " ".join(s["tts_en"] for s in plan3["segments"])
    assert "invalidation case number 2" in all_tts3.lower()

    html2 = sre.build_report_shorts_html(plan2, items2)
    assert "priceFormatter:" in html2
    assert "textContent = '•'" in html2
    assert "textContent = 'R' + k" not in html2


def test_stage2_3_compliance_guard_blocks_averages_and_forbidden_terms():
    bad_samples = (
        "Avg Peak +32%",
        "Average SL -6%",
        "TP1 reached",
        "SL hit",
        "Win Rate 72%",
        "Track A signal",
        "N=42 total scans",
        "Trailing close ref",
        "Fibonacci 1.618",
    )
    for bad in bad_samples:
        with pytest.raises(ValueError):
            sre.assert_report_shorts_compliant(bad)
