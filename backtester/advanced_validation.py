"""Research reliability toolkit (Phase 1.1).

References: Bailey & Lopez de Prado (2012, 2014) for PSR / DSR; Bailey, Borwein,
Lopez de Prado & Zhu (2015) for PBO via CSCV; Lopez de Prado (2018) for purged
and embargoed CV and CPCV.

All Sharpe ratios here are **per trade** (mean R / std R); ``T`` is the number of trades.
"""
from __future__ import annotations

import itertools
from dataclasses import asdict, dataclass, field
from typing import Callable, Dict, Iterator, List, Optional, Sequence, Tuple

import numpy as np
from scipy import stats

EULER_GAMMA = 0.5772156649015329


# --------------------------------------------------------------------- CV splits
def purged_walk_forward_splits(entry_ts: np.ndarray, exit_ts: np.ndarray, n_splits: int = 5,
                               min_train_frac: float = 0.3) -> Iterator[Tuple[np.ndarray, np.ndarray]]:
    """Expanding-window walk-forward with purging.

    Train samples whose label window [entry, exit] reaches into the test window are dropped.
    Train always precedes test here, so no embargo is needed (CPCV below uses one).
    """
    order = np.argsort(entry_ts, kind="mergesort")
    e, x = np.asarray(entry_ts)[order], np.asarray(exit_ts)[order]
    n = len(e)
    edges = np.linspace(int(n * min_train_frac), n, n_splits + 1).astype(int)
    for k in range(n_splits):
        a, b = edges[k], edges[k + 1]
        if b <= a:
            continue
        train = np.arange(0, a)
        train = train[x[train] < e[a]]
        yield order[train], order[np.arange(a, b)]


def cpcv_splits(entry_ts: np.ndarray, exit_ts: np.ndarray, n_groups: int = 6, k_test: int = 2,
                embargo_frac: float = 0.01) -> List[Tuple[np.ndarray, np.ndarray, Tuple[int, ...]]]:
    """Combinatorial purged CV: every combination of ``k_test`` of ``n_groups`` time groups is a test set.

    Gives C(N, k) splits and k*C(N, k)/N backtest paths. Train excludes samples overlapping any test
    group (purge) and samples starting within the embargo after a test group.
    """
    order = np.argsort(entry_ts, kind="mergesort")
    e, x = np.asarray(entry_ts)[order], np.asarray(exit_ts)[order]
    n = len(e)
    bounds = np.linspace(0, n, n_groups + 1).astype(int)
    emb = embargo_frac * (e[-1] - e[0]) if n else 0
    out = []
    for combo in itertools.combinations(range(n_groups), k_test):
        test_mask = np.zeros(n, bool)
        train_mask = np.ones(n, bool)
        for g in combo:
            a, b = bounds[g], bounds[g + 1]
            test_mask[a:b] = True
            g0, g1 = e[a], x[a:b].max()
            overlap = (x >= g0) & (e <= g1)
            embargo = (e > g1) & (e <= g1 + emb)
            train_mask &= ~(overlap | embargo)
        train_mask &= ~test_mask
        out.append((order[np.nonzero(train_mask)[0]], order[np.nonzero(test_mask)[0]], combo))
    return out


def cpcv_paths(n_groups: int, k_test: int) -> int:
    from math import comb
    return k_test * comb(n_groups, k_test) // n_groups


# --------------------------------------------------------------------- Sharpe statistics
def sharpe_per_trade(r: np.ndarray) -> float:
    r = np.asarray(r, float)
    if len(r) < 2 or np.std(r, ddof=1) == 0:
        return 0.0
    return float(np.mean(r) / np.std(r, ddof=1))


def probabilistic_sharpe_ratio(r: np.ndarray, sr_benchmark: float = 0.0) -> float:
    """P(true SR > benchmark) accounting for sample length, skew and kurtosis."""
    r = np.asarray(r, float)
    T = len(r)
    if T < 3:
        return float("nan")
    sr = sharpe_per_trade(r)
    sk = float(stats.skew(r))
    ku = float(stats.kurtosis(r, fisher=False))
    denom = np.sqrt(max(1e-12, 1.0 - sk * sr + (ku - 1.0) / 4.0 * sr * sr))
    return float(stats.norm.cdf((sr - sr_benchmark) * np.sqrt(T - 1) / denom))


