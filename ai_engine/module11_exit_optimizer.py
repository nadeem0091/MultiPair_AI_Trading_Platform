"""AI Module 11: exit policy research (Phase 4.1).

Compares exit policies on the **same entries** against an unmodified baseline
(original SL, fixed 1:3 TP, 32-bar time exit). It answers whether the EA's +1R
break-even and +1.5R partial add value.

Policies (all conservative on same-bar ambiguity, like research.trade_simulator):
``FIXED_RR{r}``, ``BE_ONLY``, ``PARTIAL_ONLY``, ``EA_BE_PARTIAL``, ``TRAIL_{k}R``
(chandelier stop k R below the best excursion so far, checked from the next bar),
``TIME_{n}`` (baseline exits with a shorter time barrier).

Exit research should use data **separate** from entry selection: the runner uses
the later half of the development period only.
"""
from __future__ import annotations

from typing import Dict, Iterable

import numpy as np
import pandas as pd

from research.trade_simulator import NONE, Bars, _first

DEFAULT_POLICIES = ("FIXED_RR3", "FIXED_RR2", "FIXED_RR1.5", "BE_ONLY", "PARTIAL_ONLY", "EA_BE_PARTIAL",
                    "TRAIL_1.0R", "TRAIL_1.5R", "TIME_8", "TIME_16")


def _paths(bars: Bars, bar_idx: np.ndarray, direction: np.ndarray, sl_dist: np.ndarray, H: int):
    n = len(bars.ts)
    sign = np.where(np.asarray(direction) == "BUY", 1.0, -1.0)
    entry = np.minimum(bar_idx + 1, n - 1)
    fill = bars.open[entry]
    cols = np.minimum(entry[:, None] + np.arange(H)[None, :], n - 1)
    hi, lo, op, cl = bars.high[cols], bars.low[cols], bars.open[cols], bars.close[cols]
    D = sl_dist[:, None]
    fav = np.where(sign[:, None] > 0, hi - fill[:, None], fill[:, None] - lo) / D
    adv = np.where(sign[:, None] > 0, fill[:, None] - lo, hi - fill[:, None]) / D
    open_r = sign[:, None] * (op - fill[:, None]) / D
    close_r = sign[:, None] * (cl - fill[:, None]) / D
    return fav, adv, open_r, close_r


def _exit_at(t: np.ndarray, level: np.ndarray, open_r: np.ndarray, stop: bool) -> np.ndarray:
    rows = np.arange(len(t))
    tt = np.minimum(t, open_r.shape[1] - 1)
    o = open_r[rows, tt]
    if stop:
        return np.where((t > 0) & (t < NONE) & (o < level), o, level)
    return np.where((t > 0) & (t < NONE) & (o > level), o, level)


def policy_r(policy: str, fav, adv, open_r, close_r, be_r: np.ndarray) -> np.ndarray:
    H = fav.shape[1]
    one = np.ones(len(fav))
    j = np.arange(H)[None, :]
    if policy.startswith("TIME_"):
        h = int(policy.split("_")[1])
        return policy_r("FIXED_RR3", fav[:, :h], adv[:, :h], open_r[:, :h], close_r[:, :h], be_r)
    if policy.startswith("FIXED_RR"):
        rr = float(policy[8:])
        t_sl, t_tp = _first(adv >= 1.0), _first(fav >= rr)
        sl_first = (t_sl <= t_tp) & (t_sl < NONE)
        tp_first = (t_tp < t_sl)
        return np.where(sl_first, _exit_at(t_sl, -one, open_r, True),
                        np.where(tp_first, _exit_at(t_tp, rr * one, open_r, False), close_r[:, -1]))
    if policy.startswith("TRAIL_"):
        k = float(policy[6:-1])
        best_prev = np.maximum.accumulate(np.concatenate([np.zeros((len(fav), 1)), fav[:, :-1]], axis=1), axis=1)
        stop = np.maximum(-1.0, best_prev - k)                       # stop level in R, from the previous bar's best
        hit = _first(-adv <= stop)
        lvl = stop[np.arange(len(fav)), np.minimum(hit, H - 1)]
        return np.where(hit < NONE, _exit_at(hit, lvl, open_r, True), close_r[:, -1])
    t_sl, t_tp = _first(adv >= 1.0), _first(fav >= 3.0)
    t_trig, t_part = _first(fav >= 1.0), _first(fav >= 1.5)
    if policy in ("BE_ONLY", "EA_BE_PARTIAL"):
        after = j > np.where(t_trig < NONE, t_trig, H)[:, None]
        t_be = _first(after & (adv >= -be_r[:, None]))
        stopped = (t_sl < NONE) & (t_sl <= t_trig)                      # same bar as +1R -> stop
        took = (policy == "EA_BE_PARTIAL") & ~stopped & (t_part < NONE) & (t_part < t_be)
        rem_tp = ~stopped & (t_tp < t_be)                                # tie with BE -> BE
        rem = np.where(rem_tp, _exit_at(t_tp, 3.0 * one, open_r, False), np.where(t_be < NONE, be_r, close_r[:, -1]))
        return np.where(stopped, _exit_at(t_sl, -one, open_r, True),
                        np.where(took, 0.75, 0.0) + np.where(took, 0.5, 1.0) * rem)
    if policy == "PARTIAL_ONLY":
        stopped = (t_sl < NONE) & (t_sl <= t_part)                       # same bar as +1.5R -> stop
        took = ~stopped & (t_part < NONE)
        rem_tp = took & (t_tp < t_sl)
        rem_sl = took & ~rem_tp & (t_sl < NONE)
        rem = np.where(rem_tp, 3.0, np.where(rem_sl, _exit_at(t_sl, -one, open_r, True), close_r[:, -1]))
        return np.where(stopped, _exit_at(t_sl, -one, open_r, True), np.where(took, 0.75 + 0.5 * rem, close_r[:, -1]))
    raise ValueError(f"Unknown policy {policy}")


def compare_policies(bars: Bars, bar_idx: np.ndarray, direction: np.ndarray, sl_dist: np.ndarray, point: float,
                     cost_r: np.ndarray, policies: Iterable[str] = DEFAULT_POLICIES, H: int = 32) -> pd.DataFrame:
    """Net R per candidate for each policy (cost_r applied once per trade)."""
    fav, adv, open_r, close_r = _paths(bars, np.asarray(bar_idx), direction, np.asarray(sl_dist, float), H)
    be_r = 5.0 * point / np.asarray(sl_dist, float)
    return pd.DataFrame({p: policy_r(p, fav, adv, open_r, close_r, be_r) - cost_r for p in policies})


def summarise(policy_r_df: pd.DataFrame, baseline: str = "FIXED_RR3") -> Dict[str, Dict[str, float]]:
    from backtester.advanced_validation import block_bootstrap_ci

    out = {}
    for p in policy_r_df.columns:
        diff = policy_r_df[p] - policy_r_df[baseline]
        m, lo, hi = block_bootstrap_ci(diff.to_numpy(), np.mean, n_boot=500, alpha=0.1)
        out[p] = {"net_expectancy_r": float(policy_r_df[p].mean()), "vs_baseline_r": m, "vs_baseline_ci90": [lo, hi],
                  "win_rate": float((policy_r_df[p] > 0).mean())}
    return out
