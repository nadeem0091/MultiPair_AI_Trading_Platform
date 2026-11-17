"""Phase 2 / 4 studies on the development ledger (holdout untouched).

* Module 8: Bayesian vs legacy vs equal weights, refit every 180 days, applied to the next window (OOS).
* Module 9: meta-labelling walk-forward (HGB champion vs GBM legacy family) on EA-policy trades.
* Module 10: net expectancy by transition regime, and the effect of the regime risk multiplier.
* Module 11: exit policies vs the fixed 1:3 baseline, on the later half of the development period only.
"""
from __future__ import annotations

import json
import logging
import os
import sys
from typing import Dict

import duckdb
import numpy as np
import pandas as pd

from ai_engine.module10_regime_transition import classify, regime_risk_multiplier, transition_features
from ai_engine.module11_exit_optimizer import compare_policies, summarise
from ai_engine.module8_bayesian_strategy_intelligence import walk_forward_weight_test
from ai_engine.module9_meta_labeling import BASE_FEATURES, MetaLabeler, build_xy, stable_features
from core.symbol_registry import load_registry
from data_center.feature_engineer import FeatureEngineer
from data_center.lake import LAKE_ROOT, read_ohlc
from research.ledger_io import categories, load_trades
from research.trade_simulator import Bars

logger = logging.getLogger("AI_Trading_Platform.Phase2_4")
TF_SEC = {"M15": 900, "H1": 3600}


def load_dev(columns) -> pd.DataFrame:
    pattern = os.path.join(LAKE_ROOT, "ledger", "*", "*", "*", "*.parquet").replace("\\", "/")
    con = duckdb.connect()
    try:
        return con.execute(f"SELECT {', '.join(columns)} FROM read_parquet('{pattern}', hive_partitioning=false) "
                           "WHERE period = 'dev'").df()
    finally:
        con.close()


def weighted_stats(r: pd.Series, w: pd.Series) -> Dict[str, float]:
    m = w > 0
    if not m.any():
        return {"trades": 0, "net_expectancy_r": float("nan"), "weighted_expectancy_r": float("nan")}
    return {"trades": int(m.sum()), "net_expectancy_r": float(r[m].mean()),
            "weighted_expectancy_r": float(np.average(r[m], weights=w[m]))}


def module8_study(trades: pd.DataFrame) -> Dict:
    t = trades.rename(columns={"ea_net_r": "net_r", "ea_exit_ts": "exit_ts"})
    oos = walk_forward_weight_test(t, refit_every_days=180, min_history_days=730)
    if oos is None:
        return {}
    return {"oos_trades_all": int(len(oos)),
            "equal_weight_all": weighted_stats(oos["net_r"], pd.Series(1.0, index=oos.index)),
            "legacy_tp_rate_rule": weighted_stats(oos["net_r"], oos["legacy_weight"]),
            "bayes_lower_bound": weighted_stats(oos["net_r"], oos["weight"]),
            "bayes_cells_with_weight": int((oos.groupby(["strategy_id", "symbol", "timeframe"])["weight"].max() > 0).sum()),
            "max_bayes_weight": float(oos["weight"].max()), "max_legacy_weight": float(oos["legacy_weight"].max())}


