#!/usr/bin/env python3
"""
Stage 3 Standalone Runner — Weekly Review (TOP 2 Peak + 2 Invalidation Reviews) 2K (1440x2560) 9:16 Shorts.
Strictly ZERO averages, ZERO win rate, ZERO N=/Total Scans, ZERO edits to legacy pipelines.
"""

from __future__ import annotations

import argparse
import json
import os
from typing import Any, Dict

from shorts_capture_v1 import _build_wave_candles
from shorts_peak_v1 import build_sample_top4_payload
from shorts_report_engine_v1 import render_report_shorts_2k


def build_sample_weekly_payload() -> Dict[str, Any]:
    """Build realistic Weekly Review payload: TOP 2 Peak winners + 2 Regret Invalidation cases (24H post-rebound)."""
    top2 = build_sample_top4_payload()["items"][:2]
    base_ts = 1798329600

    inv_specs = [
        {
            "symbol": "DOGEUSDT",
            "exchange": "BINANCE",
            "tf_label": "15M",
            "detected_at": base_ts,
            "ref_price": 0.3400,
            "sl_price": 0.3196,
            "peak_pct_7d": 4.2,
            "post_high_pct": 14.8,
            "autopsy_type": "Liquidity Sweep Rebound",
            "lesson_en": "Strict invalidation protects capital even when post-sweep rebounds occur.",
            "btc_macro_regime": "BTC_VOLATILE_CHOP",
            "context_badges": {"FLOW": "MIX", "CROWD": "HOT", "RS": "FLAT", "TAKER": "ASK"},
            "anchors": [(0, 0.332), (16, 0.328), (30, 0.337), (38, 0.340), (52, 0.354), (66, 0.3175), (84, 0.344), (106, 0.3903), (118, 0.376)],
            "dec": 4,
            "seed": 67,
        },
        {
            "symbol": "OPUSDT",
            "exchange": "BYBIT_EXCLUSIVE",
            "tf_label": "15M",
            "detected_at": base_ts + 7200,
            "ref_price": 1.850,
            "sl_price": 1.739,
            "peak_pct_7d": 2.9,
            "post_high_pct": 9.4,
            "autopsy_type": "Structure Invalidation",
            "lesson_en": "Hard invalidation caps downside cleanly when short-term structure fails.",
            "btc_macro_regime": "BTC_MACRO_PULLBACK",
            "context_badges": {"FLOW": "DIV", "CROWD": "TILT", "RS": "LAG", "TAKER": None},
            "anchors": [(0, 1.81), (16, 1.79), (30, 1.83), (38, 1.85), (50, 1.904), (68, 1.732), (86, 1.81), (108, 2.024), (118, 1.96)],
            "dec": 3,
            "seed": 83,
        },
    ]

    sl2 = []
    for sp in inv_specs:
        ref = sp["ref_price"]
        cands = _build_wave_candles(sp["anchors"], 900, sp["detected_at"] + (118 - 38) * 900, seed=sp["seed"], decimals=sp["dec"])
        sl2.append({
            "symbol": sp["symbol"],
            "exchange": sp["exchange"],
            "tf_label": sp["tf_label"],
            "detected_at": sp["detected_at"],
            "ref_price": ref,
            "sl_price": sp["sl_price"],
            "peak_pct_7d": sp["peak_pct_7d"],
            "post_high_pct": sp["post_high_pct"],
            "autopsy_type": sp["autopsy_type"],
            "lesson_en": sp["lesson_en"],
            "btc_macro_regime": sp["btc_macro_regime"],
            "context_badges": sp["context_badges"],
            "levels": [
                {"label": "R1", "price": round(ref * 1.08, sp["dec"]), "pct": 8.0},
                {"label": "R2", "price": round(ref * 1.16, sp["dec"]), "pct": 16.0},
                {"label": "R3", "price": round(ref * 1.28, sp["dec"]), "pct": 28.0},
                {"label": "R4", "price": round(ref * 1.44, sp["dec"]), "pct": 44.0},
                {"label": "R5", "price": round(ref * 1.62, sp["dec"]), "pct": 62.0},
            ],
            "candles_15m": cands,
        })

    return {"date_str": "2026-12-22 ~ 12-28", "top2": top2, "sl2": sl2}


def main() -> int:
    parser = argparse.ArgumentParser(description="Stage 3 Standalone Weekly Review 2K Shorts")
    parser.add_argument("--sample", action="store_true", help="Render built-in Weekly TOP2 + 2 Invalidation 2K MP4")
    parser.add_argument("--payload", default="", help="Optional payload JSON path")
    parser.add_argument("--out-dir", default="tmp_shorts_stage3", help="Output directory")
    args = parser.parse_args()

    if args.payload and os.path.exists(args.payload):
        with open(args.payload, "r", encoding="utf-8") as f:
            payload = json.load(f)
    else:
        payload = build_sample_weekly_payload()

    res = render_report_shorts_2k("weekly", payload, out_dir=args.out_dir, save_keyframes=True)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
