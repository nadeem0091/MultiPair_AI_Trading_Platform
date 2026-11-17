"""Phase 3.1-3.3: floor-aware sizing, account policies, ES and stress checks."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from risk_engine.portfolio_expected_shortfall import (
    Position, check_trade, cluster_risk, currency_exposures, currency_returns_from_pairs, expected_shortfall,
    incremental_es,
)
from risk_engine.position_sizer import AccountState, circuit_breaker, compute_floors, list_policies, load_policy, size_position

FTMO = load_policy("ftmo_2step_challenge")
RETAIL = load_policy("retail_small")


def test_policies_load_and_inherit_official_rules() -> None:
    assert {"ftmo_2step_challenge", "ftmo_funded_standard", "retail_small"} <= set(list_policies())
    assert FTMO["official"]["daily_loss_pct_of_initial"] == 5.0 and FTMO["official"]["max_loss_type"] == "static"
    assert load_policy("ftmo_funded_standard")["news_restriction"] == "block_2min_before_after"
    assert "official" not in RETAIL


def test_ftmo_floors_match_published_example() -> None:
    # ftmo.com: day-2 balance 102,000 on 100k -> daily limit 97,000 (5%); max loss static 90,000
    f = compute_floors(AccountState(102000, 102000, 102000, 100000), FTMO)
    assert f.official_daily == 97000 and f.official_overall == 90000
    assert f.internal_daily == pytest.approx(102000 - 3800) and f.internal_overall == 92000


def test_sizes_from_equity_and_rounds_down() -> None:
    st = AccountState(equity=101000, balance=101000, day_start_balance=101000, initial_capital=100000)
    d = size_position(st, FTMO, 0.0020, 100000, 1.0, 0.01, 50, 0.01)
    assert d.approved and d.lots == pytest.approx(2.52)          # 0.5% of 101k = 505 USD / 200 USD per lot = 2.525 -> 2.52
    assert d.risk_usd <= 505


def test_min_lot_rejected_never_forced_small_account() -> None:
    st = AccountState(100, 100, 100, 100)
    d = size_position(st, RETAIL, 0.0040, 100000, 1.0, 0.01, 50, 0.01)   # 40-pip SL: 0.01 lot = $4 = 4% > 1% budget
    assert not d.approved and d.reason.startswith("MIN_LOT_EXCEEDS_RISK")
    ok = size_position(st, RETAIL, 0.0010, 100000, 1.0, 0.01, 50, 0.01)  # 10-pip SL: 0.01 lot = $1 = 1%
    assert ok.approved and ok.lots == 0.01


def test_today_scenario_is_halted() -> None:
    # 2026-11-16: day start 104,200, equity 99,506 -> internal daily allowance (3,800) fully used
    st = AccountState(99506, 99506, 104200.27, 100000)
    d = size_position(st, FTMO, 0.0020, 100000, 1.0, 0.01, 50, 0.01)
    assert not d.approved and d.reason in ("AT_OR_BELOW_FLOOR",) or "HALT" in d.reason
    assert circuit_breaker(st, FTMO) == "FLATTEN"


def test_deleveraging_and_kelly_ceiling() -> None:
    st = AccountState(97000, 97000, 99500, 100000)                 # 2,500 of 3,800 daily used (66%) -> half risk
    d = size_position(st, FTMO, 0.0020, 100000, 1.0, 0.01, 50, 0.01)
    assert d.approved and d.multipliers["drawdown"] == 0.5
    noedge = size_position(AccountState(100000, 100000, 100000, 100000), FTMO, 0.002, 100000, 1.0, 0.01, 50, 0.01,
                           p_win=0.2, payoff_ratio=2.0)
    assert not noedge.approved and "KELLY" in noedge.reason


def _pos(sym, d, lots=1.0, price=1.1, q2u=1.0, risk=200.0):
    return Position(sym, sym[:3], sym[3:], d, lots, 100000, price, q2u, risk)


def test_factor_exposures_and_usd_cluster_cap() -> None:
    book = [_pos("EURUSD", "BUY"), _pos("GBPUSD", "BUY", price=1.3)]
    e = currency_exposures(book)
    assert e["EUR"] == pytest.approx(110000) and e["USD"] == pytest.approx(-240000)
    assert cluster_risk(book)["USD-"] == 400
    chk = check_trade(book, _pos("AUDUSD", "BUY", price=0.65), 3000, 8000, 200, 2.0)
    assert not chk.approved and any("CLUSTER_USD-" in r for r in chk.reasons)    # third USD-short leg
    hedge = check_trade(book, _pos("USDJPY", "BUY", price=150, q2u=1 / 150), 3000, 8000, 200, 2.0)
    assert not any("USD-" in r for r in hedge.reasons)


def test_stress_rejects_when_room_is_small() -> None:
    chk = check_trade([_pos("EURUSD", "BUY")], _pos("USDJPY", "SELL", price=150, q2u=1 / 150), 250, 8000, 200, 3.0)
    assert not chk.approved and any(r.startswith("STRESS_") for r in chk.reasons)


def test_es_and_incremental_es_hedge_reduces_risk() -> None:
    rng = np.random.default_rng(0)
    idx = pd.date_range("2020-01-01", periods=1500, freq="D")
    z = rng.normal(0, 0.006, 1500)
    closes = {"EURUSD": pd.Series(1.1 * np.exp(np.cumsum(z)), idx),
              "GBPUSD": pd.Series(1.3 * np.exp(np.cumsum(0.9 * z + rng.normal(0, 0.002, 1500))), idx)}
    R = currency_returns_from_pairs(closes)
    pnl = rng.normal(0, 1, 100000)
    assert expected_shortfall(pnl, 0.975) == pytest.approx(2.34, abs=0.05)
    book = [_pos("EURUSD", "BUY")]
    same = incremental_es(book, _pos("GBPUSD", "BUY", price=1.3), R)
    hedge = incremental_es(book, _pos("GBPUSD", "SELL", price=1.3), R)
    assert same["incremental_es"] > 0 > hedge["incremental_es"]
