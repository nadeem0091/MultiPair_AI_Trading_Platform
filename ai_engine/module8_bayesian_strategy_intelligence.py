"""AI Module 8: Bayesian expectancy weighting (Phase 2.1).

Replaces the TP-hit-rate weights (``<38% muted, up to 2.8x``) with a weight derived
from the **conservative lower bound** of posterior net expectancy:

    E[R] = P(W) * AvgWin_R - (1 - P(W)) * AvgLoss_R        (net R already includes Cost_R)

* P(W) ~ Beta(a0 + w, b0 + l). The prior is the strategy-family (concept group) pool,
  worth ``prior_strength`` pseudo-trades, so a cell with few trades starts near its
  family average (hierarchical shrinkage).
* AvgWin / AvgLoss are shrunk toward the family means the same way.
* Trades are weighted by ``0.5 ** (age / half_life_days)`` (exponential decay).
* A shift test on the last 60 trades flags deterioration (recent mean below the posterior
  mean by more than ``shift_z`` standard errors, and below zero); flagged cells get half weight.
  A plain Page-Hinkley test fired on ~half of stable cells at R volatility ~1.2, so it is
  kept only as a helper.
* Weight = 0 when the lower bound <= 0, else ``1 + lb / lb_scale``, capped at ``max_weight``.

Only trades that **exited** before ``as_of`` are used, so weights never see the future.
The old 38% rule is kept as :func:`legacy_tp_rate_weight` for comparison only.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class BayesConfig:
    prior_strength: float = 30.0       # pseudo-trades of family prior
    half_life_days: float = 365.0
    lower_quantile: float = 0.10       # conservative bound = 10th percentile of posterior E[R]
    n_draws: int = 4000
    lb_scale: float = 0.20             # lb of +0.20R -> weight 2.0 before the cap
    max_weight: float = 1.50
    shift_window: int = 60             # recent trades checked for deterioration
    shift_z: float = 2.5               # one-sided z threshold (~0.6% false alarms)
    seed: int = 0


def page_hinkley_alarm(r: np.ndarray, mean_ref: float, delta: float, lam: float) -> bool:
    """True when the cumulative shortfall of ``r`` below ``mean_ref - delta`` exceeds ``lam``."""
    m, m_min = 0.0, 0.0
    for x in r:
        m += (mean_ref - x) - delta
        m_min = min(m_min, m)
        if m - m_min > lam:
            return True
    return False


def recent_shift_alarm(recent: np.ndarray, ref_mean: float, z: float) -> bool:
    """True when the recent mean is significantly below ``ref_mean`` and negative."""
    recent = np.asarray(recent, float)
    if len(recent) < 20:
        return False
    se = np.std(recent, ddof=1) / np.sqrt(len(recent))
    m = float(np.mean(recent))
    return m < 0 and (ref_mean - m) > z * max(se, 1e-9)


def _shrunk_mean(x: np.ndarray, w: np.ndarray, prior_mean: float, k: float) -> tuple:
    n_eff = w.sum()
    mean = (np.sum(w * x) + k * prior_mean) / (n_eff + k) if (n_eff + k) > 0 else prior_mean
    var = np.sum(w * (x - mean) ** 2) / max(n_eff, 1.0) if n_eff > 0 else 1.0
    se = np.sqrt(max(var, 1e-6) / (n_eff + k))
    return float(mean), float(se)


def fit_weights(trades: pd.DataFrame, as_of_ts: int, cfg: BayesConfig = BayesConfig(),
                cell_cols: tuple = ("strategy_id", "symbol", "timeframe"), group_col: str = "concept_group",
                r_col: str = "net_r", exit_col: str = "exit_ts") -> pd.DataFrame:
    """Posterior expectancy and weight per cell, using only trades with ``exit_ts < as_of_ts``."""
    t = trades[trades[exit_col] < as_of_ts].copy()
    if t.empty:
        return pd.DataFrame()
    age_days = (as_of_ts - t[exit_col].to_numpy()) / 86400.0
    t["_w"] = 0.5 ** (age_days / cfg.half_life_days)
    t["_win"] = t[r_col] > 0
    rng = np.random.default_rng(cfg.seed)

    fam: Dict[str, Dict[str, float]] = {}
    for g, d in t.groupby(group_col):
        w = d["_w"].to_numpy()
        win = d["_win"].to_numpy()
        r = d[r_col].to_numpy()
        fam[g] = {
            "p": float(np.sum(w * win) / np.sum(w)),
            "avg_win": float(np.sum(w[win] * r[win]) / max(np.sum(w[win]), 1e-9)) if win.any() else 1.0,
            "avg_loss": float(np.sum(w[~win] * -r[~win]) / max(np.sum(w[~win]), 1e-9)) if (~win).any() else 1.0,
        }

    rows = []
    k = cfg.prior_strength
    for key, d in t.groupby(list(cell_cols)):
        f = fam[d[group_col].iloc[0]]
        w = d["_w"].to_numpy()
        win = d["_win"].to_numpy()
        r = d[r_col].to_numpy()
        a = k * f["p"] + np.sum(w[win])
        b = k * (1 - f["p"]) + np.sum(w[~win])
        aw, aw_se = _shrunk_mean(r[win], w[win], f["avg_win"], k * f["p"])
        al, al_se = _shrunk_mean(-r[~win], w[~win], f["avg_loss"], k * (1 - f["p"]))
        p_draw = rng.beta(a, b, cfg.n_draws)
        aw_draw = np.maximum(rng.normal(aw, aw_se, cfg.n_draws), 0.0)
        al_draw = np.maximum(rng.normal(al, al_se, cfg.n_draws), 0.0)
        er = p_draw * aw_draw - (1 - p_draw) * al_draw
        lb = float(np.quantile(er, cfg.lower_quantile))
        order = np.argsort(d[exit_col].to_numpy())
        recent = r[order][-cfg.shift_window:]
        deteriorating = recent_shift_alarm(recent, float(np.mean(er)), cfg.shift_z)
        weight = 0.0 if lb <= 0 else min(cfg.max_weight, 1.0 + lb / cfg.lb_scale)
        if deteriorating:
            weight *= 0.5
        rows.append({**dict(zip(cell_cols, key if isinstance(key, tuple) else (key,))),
                     group_col: d[group_col].iloc[0], "n_trades": int(len(d)), "n_eff": float(w.sum()),
                     "p_win_mean": float(a / (a + b)), "avg_win_r": aw, "avg_loss_r": al,
                     "exp_r_mean": float(np.mean(er)), "exp_r_lb": lb, "deteriorating": bool(deteriorating),
                     "weight": float(weight)})
    return pd.DataFrame(rows)


def legacy_tp_rate_weight(win_rate_pct: float, pf: float, exp_r: float, total: int) -> float:
    """The pre-upgrade rule from strategy_manager (comparison only, flag ``module8_bayes_weights`` off)."""
    if total < 3:
        return 1.0
    if win_rate_pct >= 55.0 and pf >= 1.8:
        return round(min(2.8, 1.8 + win_rate_pct / 100.0), 2)
    if win_rate_pct >= 42.0 and pf >= 1.35:
        return round(min(2.2, 1.3 + win_rate_pct / 100.0), 2)
    if win_rate_pct >= 38.0 and exp_r > 0.0:
        return 1.15
    return 0.0


def walk_forward_weight_test(trades: pd.DataFrame, refit_every_days: int = 90, min_history_days: int = 365,
                             cfg: BayesConfig = BayesConfig(), r_col: str = "net_r",
                             entry_col: str = "entry_ts", exit_col: str = "exit_ts") -> Optional[pd.DataFrame]:
    """Out-of-sample comparison of weighting schemes.

    At each refit date, weights are fit on trades that exited before it and applied to trades
    entering in the next window. Returns per-trade OOS rows with the Bayes and legacy weights,
    so weighted expectancy can be compared on identical trades.
    """
    t0, t1 = trades[entry_col].min(), trades[entry_col].max()
    step = refit_every_days * 86400
    out = []
    cut = t0 + min_history_days * 86400
    while cut < t1:
        bw = fit_weights(trades, int(cut), cfg, r_col=r_col, exit_col=exit_col)
        hist = trades[trades[exit_col] < cut]
        if bw.empty:
            cut += step
            continue
        leg = hist.groupby(["strategy_id", "symbol", "timeframe"])[r_col].agg(
            n="size", wr=lambda x: (x > 0).mean() * 100, pf=lambda x: x[x > 0].sum() / max(-x[x < 0].sum(), 1e-9),
            er="mean").reset_index()
        leg["legacy_weight"] = [legacy_tp_rate_weight(a, b, c, d) for a, b, c, d in zip(leg.wr, leg.pf, leg.er, leg.n)]
        nxt = trades[(trades[entry_col] >= cut) & (trades[entry_col] < cut + step)]
        m = nxt.merge(bw[["strategy_id", "symbol", "timeframe", "weight"]], on=["strategy_id", "symbol", "timeframe"], how="left")
        m = m.merge(leg[["strategy_id", "symbol", "timeframe", "legacy_weight"]], on=["strategy_id", "symbol", "timeframe"], how="left")
        m["weight"] = m["weight"].fillna(0.0)          # unseen cell: no evidence -> no allocation
        m["legacy_weight"] = m["legacy_weight"].fillna(1.0)   # legacy default for unseen cells
        m["refit_ts"] = cut
        out.append(m)
        cut += step
    return pd.concat(out, ignore_index=True) if out else None
