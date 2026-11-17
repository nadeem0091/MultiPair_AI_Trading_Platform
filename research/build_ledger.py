"""Build the candidate-trade ledger (Phase 0-C).

One row per (strategy, bar) candidate on closed UTC bars, with:
* the signal as the live engine produces it (vectorised, proven identical),
* execution-realistic outcomes for the fixed and the EA exit policy,
* Cost_R from the broker cost profile (spread at entry, slippage, commission, swap),
* net R per policy, the period tag (``dev`` / ``holdout``) and signal-time features
  for meta-labelling.

Usage::

    python -m research.build_ledger                    # all registry symbols, M15 + H1
    python -m research.build_ledger --symbols EURUSD --timeframes H1

Research genome = config/strategy_genomes.json **without** per_symbol_overrides
(those were tuned on November 2026 data, inside the holdout period).
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import sys
import time
from typing import Dict, List

import numpy as np
import pandas as pd

from backtester.cost_model import load_cost_profile, quote_to_usd_rate, trade_cost_r
from core.symbol_registry import load_registry
from data_center.feature_engineer import FeatureEngineer
from data_center.lake import LAKE_ROOT, read_ohlc, snapshot_hash, write_partitions
from research.manifest import ExperimentManifest, load_research_config
from research.trade_simulator import Bars, simulate
from strategies.engine_60_vectorized import generate_candidates

TF_SECONDS = {"M15": 900, "H1": 3600}
FEATURE_VERSION = "fe-v1+ml8"
STRATEGY_VERSION = "engine60-v4.0.0-no-overrides"
logger = logging.getLogger("AI_Trading_Platform.Ledger")


def research_genome(path: str = "config/strategy_genomes.json") -> dict:
    with open(path, "r", encoding="utf-8-sig") as f:
        g = json.load(f)
    g["per_symbol_overrides"] = {}
    return g


def signal_features(feat: pd.DataFrame) -> pd.DataFrame:
    """Features known at the close of each bar (no future data)."""
    atr = feat["atr_14"].replace(0, np.nan)
    ts = pd.to_datetime(feat["timestamp_utc"], utc=True)
    out = pd.DataFrame({
        "f_adx": feat["adx_14"], "f_atr_pct": atr / feat["close"],
        "f_bbw_atr": feat["bb_width_atr"], "f_vol_ratio": feat["vol_ratio_20"], "f_close_pos": feat["close_pos"],
        "f_ema50_dist": (feat["close"] - feat["ema_50"]) / atr, "f_ema200_dist": (feat["close"] - feat["ema_200"]) / atr,
        "f_macd_norm": feat["macd_hist"] / atr, "f_body_atr": feat["body_size"] / atr,
        "f_hour": ts.dt.hour, "f_weekday": ts.dt.weekday,
    })
    # Trailing ATR percentile over 500 bars (past only)
    out["f_atr_rank"] = feat["atr_14"].rolling(500, min_periods=100).rank(pct=True)
    return out


def h1_closes(symbols: List[str]) -> Dict[str, pd.Series]:
    out = {}
    for s in symbols:
        d = read_ohlc(s, "H1", columns=["ts_utc", "close"])
        if len(d):
            out[s] = pd.Series(d["close"].to_numpy(), index=pd.DatetimeIndex(d["ts_utc"]))
    return out


def build_one(sym: str, tf: str, spec, genome: dict, profile, usd_closes: Dict[str, pd.Series],
              holdout_start: pd.Timestamp, max_hold: int = 32) -> pd.DataFrame:
    raw = read_ohlc(sym, tf)
    if len(raw) < 1000:
        return pd.DataFrame()
    raw = raw.rename(columns={"ts_utc": "timestamp_utc"})
    feat = FeatureEngineer.compute_features(raw)
    cand = generate_candidates(feat, sym, spec.asset_class, tf, spec.pip_size, genome)
    if cand.empty:
        return cand
    bars = Bars.from_frame(feat, TF_SECONDS[tf], ts_col="timestamp_utc")
    m1_df = read_ohlc(sym, "M1", columns=["ts_utc", "open", "high", "low", "close"])
    m1 = Bars.from_frame(m1_df, 60) if len(m1_df) else None
    sim = simulate(bars, cand["bar_idx"].to_numpy(), cand["direction"].to_numpy(),
                   cand["sl_distance_price"].to_numpy(), cand["rr_ratio"].to_numpy(), spec.point, max_hold, m1)
    led = pd.concat([cand.reset_index(drop=True), sim], axis=1)
    led = led[led["complete"]].drop(columns=["complete"]).reset_index(drop=True)

    spread_pts = feat["spread_points"].to_numpy()[np.minimum(led["bar_idx"].to_numpy() + 1, len(feat) - 1)]
    entry_ts = pd.to_datetime(led["entry_ts"], unit="s", utc=True)
    q2u = quote_to_usd_rate(spec.quote_currency, entry_ts, usd_closes)
    for pol in ("fixed", "ea"):
        c = trade_cost_r(spec, profile, led["entry_ts"].to_numpy(), led[f"{pol}_exit_ts"].to_numpy(),
                         led["direction"].to_numpy(), led["sl_distance_price"].to_numpy(), spread_pts,
                         (led[f"{pol}_exit"] == "SL").to_numpy(), q2u)
        led[f"{pol}_cost_r"] = c["cost_r"].to_numpy()
        led[f"{pol}_net_r"] = led[f"{pol}_gross_r"] - led[f"{pol}_cost_r"]
    led["swap_nights_fixed"] = trade_cost_r(spec, profile, led["entry_ts"].to_numpy(), led["fixed_exit_ts"].to_numpy(),
                                            led["direction"].to_numpy(), led["sl_distance_price"].to_numpy(),
                                            spread_pts, np.zeros(len(led), bool), q2u)["nights"].to_numpy()
    feats = signal_features(feat).iloc[led["bar_idx"].to_numpy()].reset_index(drop=True)
    led = pd.concat([led, feats], axis=1)
    led.insert(0, "timeframe", tf)
    led.insert(0, "symbol", sym)
    led["ts_utc"] = entry_ts          # partition key (year) for the lake writer
    led["period"] = np.where(entry_ts >= holdout_start, "holdout", "dev")
    return led


def main(argv: List[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", nargs="*", default=None)
    ap.add_argument("--timeframes", nargs="+", default=["M15", "H1"])
    ap.add_argument("--cost-profile", default="FTMO_2STEP_USD")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(message)s", handlers=[logging.StreamHandler(sys.stdout)])

    reg = load_registry()
    cfg = load_research_config()
    holdout_start = pd.Timestamp(cfg["holdout_start_utc"], tz="UTC")
    syms = args.symbols or [s for s, sp in reg.items() if sp.is_fx]
    genome = research_genome()
    profile = load_cost_profile(args.cost_profile)
    usd_pairs = [s for s in reg if reg[s].is_fx and "USD" in (reg[s].base_currency, reg[s].quote_currency)]
    usd_closes = h1_closes(usd_pairs)

    manifest = ExperimentManifest(
        name="candidate_ledger", data_snapshot_hash=snapshot_hash(), feature_version=FEATURE_VERSION,
        strategy_version=STRATEGY_VERSION, model_version="none", train_period=(cfg["development_start_utc"], cfg["holdout_start_utc"]),
        validation_period=None, test_period=(cfg["holdout_start_utc"], "open"), random_seed=int(cfg["random_seed"]),
        cost_profile=args.cost_profile, broker_config="FTMO-Demo NY_CLOSE", notes="max_hold=32 bars; fixed + EA policies")
    summary = {}
    for sym in syms:
        for tf in args.timeframes:
            t0 = time.time()
            led = build_one(sym, tf, reg[sym], genome, profile, usd_closes, holdout_start)
            if led.empty:
                summary[f"{sym}_{tf}"] = 0
                continue
            stale = os.path.join(LAKE_ROOT, "ledger", f"symbol={sym}", f"timeframe={tf}")
            if os.path.isdir(stale):
                shutil.rmtree(stale)          # derived data: replace the whole series, never mix runs
            write_partitions(led, sym, tf, kind="ledger", root=LAKE_ROOT)
            summary[f"{sym}_{tf}"] = int(len(led))
            logger.info("%s %s: %d candidates (%.0fs)", sym, tf, len(led), time.time() - t0)
    manifest.notes += f"; rows={sum(summary.values())}"
    path = manifest.save()
    with open(os.path.join("reports", "phase0c_ledger_summary.json"), "w", encoding="utf-8") as f:
        json.dump({"experiment": manifest.experiment_id, "manifest": path, "rows": summary}, f, indent=2)
    print("ledger manifest:", path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
