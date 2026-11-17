"""Phase 1 validation run: Strategy Promotion Report on the development period.

Unit of promotion: strategy x timeframe, pooled across all pairs, one position at
a time per (strategy, symbol, timeframe). The holdout period is not read.

Trials (for DSR): every (strategy, symbol, timeframe) cell is a trial, plus the
platform's earlier searches (96 synth combos x 28 pairs x 2 TFs, 5 genomes x 7
majors), so the deflation reflects the real search, not just this run.
"""
from __future__ import annotations

import json
import logging
import os
import sys
from typing import Dict, List

import duckdb
import numpy as np
import pandas as pd

from backtester.advanced_validation import (
    PromotionGate, block_bootstrap_ci, monte_carlo_breach, pbo_cscv, promotion_decision, sharpe_per_trade,
)
from data_center.lake import LAKE_ROOT
from research.manifest import ExperimentManifest, TrialsLog, load_research_config
from data_center.lake import snapshot_hash
from research.ledger_io import categories, load_trades

PRIOR_TRIALS = 96 * 28 * 2 + 5 * 7          # earlier Module 7 + Module 6 searches on this platform
COLUMNS = ["symbol", "timeframe", "strategy_id", "concept_group", "direction", "entry_ts", "fixed_exit_ts",
           "ea_exit_ts", "fixed_net_r", "ea_net_r", "fixed_gross_r", "ea_gross_r", "fixed_cost_r", "period"]
logger = logging.getLogger("AI_Trading_Platform.Phase1")


def load_ledger(period: str = "dev", root: str = LAKE_ROOT) -> pd.DataFrame:
    pattern = os.path.join(root, "ledger", "*", "*", "*", "*.parquet").replace("\\", "/")
    con = duckdb.connect()
    try:
        df = con.execute(f"SELECT {', '.join(COLUMNS)} FROM read_parquet('{pattern}', hive_partitioning=false) "
                         "WHERE period = ?", [period]).df()
    finally:
        con.close()
    return df


def non_overlapping(df: pd.DataFrame, exit_col: str) -> pd.DataFrame:
    """Keep a candidate only if the previous accepted trade of the same (symbol, tf, strategy) has exited."""
    df = df.sort_values(["symbol", "timeframe", "strategy_id", "entry_ts"], kind="mergesort").reset_index(drop=True)
    keep = np.zeros(len(df), dtype=bool)
    g = (df["symbol"] + "|" + df["timeframe"] + "|" + df["strategy_id"]).to_numpy()
    e, x = df["entry_ts"].to_numpy(), df[exit_col].to_numpy()
    last_g, last_exit = None, -1
    for i in range(len(df)):
        if g[i] != last_g:
            last_g, last_exit = g[i], -1
        if e[i] >= last_exit:
            keep[i] = True
            last_exit = x[i]
    return df[keep].reset_index(drop=True)


def monthly_matrix(df: pd.DataFrame, key: str, r_col: str) -> pd.DataFrame:
    m = pd.to_datetime(df["entry_ts"], unit="s", utc=True).dt.tz_localize(None).dt.to_period("M")
    return df.assign(month=m).pivot_table(index="month", columns=key, values=r_col, aggfunc="mean").fillna(0.0)


def _unit_categorical(trades: pd.DataFrame) -> pd.Categorical:
    """'strategy|TF' as a categorical (no per-row string building on 10 M+ rows)."""
    gb = trades.groupby(["strategy_id", "timeframe"], observed=True, sort=True)
    labels = [f"{a}|{b}" for a, b in gb.size().index]
    return pd.Categorical.from_codes(gb.ngroup().to_numpy(), categories=labels)


