"""Phase 4.1 / 4.2: exit optimizer consistency and drift monitor rules."""
from __future__ import annotations

import numpy as np
import pytest

from ai_engine.module11_exit_optimizer import DEFAULT_POLICIES, compare_policies, summarise
from ai_engine.module12_model_drift_monitor import DriftThresholds, evaluate_drift, psi
from research.trade_simulator import Bars, simulate


def _random_bars(n=6000, seed=11):
    rng = np.random.default_rng(seed)
    c = 1.1 * np.exp(np.cumsum(rng.standard_t(4, n) * 0.0006))
    o = np.r_[c[0], c[:-1]] + rng.normal(0, 0.0001, n)
    h = np.maximum(o, c) + np.abs(rng.normal(0, 0.0005, n))
    lo = np.minimum(o, c) - np.abs(rng.normal(0, 0.0005, n))
    return Bars(1_600_000_000 + np.arange(n) * 3600, o, h, lo, c, 3600)


def test_policies_match_trade_simulator_exactly() -> None:
    b = _random_bars()
    rng = np.random.default_rng(3)
    idx = np.sort(rng.choice(np.arange(10, 5900), 1500, replace=False))
    d = rng.choice(["BUY", "SELL"], 1500)
    sl = rng.uniform(0.001, 0.004, 1500)
    sim = simulate(b, idx, d, sl, np.full(1500, 3.0), 1e-5, 32, m1=None)
    pol = compare_policies(b, idx, d, sl, 1e-5, np.zeros(1500))
    np.testing.assert_allclose(pol["EA_BE_PARTIAL"], sim["ea_gross_r"], atol=1e-12)
    np.testing.assert_allclose(pol["FIXED_RR3"], sim["fixed_gross_r"], atol=1e-12)
    assert set(DEFAULT_POLICIES) == set(pol.columns)
    assert pol["TRAIL_1.0R"].min() >= -1.0 - 10                       # gaps can exceed -1 but are bounded
    s = summarise(pol)
    assert s["FIXED_RR3"]["vs_baseline_r"] == 0.0


def test_partial_only_and_be_only_basic_paths() -> None:
    #           fill  +1.6R       then back to -1R
    rows = [(1.1, 1.1, 1.1, 1.1), (1.1, 1.1016, 1.0999, 1.1015), (1.1015, 1.1015, 1.0985, 1.0986)]
    rows += [(1.0986, 1.0987, 1.0985, 1.0986)] * 40
    a = np.array(rows)
    b = Bars(np.arange(len(a)) * 900, a[:, 0], a[:, 1], a[:, 2], a[:, 3], 900)
    pol = compare_policies(b, np.array([0]), np.array(["BUY"]), np.array([0.001]), 1e-5, np.zeros(1))
    assert pol["PARTIAL_ONLY"].iloc[0] == pytest.approx(0.75 - 0.5)      # half at +1.5R, half stopped at -1R
    assert pol["BE_ONLY"].iloc[0] == pytest.approx(0.05)                 # BE at +5 points
    assert pol["FIXED_RR3"].iloc[0] == pytest.approx(-1.0)


def test_psi_and_escalation_levels() -> None:
    rng = np.random.default_rng(0)
    train = rng.normal(0, 1, 5000)
    assert psi(train, rng.normal(0, 1, 2000)) < 0.05
    assert psi(train, rng.normal(1.0, 1, 2000)) > 0.2
    good = evaluate_drift(rng.normal(0.2, 1, 200))
    assert good.level == "OK"
    bad = evaluate_drift(rng.normal(-0.3, 1, 200))
    assert bad.level in ("PAUSE", "DISABLE") and "No automatic retraining" in bad.note
    drift = evaluate_drift(rng.normal(0.2, 1, 200), train_features={"adx": train}, live_features={"adx": train[:200] + 2})
    assert drift.level == "REDUCE_WEIGHT" and any("PSI" in f for f in drift.flags)
    few = evaluate_drift(np.full(10, -1.0), DriftThresholds(min_trades=30))
    assert few.level == "OK" and "monitoring only" in few.flags[0]
    div = evaluate_drift(rng.normal(-0.05, 1, 400), backtest_mean_r=0.3)
    assert div.level in ("PAUSE", "DISABLE") and any("below backtest" in f for f in div.flags)