def expected_max_sharpe(n_trials: int, var_sr: float) -> float:
    """Expected maximum SR of ``n_trials`` independent zero-skill trials (the DSR benchmark SR0)."""
    if n_trials <= 1:
        return 0.0
    z1 = stats.norm.ppf(1.0 - 1.0 / n_trials)
    z2 = stats.norm.ppf(1.0 - 1.0 / (n_trials * np.e))
    return float(np.sqrt(max(var_sr, 0.0)) * ((1.0 - EULER_GAMMA) * z1 + EULER_GAMMA * z2))


def deflated_sharpe_ratio(r: np.ndarray, n_trials: int, var_sr_trials: float) -> float:
    """PSR against the expected maximum SR of ``n_trials`` (selection-bias corrected)."""
    return probabilistic_sharpe_ratio(r, expected_max_sharpe(n_trials, var_sr_trials))


# --------------------------------------------------------------------- PBO
def pbo_cscv(perf: np.ndarray, n_blocks: int = 10, metric: Callable[[np.ndarray], float] | None = None) -> Dict[str, float]:
    """Probability of Backtest Overfitting.

    ``perf`` is a (T time units x N configurations) matrix of returns. Rows are cut into
    ``n_blocks`` blocks; for every half/half combination the in-sample best configuration's
    out-of-sample relative rank is recorded. PBO = share of combinations where that rank is
    below the median (logit <= 0).
    """
    perf = np.asarray(perf, float)
    T, N = perf.shape
    if N < 2 or T < n_blocks * 2:
        return {"pbo": float("nan"), "n_combinations": 0}
    metric = metric or (lambda x: np.mean(x, axis=0) / (np.std(x, axis=0, ddof=1) + 1e-12))
    blocks = np.array_split(np.arange(T), n_blocks)
    logits = []
    for combo in itertools.combinations(range(n_blocks), n_blocks // 2):
        is_idx = np.concatenate([blocks[i] for i in combo])
        oos_idx = np.concatenate([blocks[i] for i in range(n_blocks) if i not in combo])
        is_m, oos_m = metric(perf[is_idx]), metric(perf[oos_idx])
        best = int(np.nanargmax(is_m))
        rank = (stats.rankdata(oos_m)[best]) / (N + 1.0)
        logits.append(np.log(rank / (1.0 - rank)))
    logits = np.array(logits)
    return {"pbo": float(np.mean(logits <= 0)), "n_combinations": int(len(logits)),
            "median_logit": float(np.median(logits))}


# --------------------------------------------------------------------- bootstrap
def block_bootstrap_ci(x: np.ndarray, stat: Callable[[np.ndarray], float], n_boot: int = 2000,
                       block: Optional[int] = None, alpha: float = 0.10, seed: int = 0) -> Tuple[float, float, float]:
    """Moving-block bootstrap CI (keeps serial dependence of time-ordered trades). Returns (point, lo, hi)."""
    x = np.asarray(x, float)
    n = len(x)
    if n < 5:
        return float(stat(x)) if n else float("nan"), float("nan"), float("nan")
    block = block or max(1, int(round(np.sqrt(n))))
    rng = np.random.default_rng(seed)
    n_blocks = int(np.ceil(n / block))
    starts = rng.integers(0, n - block + 1, size=(n_boot, n_blocks))
    idx = (starts[:, :, None] + np.arange(block)[None, None, :]).reshape(n_boot, -1)[:, :n]
    vals = np.array([stat(x[i]) for i in idx])
    return float(stat(x)), float(np.nanquantile(vals, alpha / 2)), float(np.nanquantile(vals, 1 - alpha / 2))


def profit_factor(r: np.ndarray) -> float:
    r = np.asarray(r, float)
    loss = -r[r < 0].sum()
    return float(r[r > 0].sum() / loss) if loss > 0 else float("inf")


def max_drawdown_r(r: np.ndarray) -> float:
    eq = np.cumsum(np.asarray(r, float))
    peak = np.maximum.accumulate(np.concatenate([[0.0], eq]))[1:]
    return float(np.max(peak - eq)) if len(eq) else 0.0


# --------------------------------------------------------------------- Monte Carlo breach
def monte_carlo_breach(day_index: np.ndarray, r: np.ndarray, risk_per_trade_pct: float, daily_limit_pct: float,
                       overall_limit_pct: float, horizons: Sequence[int] = (20, 30, 60), n_sims: int = 5000,
                       seed: int = 0) -> Dict[str, Dict[str, float]]:
    """Probability of breaching daily / overall loss limits by bootstrapping whole trading days.

    Each simulated day re-uses one historical day's trade sequence (keeps intraday clustering).
    Daily loss uses the worst *intraday* closed-trade path; floating P/L is not modelled, so
    the result is a lower bound on the real breach probability.
    """
    rng = np.random.default_rng(seed)
    day_index = np.asarray(day_index)
    r = np.asarray(r, float) * risk_per_trade_pct
    days = [r[day_index == d] for d in np.unique(day_index)]
    if not days:
        return {}
    day_worst = np.array([np.min(np.concatenate([[0.0], np.cumsum(d)])) for d in days])
    day_total = np.array([d.sum() for d in days])
    out = {}
    hmax = max(horizons)
    picks = rng.integers(0, len(days), size=(n_sims, hmax))
    tot, worst = day_total[picks], day_worst[picks]
    eq_start = np.concatenate([np.zeros((n_sims, 1)), np.cumsum(tot, axis=1)[:, :-1]], axis=1)
    intraday_low = eq_start + worst
    for h in horizons:
        daily_breach = (worst[:, :h] <= -daily_limit_pct).any(axis=1)
        overall_breach = (intraday_low[:, :h] <= -overall_limit_pct).any(axis=1)
        out[f"{h}d"] = {"p_daily_breach": float(daily_breach.mean()),
                        "p_overall_breach": float(overall_breach.mean()),
                        "p_any_breach": float((daily_breach | overall_breach).mean()),
                        "median_return_pct": float(np.median(np.sum(tot[:, :h], axis=1)))}
    return out


# --------------------------------------------------------------------- promotion gate
@dataclass
class PromotionGate:
    min_oos_trades: int = 100
    ci_level: float = 0.90
    min_dsr: float = 0.95
    max_pbo: float = 0.30
    max_p_breach_30d: float = 0.05


@dataclass
class PromotionResult:
    key: str
    decision: str
    reasons: List[str] = field(default_factory=list)
    metrics: Dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> Dict:
        return asdict(self)


def promotion_decision(key: str, oos_r: np.ndarray, n_trials: int, var_sr_trials: float, pbo: float,
                       p_breach_30d: Optional[float], gate: PromotionGate = PromotionGate(),
                       seed: int = 0) -> PromotionResult:
    """PASS only if every gate holds; WATCH if expectancy and its CI are positive but another gate fails; else REJECT."""
    r = np.asarray(oos_r, float)
    mean, lo, hi = block_bootstrap_ci(r, np.mean, alpha=1 - gate.ci_level, seed=seed) if len(r) else (float("nan"),) * 3
    dsr = deflated_sharpe_ratio(r, n_trials, var_sr_trials) if len(r) > 2 else float("nan")
    m = {"oos_trades": float(len(r)), "net_expectancy_r": mean, "ci_lo": lo, "ci_hi": hi,
         "sharpe_per_trade": sharpe_per_trade(r), "psr0": probabilistic_sharpe_ratio(r) if len(r) > 2 else float("nan"),
         "dsr": dsr, "pbo": pbo, "profit_factor": profit_factor(r) if len(r) else float("nan"),
         "max_dd_r": max_drawdown_r(r), "p_breach_30d": float("nan") if p_breach_30d is None else p_breach_30d}
    reasons = []
    if len(r) < gate.min_oos_trades:
        reasons.append(f"OOS trades {len(r)} < {gate.min_oos_trades}")
    if not (mean > 0):
        reasons.append(f"OOS net expectancy {mean:+.3f}R <= 0")
    if not (lo > 0):
        reasons.append(f"{int(gate.ci_level * 100)}% CI lower bound {lo:+.3f}R <= 0")
    if not (dsr > gate.min_dsr):
        reasons.append(f"DSR {dsr:.3f} <= {gate.min_dsr} (n_trials={n_trials})")
    if not (pbo < gate.max_pbo):
        reasons.append(f"PBO {pbo:.2f} >= {gate.max_pbo}")
    if p_breach_30d is not None and not (p_breach_30d < gate.max_p_breach_30d):
        reasons.append(f"P(breach 30d) {p_breach_30d:.1%} >= {gate.max_p_breach_30d:.0%}")
    if not reasons:
        decision = "PASS"
    elif mean > 0 and lo > 0:
        decision = "WATCH"
    else:
        decision = "REJECT"
    return PromotionResult(key, decision, reasons, m)
