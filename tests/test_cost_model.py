"""Phase 0-B cost model tests."""
from __future__ import annotations

from datetime import datetime, timezone

import numpy as np
import pandas as pd
import pytest

from backtester.cost_model import load_cost_profile, quote_to_usd_rate, rollover_counts, trade_cost_r
from core.symbol_registry import SymbolSpec


def _ep(*a: int) -> int:
    return int(datetime(*a, tzinfo=timezone.utc).timestamp())


EURUSD = SymbolSpec("EURUSD", "EURUSD", "FOREX_MAJOR", "EUR", "USD", "USD", "EUR", 5, 1e-5, 1e-4, 100000.0,
                    1e-5, 1.0, 0.01, 50.0, 0.01, 0, 0, -8.8, 0.38, 1, 3, 0, "2026-11-17")


@pytest.mark.parametrize("entry,exit_,nights", [
    ((2026, 11, 16, 10), (2026, 11, 16, 20), 0),      # Mon intraday
    ((2026, 11, 16, 10), (2026, 11, 17, 10), 1),      # Mon -> Tue: one rollover (Mon 17:00 NY = 22:00 UTC)
    ((2026, 11, 18, 10), (2026, 11, 19, 10), 3),      # Wed -> Thu: triple swap
    ((2026, 11, 16, 10), (2026, 11, 20, 10), 6),      # Mon -> Fri: 1+1+3+1
    ((2026, 7, 15, 20), (2026, 7, 15, 22), 3),        # US DST: Wed rollover at 21:00 UTC crossed
    ((2026, 7, 15, 21, 30), (2026, 7, 15, 23), 0),    # after that rollover: none
])
def test_rollover_counts(entry, exit_, nights) -> None:
    assert rollover_counts(np.array([_ep(*entry)]), np.array([_ep(*exit_)]))[0] == nights


def test_cost_r_components_ftmo() -> None:
    prof = load_cost_profile("FTMO_2STEP_USD")
    assert prof.commission_per_lot_rt_usd == 5.0
    out = trade_cost_r(EURUSD, prof, np.array([_ep(2026, 11, 16, 10)]), np.array([_ep(2026, 11, 16, 12)]),
                       np.array(["BUY"]), np.array([0.0020]), np.array([10]), np.array([True]), np.array([1.0]))
    r = out.iloc[0]
    assert r.spread_r == pytest.approx(0.0001 / 0.002)
    assert r.commission_r == pytest.approx(5.0 / 200.0)
    assert r.slippage_r == pytest.approx(0.4 * 1e-4 / 0.002)
    assert r.swap_r == 0 and r.cost_r == pytest.approx(0.05 + 0.025 + 0.02)


def test_zero_spread_fallback_rollover_widening_and_swap() -> None:
    prof = load_cost_profile("FTMO_2STEP_USD")
    out = trade_cost_r(EURUSD, prof, np.array([_ep(2026, 11, 16, 21, 15)]), np.array([_ep(2026, 11, 17, 9)]),
                       np.array(["BUY"]), np.array([0.0020]), np.array([0]), np.array([False]), np.array([1.0]))
    r = out.iloc[0]
    assert r.spread_r == pytest.approx(0.8 * 1e-4 * 3.0 / 0.002)    # fallback 0.8 pip x rollover 3
    assert r.nights == 1
    assert r.swap_r == pytest.approx(-8.8 * 1e-5 * 100000 / (0.002 * 100000))  # long pays swap


def test_quote_to_usd_uses_only_closed_bars() -> None:
    idx = pd.date_range("2026-11-16 08:00", periods=4, freq="h", tz="UTC")
    h1 = {"USDJPY": pd.Series([150.0, 151.0, 152.0, 153.0], index=idx)}
    ts = pd.Series(pd.to_datetime(["2026-11-16 09:30", "2026-11-16 10:00"], utc=True))
    rates = quote_to_usd_rate("JPY", ts, h1)
    # 09:30: last closed bar is 08:00 (closes 09:00) -> 150; 10:00: bar 09:00 just closed -> 151
    assert rates == pytest.approx([1 / 150.0, 1 / 151.0])
