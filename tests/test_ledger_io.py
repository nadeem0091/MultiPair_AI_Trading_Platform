"""ledger_io (per-series, categorical) must give exactly the trades of the old all-in-memory path."""
from __future__ import annotations

import numpy as np
import pandas as pd

from data_center.lake import write_partitions
from research import ledger_io
from research.run_phase1_validation import load_ledger, non_overlapping


def _fake_ledger(root: str) -> None:
    rng = np.random.default_rng(1)
    for sym in ("EURUSD", "GBPJPY"):
        for tf in ("M15", "H1"):
            n = 3000
            entry = np.sort(rng.integers(1_300_000_000, 1_700_000_000, n))
            df = pd.DataFrame({
                "symbol": sym, "timeframe": tf,
                "strategy_id": rng.choice(["S01", "S02", "S33"], n),
                "concept_group": "G1", "direction": rng.choice(["BUY", "SELL"], n),
                "entry_ts": entry, "fixed_exit_ts": entry + rng.integers(900, 90_000, n),
                "ea_exit_ts": entry + rng.integers(900, 90_000, n),
                "fixed_net_r": rng.normal(-0.1, 1, n), "ea_net_r": rng.normal(-0.1, 1, n),
                "fixed_gross_r": 0.0, "ea_gross_r": 0.0, "fixed_cost_r": 0.1,
                "period": np.where(entry > 1_650_000_000, "holdout", "dev"),
            })
            df["ts_utc"] = pd.to_datetime(df["entry_ts"], unit="s", utc=True)
            write_partitions(df, sym, tf, kind="ledger", root=root)


def test_load_trades_matches_old_non_overlapping(tmp_path) -> None:
    root = str(tmp_path)
    _fake_ledger(root)
    key = ["symbol", "timeframe", "strategy_id", "entry_ts"]
    for pol in ("ea", "fixed"):
        old = non_overlapping(load_ledger("dev", root=root), f"{pol}_exit_ts")
        new = ledger_io.load_trades(["symbol", "timeframe", "strategy_id", f"{pol}_net_r"], f"{pol}_exit_ts",
                                    "dev", root=root)
        a = old[key + [f"{pol}_net_r"]].sort_values(key).reset_index(drop=True)
        b = new[key + [f"{pol}_net_r"]].astype({c: str for c in ("symbol", "timeframe", "strategy_id")})
        b = b.sort_values(key).reset_index(drop=True)
        pd.testing.assert_frame_equal(a.astype({"entry_ts": np.int64}), b.astype({"entry_ts": np.int64}),
                                      check_dtype=False)
        assert isinstance(new["symbol"].dtype, pd.CategoricalDtype)


def test_sampling_and_caps(tmp_path) -> None:
    root = str(tmp_path)
    _fake_ledger(root)
    full = ledger_io.load_trades(["symbol", "timeframe"], "ea_exit_ts", root=root)
    half = ledger_io.load_trades(["symbol", "timeframe"], "ea_exit_ts", root=root, sample_rate=0.5, seed=3)
    assert 0.4 < len(half) / len(full) < 0.6
    capped = ledger_io.load_trades(["symbol", "timeframe"], "ea_exit_ts", root=root, per_series_cap=100)
    assert capped.groupby(["symbol", "timeframe"], observed=True).size().max() == 100
    assert ledger_io.count_trades(root=root) == len(full)
