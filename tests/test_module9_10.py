"""Phase 2.2 / 2.3: meta-labelling and regime transition."""
from __future__ import annotations

import numpy as np
import pandas as pd

from ai_engine.module10_regime_transition import (
    GMMForwardFilter, classify, regime_risk_multiplier, transition_features,
)
from ai_engine.module9_meta_labeling import BASE_FEATURES, MetaLabeler, build_xy, stable_features
from data_center.feature_engineer import FeatureEngineer


def _ledger(n=12000, seed=0):
    rng = np.random.default_rng(seed)
    adx = rng.uniform(10, 50, n)
    p_win = np.clip(0.25 + (adx - 10) / 40 * 0.35, 0, 1)       # higher ADX -> more winners
    win = rng.random(n) < p_win
    r = np.where(win, 2.2, -1.0) - 0.08
    ts = 1_500_000_000 + np.arange(n) * 3600
    d = pd.DataFrame({"entry_ts": ts, "ea_exit_ts": ts + 7200, "ea_net_r": r, "direction": rng.choice(["BUY", "SELL"], n),
                      "concept_group": rng.choice(["G1", "G5"], n), "entry_price": 1.1, "sl_distance_price": 0.002,
                      "rr_ratio": 3.0, "f_adx": adx})
    for f in BASE_FEATURES:
        if f not in d and f not in ("sl_atr", "is_buy"):
            d[f] = rng.normal(0, 1, n)
    d["f_atr_pct"] = np.abs(d["f_atr_pct"]) * 0.001 + 0.0005
    return build_xy(d)


def test_meta_labeler_takes_better_trades_and_is_calibrated() -> None:
    d = _ledger()
    ml = MetaLabeler("hgb", seed=1)
    folds = ml.walk_forward(d, BASE_FEATURES, n_splits=3)
    for f in folds:
        assert f.exp_r_taken > f.exp_r_all
        assert f.brier < f.brier_base and f.ece < 0.06
    assert "f_adx" in stable_features(folds)


def test_abstention_reasons() -> None:
    d = _ledger(6000, seed=2)
    ml = MetaLabeler("hgb", seed=1)
    ml.fit_ensemble(d, BASE_FEATURES)
    x_good = d[BASE_FEATURES].iloc[0].to_numpy(float).copy()
    x_good[BASE_FEATURES.index("f_adx")] = 48
    assert ml.decide(x_good)["decision"] == "TRADE"
    x_low = x_good.copy()
    x_low[BASE_FEATURES.index("f_adx")] = 11
    assert ml.decide(x_low)["decision"].startswith("NO_TRADE")
    x_ood = x_good.copy()
    x_ood[:6] = 1e6
    res = ml.decide(x_ood)
    assert res["decision"].startswith("NO_TRADE") and res["out_of_support"] >= 2


def _feat(n=3000, seed=4):
    rng = np.random.default_rng(seed)
    c = 1.1 * np.exp(np.cumsum(rng.normal(0, 0.0005, n)))
    o = np.r_[c[0], c[:-1]]
    raw = pd.DataFrame({"timestamp_utc": pd.date_range("2024-01-01", periods=n, freq="h", tz="UTC"), "open": o,
                        "high": np.maximum(o, c) + 0.0003, "low": np.minimum(o, c) - 0.0003, "close": c,
                        "tick_volume": rng.integers(50, 300, n)})
    return FeatureEngineer.compute_features(raw)


def test_regime_features_are_causal() -> None:
    f = _feat()
    full = classify(transition_features(f))
    part = classify(transition_features(f.iloc[:2000].copy()))
    a = full.iloc[:2000]
    assert (a["regime"].to_numpy() == part["regime"].to_numpy()).all()
    assert np.allclose(a["regime_confidence"].to_numpy(), part["regime_confidence"].to_numpy())
    assert set(full["regime"].unique()) <= {"TREND_STABLE", "TREND_EXHAUSTING", "RANGE", "BREAKOUT_FORMING", "HIGH_VOL_SHOCK"}


def test_regime_multiplier_policy_caps() -> None:
    assert regime_risk_multiplier("HIGH_VOL_SHOCK", 0.9, 0.9) == 0.5
    assert regime_risk_multiplier("TREND_STABLE", 0.9, 0.3) == 0.5        # unstable
    assert regime_risk_multiplier("TREND_STABLE", 0.9, 0.9) <= 1.25
    assert regime_risk_multiplier("RANGE", 0.9, 0.9) == 1.0


def test_gmm_forward_filter_is_causal() -> None:
    f = _feat()
    m = GMMForwardFilter(3, seed=0).fit(f["close"].iloc[:1500], f["atr_14"].iloc[:1500])
    a = m.filter(f["close"].iloc[1000:2500], f["atr_14"].iloc[1000:2500])
    b = m.filter(f["close"].iloc[1000:2000], f["atr_14"].iloc[1000:2000])
    assert np.allclose(a[:1000], b) and np.allclose(a.sum(axis=1), 1.0)


def test_robustness_same_rate_filter_uses_train_threshold() -> None:
    from research.module9_robustness import _top_by

    train = np.arange(100, dtype=float)
    test = np.array([0.0, 5.0, 50.0, 95.0, 99.0])
    assert _top_by(train, test, 0.05, high=True).tolist() == [False, False, False, True, True]
    assert _top_by(train, test, 0.05, high=False).tolist() == [True, False, False, False, False]
