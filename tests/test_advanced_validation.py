"""Phase 1.1: validation statistics behave as the theory says on synthetic data."""
from __future__ import annotations

import numpy as np

from backtester.advanced_validation import (
    PromotionGate, block_bootstrap_ci, cpcv_paths, cpcv_splits, deflated_sharpe_ratio, monte_carlo_breach,
    pbo_cscv, probabilistic_sharpe_ratio, promotion_decision, purged_walk_forward_splits, sharpe_per_trade,
)

RNG = np.random.default_rng(42)


def _times(n: int, hold: int = 10):
    e = np.sort(RNG.choice(np.arange(n * 3), n, replace=False)).astype(float)
    return e, e + hold


def test_purged_walk_forward_has_no_label_overlap() -> None:
    e, x = _times(1000)
    for tr, te in purged_walk_forward_splits(e, x, n_splits=5):
        assert x[tr].max() < e[te].min()


def test_cpcv_counts_and_purge() -> None:
    e, x = _times(1200)
    splits = cpcv_splits(e, x, n_groups=6, k_test=2)
    assert len(splits) == 15 and cpcv_paths(6, 2) == 5
    for tr, te, _ in splits:
        assert len(np.intersect1d(tr, te)) == 0
        # no train label window overlaps any test label window
        for t in te[::50]:
            assert not np.any((x[tr] >= e[t]) & (e[tr] <= x[t]))


def test_dsr_deflates_best_of_many_noise_trials() -> None:
    trials = RNG.normal(0, 1, size=(300, 400))          # 300 zero-edge strategies, 400 trades each
    srs = np.array([sharpe_per_trade(t) for t in trials])
    best = trials[np.argmax(srs)]
    assert probabilistic_sharpe_ratio(best) > 0.95     # looks great on its own...
    assert deflated_sharpe_ratio(best, 300, srs.var()) < 0.95   # ...but not after deflation
    edge = RNG.normal(0.35, 1.0, 400)
    assert deflated_sharpe_ratio(edge, 300, srs.var()) > 0.95


def test_pbo_noise_high_real_edge_low() -> None:
    noise = RNG.normal(0, 1, size=(600, 40))
    assert 0.25 < pbo_cscv(noise, n_blocks=10)["pbo"] < 0.75
    real = noise.copy()
    real[:, 7] += 0.5
    assert pbo_cscv(real, n_blocks=10)["pbo"] < 0.1


def test_bootstrap_ci_and_breach_probability() -> None:
    m, lo, hi = block_bootstrap_ci(RNG.normal(0.3, 1, 500), np.mean, alpha=0.1)
    assert lo < m < hi and lo > 0
    days = np.repeat(np.arange(50), 4)
    losing = np.full(200, -1.0)                         # 4 x -1R per day at 1.5% risk = -6%/day
    res = monte_carlo_breach(days, losing, 1.5, 5.0, 10.0, horizons=(20,), n_sims=200)
    assert res["20d"]["p_daily_breach"] == 1.0
    safe = monte_carlo_breach(days, np.full(200, 0.1), 0.5, 5.0, 10.0, horizons=(20,), n_sims=200)
    assert safe["20d"]["p_any_breach"] == 0.0


def test_promotion_gate_rejects_noise_and_passes_strong_edge() -> None:
    gate = PromotionGate()
    noise = promotion_decision("noise", RNG.normal(0, 1, 300), 3000, 0.004, 0.5, 0.02, gate)
    assert noise.decision == "REJECT" and noise.reasons
    strong = promotion_decision("edge", RNG.normal(0.4, 1, 600), 3000, 0.004, 0.05, 0.01, gate)
    assert strong.decision == "PASS", strong.reasons
    few = promotion_decision("few", RNG.normal(0.6, 1, 60), 3000, 0.004, 0.05, 0.01, gate)
    assert few.decision in ("WATCH", "REJECT") and any("OOS trades" in r for r in few.reasons)