def evaluate(policy: str, led: pd.DataFrame, n_trials: int, gate: PromotionGate, seed: int,
             prefiltered: bool = False) -> Dict:
    """``prefiltered=True``: ``led`` is already non-overlapping for this policy (``ledger_io.load_trades``)."""
    r_col, x_col = f"{policy}_net_r", f"{policy}_exit_ts"
    trades = led if prefiltered else non_overlapping(led, x_col)
    trades["unit"] = _unit_categorical(trades)
    cell = trades.groupby(["strategy_id", "symbol", "timeframe"], observed=True)[r_col].apply(sharpe_per_trade)
    var_sr = float(np.nanvar(cell.to_numpy()))
    pbo = pbo_cscv(monthly_matrix(trades, "unit", r_col).to_numpy(), n_blocks=10)

    # Walk-forward OOS of a fixed rule: the selection is the trial, so OOS = after the first 30% of time
    t_cut = np.quantile(trades["entry_ts"], 0.30)
    results = []
    for unit, g in trades.groupby("unit", observed=True):
        g = g.sort_values("entry_ts")
        oos = g[g["entry_ts"] >= t_cut]
        day = oos["entry_ts"].to_numpy() // 86400
        mc = monte_carlo_breach(day, oos[r_col].to_numpy(), 0.5, 3.8, 8.0, horizons=(20, 30, 60), n_sims=2000, seed=seed) if len(oos) else {}
        p30 = mc.get("30d", {}).get("p_any_breach")
        res = promotion_decision(str(unit), oos[r_col].to_numpy(), n_trials, var_sr, pbo["pbo"], p30, gate, seed)
        # Cross-pair stability: share of pairs with positive OOS expectancy, and IS-half -> OOS-half agreement
        per_pair = oos.groupby("symbol", observed=True)[r_col].mean()
        rng = np.random.default_rng(seed)
        agree = []
        syms = per_pair.index.to_numpy()
        for _ in range(20):
            if len(syms) < 4:
                break
            a = rng.permutation(syms)[: len(syms) // 2]
            ina = oos["symbol"].isin(a)
            agree.append(float((oos.loc[ina, r_col].mean() > 0) == (oos.loc[~ina, r_col].mean() > 0)))
        res.metrics.update({
            "pairs_positive_share": float((per_pair > 0).mean()) if len(per_pair) else float("nan"),
            "cross_pair_sign_agreement": float(np.mean(agree)) if agree else float("nan"),
            "mc": mc, "concept_group": str(g["concept_group"].iloc[0]),
            "avg_cost_r": float(g["fixed_cost_r"].mean()),
        })
        results.append(res.to_dict())
    return {"policy": policy, "n_trades": int(len(trades)), "var_sr_cells": var_sr, "pbo_selection": pbo,
            "oos_start_utc": str(pd.Timestamp(t_cut, unit="s", tz="UTC")), "results": results}


def old_method_check(led: pd.DataFrame, r_col: str) -> List[Dict]:
    """How did the old Phase 4 'top performers' (selected on ~2 weeks of data) do over the full dev period?"""
    p = os.path.join("reports", "phase4_strategy_audit.json")
    if not os.path.exists(p):
        return []
    old = json.load(open(p, encoding="utf-8-sig")).get("top_25_strategy_performers", [])
    out = []
    for o in old:
        g = led[(led.symbol == o["broker_symbol"]) & (led.timeframe == o["timeframe"]) & (led.strategy_id == o["strategy_id"])]
        if g.empty:
            out.append({"cell": f"{o['strategy_id']}|{o['broker_symbol']}|{o['timeframe']}", "note": "not a rule strategy (AI synth) or no data"})
            continue
        m, lo, hi = block_bootstrap_ci(g[r_col].to_numpy(), np.mean, alpha=0.1)
        out.append({"cell": f"{o['strategy_id']}|{o['broker_symbol']}|{o['timeframe']}",
                    "old_trades": o["total_trades"], "old_win_rate_pct": o["win_rate_pct"], "old_pf": o["profit_factor"],
                    "old_trust_weight": o["trust_weight"], "dev_trades": int(len(g)), "dev_net_expectancy_r": m,
                    "ci90": [lo, hi], "dev_win_rate_pct": float((g[r_col] > 0).mean() * 100)})
    return out


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(message)s", handlers=[logging.StreamHandler(sys.stdout)])
    cfg = load_research_config()
    cats = categories()
    per_policy = {}
    for policy in ("ea", "fixed"):
        cols = ["symbol", "timeframe", "strategy_id", "concept_group", "entry_ts", f"{policy}_exit_ts",
                f"{policy}_net_r", "fixed_cost_r"]
        per_policy[policy] = load_trades(cols, f"{policy}_exit_ts", "dev", cats=cats)
        logger.info("%s non-overlapping dev trades: %d", policy, len(per_policy[policy]))
    n_cells = per_policy["ea"].groupby(["strategy_id", "symbol", "timeframe"], observed=True).ngroups
    n_trials = n_cells + PRIOR_TRIALS
    gate = PromotionGate()
    man = ExperimentManifest("phase1_promotion", snapshot_hash(), "fe-v1+ml8", "engine60-v4.0.0-no-overrides", "none",
                             (cfg["development_start_utc"], cfg["holdout_start_utc"]), None, None, int(cfg["random_seed"]),
                             "FTMO_2STEP_USD", "FTMO-Demo NY_CLOSE", notes=f"n_trials={n_trials}")
    out = {"experiment_id": man.experiment_id, "n_trials": n_trials, "gate": gate.__dict__, "policies": {}}
    for policy in ("ea", "fixed"):
        out["policies"][policy] = evaluate(policy, per_policy[policy], n_trials, gate, int(cfg["random_seed"]),
                                           prefiltered=True)
        dec = pd.Series([r["decision"] for r in out["policies"][policy]["results"]]).value_counts().to_dict()
        logger.info("%s policy decisions: %s", policy, dec)
    out["old_method_top25_on_dev"] = old_method_check(per_policy["ea"], "ea_net_r")
    tl = TrialsLog()
    tl.log(man.experiment_id, [{"trial_key": f"{r['key']}|{p}", "strategy_id": r["key"].split("|")[0],
                                "timeframe": r["key"].split("|")[1], "period": "dev_oos",
                                "n_trades": int(r["metrics"]["oos_trades"]),
                                "net_expectancy_r": r["metrics"]["net_expectancy_r"],
                                "sharpe_per_trade": r["metrics"]["sharpe_per_trade"]}
                               for p, v in out["policies"].items() for r in v["results"]])
    man.save()
    with open(os.path.join("reports", "phase1_promotion_report.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2, default=float)
    print("Phase 1 report: reports/phase1_promotion_report.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
