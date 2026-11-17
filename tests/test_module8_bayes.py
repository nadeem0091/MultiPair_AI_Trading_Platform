"""Phase 2.1: Bayesian expectancy weighting."""
from __future__ import annotations

import numpy as np
import pandas as pd

from ai_engine.module8_bayesian_strategy_intelligence import (
    BayesConfig, fit_weights, legacy_tp_rate_weight, page_hinkley_alarm, recent_shift_alarm,
)

DAY = 86400
NOW = 2_000_000_000


def _cell(strategy, n, mean, sd=1.2, group="G1", seed=0, start_days=800, symbol="EURUSD"):
    rng = np.random.default_rng(seed)
    exit_ts = NOW - np.linspace(start_days, 1, n).astype(int) * DAY
    return pd.DataFrame({"strategy_id": strategy, "symbol": symbol, "timeframe": "H1", "concept_group": group,
                         "net_r": rng.normal(mean, sd, n), "exit_ts": exit_ts, "entry_ts": exit_ts - 3600})


def _family_noise(n_cells=20, n=200):
    return pd.concat([_cell(f"N{i}", n, -0.05, seed=i) for i in range(n_cells)], ignore_index=True)


def test_small_lucky_sample_is_shrunk_and_never_boosted_to_2_8x() -> None:
    lucky = pd.DataFrame({"strategy_id": "LUCKY", "symbol": "EURUSD", "timeframe": "H1", "concept_group": "G1",
                          "net_r": [2.9, 2.9, 2.9, 2.9, 2.9], "exit_ts": NOW - np.arange(1, 6) * DAY})
    assert legacy_tp_rate_weight(100.0, 14.66, 2.93, 5) == 2.8        # what the old rule did
    w = fit_weights(pd.concat([_family_noise(), lucky]), NOW).set_index("strategy_id")
    assert w.loc["LUCKY", "weight"] <= 1.5
    assert w.loc["LUCKY", "exp_r_mean"] < 1.0                          # pulled toward the (negative) family


def test_real_edge_gets_weight_and_noise_gets_zero() -> None:
    edge = _cell("EDGE", 600, 0.35, seed=99)
    w = fit_weights(pd.concat([_family_noise(), edge]), NOW).set_index("strategy_id")
    assert w.loc["EDGE", "exp_r_lb"] > 0 and w.loc["EDGE", "weight"] > 1.0
    assert not w.loc["EDGE", "deteriorating"]
    assert (w.drop(index="EDGE")["weight"] == 0).mean() > 0.9


def test_no_look_ahead() -> None:
    d = _family_noise(3, 50)
    future = _cell("N0", 50, 5.0, seed=7)
    future["exit_ts"] = NOW + np.arange(1, 51) * DAY                    # every exit after as_of
    a = fit_weights(d, NOW).set_index("strategy_id")
    b = fit_weights(pd.concat([d, future]), NOW).set_index("strategy_id")
    assert np.isclose(a.loc["N0", "exp_r_mean"], b.loc["N0", "exp_r_mean"])


def test_deterioration_flag_halves_weight() -> None:
    good = _cell("DECAY", 400, 0.4, seed=5)
    good.loc[good.index[-60:], "net_r"] = -1.0                          # last 60 trades all losers
    w = fit_weights(pd.concat([_family_noise(), good]), NOW, BayesConfig(half_life_days=5000)).set_index("strategy_id")
    assert bool(w.loc["DECAY", "deteriorating"])
    assert page_hinkley_alarm(np.full(30, -1.0), 0.3, 0.05, 8.0)
    assert not page_hinkley_alarm(np.full(30, 0.3), 0.3, 0.05, 8.0)
    rng = np.random.default_rng(1)
    false_alarms = np.mean([recent_shift_alarm(rng.normal(0.3, 1.2, 60), 0.3, 2.5) for _ in range(2000)])
    assert false_alarms < 0.02
