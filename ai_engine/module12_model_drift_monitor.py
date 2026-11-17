"""AI Module 12: model and strategy drift monitor (Phase 4.2).

Monitors rolling Brier / log loss / ECE, rolling profit factor and net expectancy,
strategy drawdown, feature PSI (> 0.2 = flag), actual vs expected slippage, and
live vs shadow vs backtest divergence.

Predefined escalation: ``OK -> REDUCE_WEIGHT -> PAUSE -> DISABLE``. There is **no
automatic retrain-and-deploy**: a retrained model must pass the Phase 1 promotion gate.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional

import numpy as np

from ai_engine.module9_meta_labeling import expected_calibration_error

LEVELS = ("OK", "REDUCE_WEIGHT", "PAUSE", "DISABLE")


def psi(expected: np.ndarray, actual: np.ndarray, bins: int = 10) -> float:
    """Population Stability Index of ``actual`` against the ``expected`` (training) distribution."""
    e = np.asarray(expected, float)
    a = np.asarray(actual, float)
    e, a = e[~np.isnan(e)], a[~np.isnan(a)]
    if len(e) < bins or len(a) < bins:
        return float("nan")
    edges = np.unique(np.quantile(e, np.linspace(0, 1, bins + 1)))
    edges[0], edges[-1] = -np.inf, np.inf
    pe = np.histogram(e, edges)[0] / len(e)
    pa = np.histogram(a, edges)[0] / len(a)
    pe, pa = np.clip(pe, 1e-6, None), np.clip(pa, 1e-6, None)
    return float(np.sum((pa - pe) * np.log(pa / pe)))


@dataclass
class DriftThresholds:
    psi_flag: float = 0.20
    brier_worse_by: float = 0.02           # vs training-period Brier
    ece_max: float = 0.08
    pf_reduce: float = 1.0
    exp_r_pause: float = -0.10             # rolling net expectancy
    dd_r_pause: float = 12.0
    dd_r_disable: float = 20.0
    slippage_excess_pips: float = 0.5
    divergence_z: float = 3.0
    min_trades: int = 30


@dataclass
class DriftReport:
    level: str
    flags: List[str] = field(default_factory=list)
    metrics: Dict[str, float] = field(default_factory=dict)
    note: str = "No automatic retraining. Retrained models must pass the promotion gate."


def _escalate(cur: str, new: str) -> str:
    return new if LEVELS.index(new) > LEVELS.index(cur) else cur


def evaluate_drift(net_r: np.ndarray, th: DriftThresholds = DriftThresholds(), probs: Optional[np.ndarray] = None,
                   outcomes: Optional[np.ndarray] = None, train_brier: Optional[float] = None,
                   train_features: Optional[Dict[str, np.ndarray]] = None,
                   live_features: Optional[Dict[str, np.ndarray]] = None,
                   actual_slippage_pips: Optional[np.ndarray] = None, expected_slippage_pips: float = 0.0,
                   backtest_mean_r: Optional[float] = None) -> DriftReport:
    r = np.asarray(net_r, float)
    rep = DriftReport("OK")
    m = rep.metrics
    if len(r) < th.min_trades:
        rep.flags.append(f"only {len(r)} trades (< {th.min_trades}): monitoring only")
        return rep
    m["net_expectancy_r"] = float(r.mean())
    loss = -r[r < 0].sum()
    m["profit_factor"] = float(r[r > 0].sum() / loss) if loss > 0 else float("inf")
    eq = np.cumsum(r)
    m["max_dd_r"] = float(np.max(np.maximum.accumulate(np.r_[0.0, eq])[1:] - eq))
    if m["profit_factor"] < th.pf_reduce:
        rep.flags.append(f"PF {m['profit_factor']:.2f} < {th.pf_reduce}")
        rep.level = _escalate(rep.level, "REDUCE_WEIGHT")
    if m["net_expectancy_r"] < th.exp_r_pause:
        rep.flags.append(f"net expectancy {m['net_expectancy_r']:+.3f}R < {th.exp_r_pause}")
        rep.level = _escalate(rep.level, "PAUSE")
    if m["max_dd_r"] > th.dd_r_disable:
        rep.flags.append(f"drawdown {m['max_dd_r']:.1f}R > {th.dd_r_disable}")
        rep.level = _escalate(rep.level, "DISABLE")
    elif m["max_dd_r"] > th.dd_r_pause:
        rep.flags.append(f"drawdown {m['max_dd_r']:.1f}R > {th.dd_r_pause}")
        rep.level = _escalate(rep.level, "PAUSE")
    if probs is not None and outcomes is not None:
        p, y = np.asarray(probs, float), np.asarray(outcomes, float)
        m["brier"] = float(np.mean((p - y) ** 2))
        m["log_loss"] = float(-np.mean(y * np.log(np.clip(p, 1e-6, 1)) + (1 - y) * np.log(np.clip(1 - p, 1e-6, 1))))
        m["ece"] = expected_calibration_error(y, p)
        if train_brier is not None and m["brier"] > train_brier + th.brier_worse_by:
            rep.flags.append(f"Brier {m['brier']:.3f} worse than training {train_brier:.3f}")
            rep.level = _escalate(rep.level, "REDUCE_WEIGHT")
        if m["ece"] > th.ece_max:
            rep.flags.append(f"ECE {m['ece']:.3f} > {th.ece_max}")
            rep.level = _escalate(rep.level, "REDUCE_WEIGHT")
    if train_features and live_features:
        for k, v in live_features.items():
            if k in train_features:
                val = psi(train_features[k], v)
                m[f"psi_{k}"] = val
                if val > th.psi_flag:
                    rep.flags.append(f"PSI {k} = {val:.2f} > {th.psi_flag}")
                    rep.level = _escalate(rep.level, "REDUCE_WEIGHT")
    if actual_slippage_pips is not None and len(actual_slippage_pips):
        excess = float(np.nanmean(actual_slippage_pips) - expected_slippage_pips)
        m["slippage_excess_pips"] = excess
        if excess > th.slippage_excess_pips:
            rep.flags.append(f"slippage {excess:+.2f} pips above the cost model")
            rep.level = _escalate(rep.level, "REDUCE_WEIGHT")
    if backtest_mean_r is not None:
        se = r.std(ddof=1) / np.sqrt(len(r))
        z = (r.mean() - backtest_mean_r) / max(se, 1e-9)
        m["live_vs_backtest_z"] = float(z)
        if z < -th.divergence_z:
            rep.flags.append(f"live expectancy {z:.1f} SE below backtest")
            rep.level = _escalate(rep.level, "PAUSE")
    return rep
