"""Phase 0-C: the vectorised engine must reproduce engine_60 bar by bar."""
from __future__ import annotations

import json
import os

import numpy as np
import pandas as pd
import pytest

from data_center.feature_engineer import FeatureEngineer
from strategies.engine_60 import StrategyEngine60
from strategies.engine_60_vectorized import generate_candidates

GENOME = json.load(open("config/strategy_genomes.json", encoding="utf-8-sig"))
GENOME = {**GENOME, "per_symbol_overrides": {}}


def _synthetic(n: int = 3000, seed: int = 3) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    ts = pd.date_range("2024-01-01", periods=n, freq="15min", tz="UTC")
    ret = rng.standard_t(4, n) * 0.0004 + np.sin(np.arange(n) / 150) * 0.0002
    c = 1.1 * np.exp(np.cumsum(ret))
    o = np.concatenate([[c[0]], c[:-1]]) + rng.normal(0, 0.00005, n)
    h = np.maximum(o, c) + np.abs(rng.normal(0, 0.0004, n))
    lo = np.minimum(o, c) - np.abs(rng.normal(0, 0.0004, n))
    v = rng.integers(20, 400, n)
    return pd.DataFrame({"timestamp_utc": ts, "open": o, "high": h, "low": lo, "close": c, "tick_volume": v})


def _real(name: str) -> pd.DataFrame | None:
    p = os.path.join("database", "parquet", f"{name}.parquet")
    return pd.read_parquet(p) if os.path.exists(p) else None


def _compare(raw: pd.DataFrame, symbol: str, asset_class: str, tf: str, pip: float) -> int:
    feat = FeatureEngineer.compute_features(raw)
    vec = generate_candidates(feat, symbol, asset_class, tf, pip, GENOME)
    eng = StrategyEngine60(GENOME)
    n_checked = 0
    by_bar = {k: g for k, g in vec.groupby("bar_idx")}
    for i in range(150, len(feat)):
        sigs = eng.evaluate_bar_signals(feat, i, symbol, asset_class, tf, pip)
        g = by_bar.get(i)
        got = [] if g is None else list(zip(g.strategy_id, g.direction))
        assert got == [(s.strategy_id, s.direction) for s in sigs], f"bar {i}"
        if sigs:
            np.testing.assert_allclose(g.original_sl_price.to_numpy(), [s.original_sl_price for s in sigs], atol=2e-6)
            np.testing.assert_allclose(g.tp_price.to_numpy(), [s.tp_price for s in sigs], atol=2e-6)
            np.testing.assert_allclose(g.sl_distance_price.to_numpy(), [s.sl_distance_price for s in sigs], rtol=1e-9)
        n_checked += len(sigs)
    return n_checked


def test_matches_scalar_engine_on_synthetic() -> None:
    assert _compare(_synthetic(), "EURUSD", "FOREX_MAJOR", "M15", 0.0001) > 300


@pytest.mark.parametrize("name,cls,pip", [("EURUSD_M15", "FOREX_MAJOR", 0.0001), ("GBPJPY_H1", "FOREX_CROSS", 0.01),
                                          ("USDJPY_M15", "FOREX_MAJOR", 0.01)])
def test_matches_scalar_engine_on_real_data(name, cls, pip) -> None:
    raw = _real(name)
    if raw is None:
        pytest.skip("live parquet not present")
    sym, tf = name.split("_")
    assert _compare(raw, sym, cls, tf, pip) > 50