def module9_study(trades: pd.DataFrame, seed: int) -> Dict:
    """``trades``: a seeded random sample (about 600k) of non-overlapping EA trades with features."""
    d = build_xy(trades)
    feats = BASE_FEATURES + [c for c in d.columns if c.startswith("grp_")]
    d = d.dropna(subset=feats)
    d = d.sample(n=min(len(d), 600_000), random_state=seed).sort_values("entry_ts")
    out = {}
    for name in ("hgb", "lgbm", "gbm"):
        sub = d if name in ("hgb", "lgbm") else d.iloc[:: max(1, len(d) // 150_000)]
        folds = MetaLabeler(name, seed=seed).walk_forward(sub, feats, n_splits=4, max_train=300_000 if name in ("hgb", "lgbm") else 80_000)
        out[name] = {"folds": [f.__dict__ for f in folds], "stable_features": stable_features(folds),
                     "mean_exp_r_all": float(np.mean([f.exp_r_all for f in folds])),
                     "mean_exp_r_taken": float(np.nanmean([f.exp_r_taken for f in folds])),
                     "mean_take_rate": float(np.mean([f.take_rate for f in folds])),
                     "mean_brier_vs_base": float(np.mean([f.brier - f.brier_base for f in folds])),
                     "mean_ece": float(np.mean([f.ece for f in folds]))}
    return out


def module10_11_study(later: pd.DataFrame, cut: float, reg, seed: int) -> Dict:
    """``later``: non-overlapping EA trades from the later half (entry >= ``cut``), capped per series."""
    rng = np.random.default_rng(seed)
    exit_rows, regime_rows = [], []
    for (sym, tf), g in later.groupby(["symbol", "timeframe"], observed=True):
        sym, tf = str(sym), str(tf)
        raw = read_ohlc(sym, tf).rename(columns={"ts_utc": "timestamp_utc"})
        feat = FeatureEngineer.compute_features(raw)
        bars = Bars.from_frame(feat, TF_SEC[tf], "timestamp_utc")
        g = g.iloc[rng.permutation(len(g))[:20_000]]
        pol = compare_policies(bars, g["bar_idx"].to_numpy(), g["direction"].to_numpy(),
                               g["sl_distance_price"].to_numpy(), reg[sym].point, g["fixed_cost_r"].to_numpy())
        pol["concept_group"] = g["concept_group"].to_numpy()
        exit_rows.append(pol)
        rg = classify(transition_features(feat))
        idx = g["bar_idx"].to_numpy()
        regime_rows.append(pd.DataFrame({"regime": rg["regime"].to_numpy()[idx], "conf": rg["regime_confidence"].to_numpy()[idx],
                                         "stab": rg["regime_stability"].to_numpy()[idx], "net_r": g["ea_net_r"].to_numpy()}))
    pol = pd.concat(exit_rows, ignore_index=True)
    exits = {"ALL": summarise(pol.drop(columns="concept_group"))}
    for grp, gp in pol.groupby("concept_group", observed=True):
        exits[grp] = summarise(gp.drop(columns="concept_group"))
    rr = pd.concat(regime_rows, ignore_index=True)
    rr["mult"] = [regime_risk_multiplier(a, b, c) for a, b, c in zip(rr.regime, rr.conf, rr.stab)]
    by = rr.groupby("regime")["net_r"].agg(["count", "mean"]).rename(columns={"count": "trades", "mean": "net_expectancy_r"})
    regimes = {"by_regime": by.to_dict(orient="index"),
               "unweighted_expectancy_r": float(rr["net_r"].mean()),
               "regime_risk_weighted_expectancy_r": float(np.average(rr["net_r"], weights=rr["mult"])),
               "sample_period_start_utc": str(pd.Timestamp(cut, unit="s", tz="UTC"))}
    return {"module11_exits": exits, "module10_regimes": regimes}


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(message)s", handlers=[logging.StreamHandler(sys.stdout)])
    seed = 20261117
    cols = ["symbol", "timeframe", "strategy_id", "concept_group", "direction", "bar_idx", "entry_ts", "ea_exit_ts",
            "fixed_exit_ts", "ea_net_r", "fixed_net_r", "fixed_cost_r", "sl_distance_price", "entry_price", "rr_ratio",
            "f_adx", "f_atr_pct", "f_bbw_atr", "f_vol_ratio", "f_close_pos", "f_ema50_dist", "f_ema200_dist",
            "f_macd_norm", "f_body_atr", "f_hour", "f_weekday", "f_atr_rank"]
    cats = categories()
    # Pass 1 (light columns, all trades): Module 8 and the counts
    light = load_trades(["symbol", "timeframe", "strategy_id", "concept_group", "entry_ts", "ea_exit_ts", "ea_net_r"],
                        "ea_exit_ts", cats=cats)
    n_all = len(light)
    cut = float(light["entry_ts"].quantile(0.5))
    logger.info("non-overlapping dev trades: %d", n_all)
    out = {"n_trades": int(n_all)}
    out["module8"] = module8_study(light)
    del light
    logger.info("module 8 done: %s", {k: v for k, v in out["module8"].items() if "weight" in k})
    # Pass 2 (features, ~700k random sample): Module 9
    sample = load_trades(cols, "ea_exit_ts", sample_rate=min(1.0, 700_000 / max(n_all, 1)), seed=seed, cats=cats)
    out["module9"] = module9_study(sample, seed)
    del sample
    logger.info("module 9 done")
    # Pass 3 (later half, 20k per series): Modules 10 / 11
    later = load_trades(cols, "ea_exit_ts", min_entry_ts=int(cut), per_series_cap=20_000, seed=seed, cats=cats)
    out.update(module10_11_study(later, cut, load_registry(), seed))
    logger.info("modules 10/11 done")
    with open(os.path.join("reports", "phase2_4_studies.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2, default=float)
    print("reports/phase2_4_studies.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
