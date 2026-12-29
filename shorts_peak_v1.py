#!/usr/bin/env python3
"""
Stage 2 Standalone Runner — TOP 4 Strategy Closed Peak Replay 2K (1440x2560) 9:16 Shorts.
ZERO modifications to legacy production pipelines, ZERO YouTube upload, ZERO Telegram send.
"""

from __future__ import annotations

import argparse
import json
import os
from typing import Any, Dict

from shorts_capture_v1 import _build_wave_candles
from shorts_report_engine_v1 import render_report_shorts_2k


def build_sample_top4_payload() -> Dict[str, Any]:
    """Build 4 realistic closed profit setups across Binance & Bybit Exclusive."""
    base_ts = 1798416000
    specs = [
        {
            "symbol": "SOLUSDT",
            "exchange": "BINANCE",
            "tf_label": "15M",
            "detected_at": base_ts,
            "ref_price": 142.80,
            "sl_price": 134.23,
            "peak_price_7d": 211.63,
            "peak_pct_7d": 48.2,
            "highest_level_reached": 4,
            "hold_time": "18h 40m",
            "confluence_tag": "Volume Expansion · HTF Momentum Break",
            "reasons": ["4H Structure Reclaim", "3.6x Volume Expansion", "Higher-Timeframe Trend Break"],
            "btc_macro_regime": "BTC_BULLISH_MACRO",
            "context_badges": {"FLOW": "ALIGN", "CROWD": "BAL", "RS": "LEAD", "TAKER": "BID"},
            "anchors": [(0, 138.0), (16, 136.5), (30, 140.2), (38, 142.8), (54, 155.0), (72, 171.0), (92, 194.0), (106, 211.63), (118, 199.5)],
            "dec": 2,
            "seed": 11,
        },
        {
            "symbol": "AEROUSDT",
            "exchange": "BYBIT_EXCLUSIVE",
            "tf_label": "15M",
            "detected_at": base_ts + 3600,
            "ref_price": 1.2400,
            "sl_price": 1.1656,
            "peak_price_7d": 1.6926,
            "peak_pct_7d": 36.5,
            "highest_level_reached": 3,
            "hold_time": "12h 15m",
            "confluence_tag": "Range Compression · Liquidity Breakout",
            "reasons": ["Base Volatility Compression", "Clean Range Breakout", "Relative Strength Leadership"],
            "btc_macro_regime": "BTC_BULLISH_MACRO",
            "context_badges": {"FLOW": "ALIGN", "CROWD": "TILT", "RS": "LEAD", "TAKER": None},
            "anchors": [(0, 1.20), (16, 1.185), (30, 1.22), (38, 1.24), (56, 1.35), (76, 1.50), (102, 1.6926), (118, 1.61)],
            "dec": 4,
            "seed": 23,
        },
        {
            "symbol": "SUIUSDT",
            "exchange": "BINANCE",
            "tf_label": "15M",
            "detected_at": base_ts + 7200,
            "ref_price": 2.450,
            "sl_price": 2.303,
            "peak_price_7d": 3.170,
            "peak_pct_7d": 29.4,
            "highest_level_reached": 3,
            "hold_time": "15h 05m",
            "confluence_tag": "Demand Reclaim · Momentum Ignition",
            "reasons": ["Intraday Demand Reclaim", "Aggressive Taker Bid Shift", "Multi-TF Trend Continuation"],
            "btc_macro_regime": "BTC_NEUTRAL_MACRO",
            "context_badges": {"FLOW": "ALIGN", "CROWD": "BAL", "RS": "LEAD", "TAKER": "BID"},
            "anchors": [(0, 2.38), (18, 2.34), (32, 2.41), (38, 2.45), (58, 2.68), (82, 2.94), (104, 3.17), (118, 3.01)],
            "dec": 3,
            "seed": 37,
        },
        {
            "symbol": "PENDLEUSDT",
            "exchange": "BINANCE",
            "tf_label": "15M",
            "detected_at": base_ts + 10800,
            "ref_price": 4.120,
            "sl_price": 3.873,
            "peak_price_7d": 5.113,
            "peak_pct_7d": 24.1,
            "highest_level_reached": 2,
            "hold_time": "9h 50m",
            "confluence_tag": "Swing Pivot Reclaim · Flow Alignment",
            "reasons": ["Key Pivot Reclaim", "Aligned Price-OI Flow", "Steady Spot Participation"],
            "btc_macro_regime": "BTC_BULLISH_MACRO",
            "context_badges": {"FLOW": "ALIGN", "CROWD": "BAL", "RS": "FLAT", "TAKER": "BID"},
            "anchors": [(0, 4.02), (18, 3.96), (32, 4.06), (38, 4.12), (62, 4.52), (88, 4.88), (104, 5.113), (118, 4.92)],
            "dec": 3,
            "seed": 51,
        },
    ]

    items = []
    for sp in specs:
        ref = sp["ref_price"]
        cands = _build_wave_candles(sp["anchors"], 900, sp["detected_at"] + (118 - 38) * 900, seed=sp["seed"], decimals=sp["dec"])
        items.append({
            "symbol": sp["symbol"],
            "exchange": sp["exchange"],
            "tf_label": sp["tf_label"],
            "detected_at": sp["detected_at"],
            "ref_price": ref,
            "sl_price": sp["sl_price"],
            "peak_price_7d": sp["peak_price_7d"],
            "peak_pct_7d": sp["peak_pct_7d"],
            "highest_level_reached": sp["highest_level_reached"],
            "hold_time": sp["hold_time"],
            "confluence_tag": sp["confluence_tag"],
            "reasons": sp["reasons"],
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

    return {"date_str": "2026-12-29", "items": items}


def main() -> int:
    parser = argparse.ArgumentParser(description="Stage 2 Standalone TOP 4 Peak Replay 2K Shorts")
    parser.add_argument("--sample", action="store_true", help="Render built-in 4-coin sample 2K MP4")
    parser.add_argument("--payload", default="", help="Optional payload JSON path")
    parser.add_argument("--out-dir", default="tmp_shorts_stage2", help="Output directory")
    args = parser.parse_args()

    if args.payload and os.path.exists(args.payload):
        with open(args.payload, "r", encoding="utf-8") as f:
            payload = json.load(f)
    else:
        payload = build_sample_top4_payload()

    res = render_report_shorts_2k("top4", payload, out_dir=args.out_dir, save_keyframes=True)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
