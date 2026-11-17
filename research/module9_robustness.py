"""Is the Module 9 meta-labeller edge real, or a cost/SL-size filter in disguise?

Same sample and walk-forward folds as ``run_phase2_4_studies.module9_study`` (HGB). For each test fold:

* model take-set: expectancy, 90% block-bootstrap CI, gross vs cost decomposition, concentration;
* simple baselines with the same take rate, thresholds fitted on the training fold only:
  - ``top_sl_atr``: widest stop relative to ATR,
  - ``wide_sl_pips``: widest stop in pips, an ex-ante cost proxy (spread + commission are roughly
    fixed in pips, so cost in R falls as the stop widens),
  - ``random``: random subset (mean of 50 draws);
* the model restricted to the trades the ``wide_sl_pips`` filter would *not* take (does it add anything beyond cost?).

Realised ``*_cost_r`` must **not** be used as a filter: it includes stop-exit slippage and swap nights,
which depend on the trade's outcome (look-ahead). An earlier draft did this and got +0.3 to +0.5 R.

Usage: ``python -m research.module9_robustness [--out reports/module9_robustness.json]``. Dev period only.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from typing import Dict, List

import numpy as np
import pandas as pd

from ai_engine.module9_meta_labeling import BASE_FEATURES, MetaLabeler, build_xy
from backtester.advanced_validation import block_bootstrap_ci, purged_walk_forward_splits
from research.ledger_io import categories, count_trades, load_trades

logger = logging.getLogger("AI_Trading_Platform.M9Robust")
COLS = ["symbol", "timeframe", "strategy_id", "concept_group", "direction", "bar_idx", "entry_ts", "ea_exit_ts",
        "ea_net_r", "ea_gross_r", "ea_cost_r", "sl_distance_price", "sl_pips", "entry_price", "rr_ratio",
        "f_adx", "f_atr_pct", "f_bbw_atr", "f_vol_ratio", "f_close_pos", "f_ema50_dist", "f_ema200_dist",
        "f_macd_norm", "f_body_atr", "f_hour", "f_weekday", "f_atr_rank"]


def _stats(r: np.ndarray, gross: np.ndarray, cost: np.ndarray, seed: int) -> Dict[str, float]:
    if len(r) == 0:
        return {"n": 0}
    m, lo, hi = block_bootstrap_ci(r, np.mean, alpha=0.1, seed=seed) if len(r) >= 30 else (float(np.mean(r)), np.nan, np.nan)
    return {"n": int(len(r)), "net_r": float(m), "ci90": [float(lo), float(hi)],
            "gross_r": float(np.mean(gross)), "cost_r": float(np.mean(cost)), "win_rate": float((r > 0).mean())}


def _top_by(train_vals: np.ndarray, test_vals: np.ndarray, rate: float, high: bool) -> np.ndarray:
    q = np.nanquantile(train_vals, 1 - rate if high else rate)
    return test_vals >= q if high else test_vals <= q


def run(seed: int = 20261117, n_sample: int = 600_000, n_splits: int = 4, max_train: int = 300_000) -> Dict:
    cats = categories()
    n_pool = count_trades("ea_exit_ts", cats=cats)
    trades = load_trades(COLS, "ea_exit_ts", sample_rate=min(1.0, 1.15 * n_sample / max(n_pool, 1)), seed=seed, cats=cats)
    d = build_xy(trades)
    feats = BASE_FEATURES + [c for c in d.columns if c.startswith("grp_")]
    d = d.dropna(subset=feats)
    d = d.sample(n=min(len(d), n_sample), random_state=seed).sort_values("entry_ts").reset_index(drop=True)
    X, y = d[feats].to_numpy(float), d["y"].to_numpy()
    r, gross, cost = d["ea_net_r"].to_numpy(), d["ea_gross_r"].to_numpy(), d["ea_cost_r"].to_numpy()
    sl_atr, sl_pips = d["sl_atr"].to_numpy(), d["sl_pips"].to_numpy(float)
    ml = MetaLabeler("hgb", seed=seed)
    rng = np.random.default_rng(seed)
    folds: List[Dict] = []
    for k, (tr, te) in enumerate(purged_walk_forward_splits(d["entry_ts"].to_numpy(), d["ea_exit_ts"].to_numpy(), n_splits)):
        tr = tr[-max_train:]
        model = ml._fit_calibrated(X[tr], y[tr])
        p = model.predict_proba(X[te])[:, 1]
        wins, losses = r[tr][r[tr] > 0], -r[tr][r[tr] <= 0]
        ml.avg_win, ml.avg_loss = float(wins.mean()), float(losses.mean())
        take = ml.expected_r(p) >= ml.policy.min_expected_r
        rate = max(float(take.mean()), 1e-4)
        wide_sl = _top_by(sl_pips[tr], sl_pips[te], rate, high=True)       # ex-ante only
        top_sl = _top_by(sl_atr[tr], sl_atr[te], rate, high=True)
        rand = [float(r[te][rng.random(len(te)) < rate].mean()) for _ in range(50)]
        sel = d.iloc[te[take]]
        not_cheap = ~wide_sl
        # same-rate model pick inside the non-cheap trades: top `rate` share by p
        p_nc = p[not_cheap]
        model_nc = p_nc >= np.quantile(p_nc, 1 - rate) if len(p_nc) else np.zeros(0, bool)
        r_nc, g_nc, c_nc = r[te][not_cheap], gross[te][not_cheap], cost[te][not_cheap]
        folds.append({
            "fold": k, "test_start_utc": str(pd.Timestamp(d["entry_ts"].iloc[te].min(), unit="s", tz="UTC")),
            "test_end_utc": str(pd.Timestamp(d["entry_ts"].iloc[te].max(), unit="s", tz="UTC")),
            "n_test": int(len(te)), "take_rate": float(take.mean()),
            "all": _stats(r[te], gross[te], cost[te], seed),
            "model": _stats(r[te][take], gross[te][take], cost[te][take], seed),
            "wide_sl_pips_same_rate": _stats(r[te][wide_sl], gross[te][wide_sl], cost[te][wide_sl], seed),
            "top_sl_atr_same_rate": _stats(r[te][top_sl], gross[te][top_sl], cost[te][top_sl], seed),
            "random_same_rate_mean_net_r": float(np.nanmean(rand)),
            "model_excluding_wide_sl_pips": _stats(r_nc[model_nc], g_nc[model_nc], c_nc[model_nc], seed),
            "model_overlap_with_wide_sl_pips": float((take & wide_sl).sum() / max(1, take.sum())),
            "model_sl_atr_median": float(np.nanmedian(sl_atr[te][take])) if take.any() else float("nan"),
            "all_sl_atr_median": float(np.nanmedian(sl_atr[te])),
            "model_unique_bars": int(sel[["symbol", "entry_ts"]].drop_duplicates().shape[0]),
            "model_by_symbol": sel["symbol"].value_counts().head(8).to_dict(),
            "model_by_timeframe": sel["timeframe"].value_counts().to_dict(),
            "model_by_group": sel["concept_group"].value_counts().to_dict(),
        })
        logger.info("fold %d: model %s | wide_sl_pips %s | top_sl %s", k, folds[-1]["model"].get("net_r"),
                    folds[-1]["wide_sl_pips_same_rate"].get("net_r"), folds[-1]["top_sl_atr_same_rate"].get("net_r"))
    pos = [f["model"].get("net_r", np.nan) > 0 for f in folds]
    return {"n_trades_pool": int(n_pool), "n_sample": int(len(d)), "n_symbols": int(d["symbol"].nunique()),
            "folds": folds, "model_positive_folds": int(np.sum(pos)), "n_folds": len(folds),
            "model_ci_lo_positive_folds": int(sum(f["model"].get("ci90", [np.nan])[0] > 0 for f in folds))}


def main(argv: List[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join("reports", "module9_robustness.json"))
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(message)s", handlers=[logging.StreamHandler(sys.stdout)])
    out = run()
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2, default=float)
    print(args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
