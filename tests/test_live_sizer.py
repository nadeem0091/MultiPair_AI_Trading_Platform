"""Live sizer on the publish path: fresh equity, today's loss, open risk, circuit breaker (audit R-1..R-3)."""
from __future__ import annotations

import json
import os
import shutil
from datetime import datetime, timezone

import pytest

from execution import live_sizer

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture()
def env(tmp_path, monkeypatch):
    shutil.copytree(os.path.join(REPO, "config", "account_policies"), tmp_path / "config" / "account_policies")
    (tmp_path / "config" / "settings.json").write_text('{"environment": {}}')
    (tmp_path / "reports").mkdir()
    spec = {"broker_symbol": "EURUSD", "tick_size": 1e-5, "tick_value": 1.0, "volume_min": 0.01,
            "volume_max": 50.0, "volume_step": 0.01}
    (tmp_path / "reports" / "phase2_broker_audit.json").write_text(json.dumps({"eligible_forex_symbols": [spec]}))
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _data(equity=100_000.0, balance=100_000.0, closed_today=0.0, open_risk=0.0, n_ai=0):
    return {"account": {"server": "FTMO-Demo", "balance": balance, "equity": equity},
            "risk": {"closed_pnl_today": closed_today, "open_risk_usd": open_risk, "open_positions_all": n_ai,
                     "open_positions_ai": n_ai, "positions_without_sl": 0}}


SIG = {"symbol": "EURUSD", "direction": "BUY", "entry_price": 1.10000, "stop_loss": 1.09800, "take_profit": 1.10600,
       "lots": 9.99, "risk_percent": 0.5}


def test_prague_midnight() -> None:
    assert live_sizer.prague_midnight_utc(datetime(2026, 11, 17, 8, 0, tzinfo=timezone.utc)) == \
        datetime(2026, 11, 16, 23, 0, tzinfo=timezone.utc)          # CET = UTC+1 in November


def test_sizes_from_live_equity_not_signal_lots(env) -> None:
    out, notes, cb = live_sizer.size_signals([SIG], _data())
    assert cb == "OK" and len(out) == 1
    assert out[0]["lots"] == pytest.approx(2.5)        # 0.5% of 100k / (200 pips-ticks * $1) = 2.5 lots


def test_open_risk_and_count_accumulate_within_cycle(env) -> None:
    sigs = [dict(SIG, symbol="EURUSD")] * 6
    out, notes, _ = live_sizer.size_signals(sigs, _data(open_risk=1000.0, n_ai=1))
    # max_open_risk 2% = $2000; $1000 already open -> two $500 trades fit, then the budget is gone
    assert len(out) == 2 and any("NO_RISK_BUDGET" in n or "MAX_POSITIONS" in n for n in notes)


def test_circuit_breaker_blocks_after_daily_loss(env) -> None:
    # internal daily stop 3.8% of 100k = $3800; 75% used -> STOP_NEW_ENTRIES threshold is 70%
    out, notes, cb = live_sizer.size_signals([SIG], _data(equity=97_100.0, balance=97_100.0, closed_today=-2_900.0))
    assert cb == "STOP_NEW_ENTRIES" and out == []
    out, notes, cb = live_sizer.size_signals([SIG], _data(equity=96_500.0, balance=96_500.0, closed_today=-3_500.0))
    assert cb == "FLATTEN"


def test_negative_kelly_rejects(env) -> None:
    out, notes, _ = live_sizer.size_signals([SIG], _data(), p_wins=[0.20])   # 20% win at 1:3 -> negative edge
    assert out == [] and "NEGATIVE_KELLY" in notes[0]


def test_news_filter_blocks_both_currencies_within_window() -> None:
    from execution.news_filter import blocking_event, parse_events
    raw = [{"title": "Non-Farm Employment Change", "country": "USD", "date": "2026-11-06T08:30:00-05:00", "impact": "High"},
           {"title": "German Ifo", "country": "EUR", "date": "2026-11-06T04:00:00-05:00", "impact": "Medium"}]
    ev = parse_events(raw)
    assert len(ev) == 1 and ev[0]["utc_epoch"] == int(datetime(2026, 11, 6, 13, 30, tzinfo=timezone.utc).timestamp())
    t = ev[0]["utc_epoch"]
    assert blocking_event("EURUSD", t + 60, ev, 2) is not None
    assert blocking_event("USDJPYm", t - 120, ev, 2) is not None
    assert blocking_event("EURGBP", t, ev, 2) is None
    assert blocking_event("EURUSD", t + 181, ev, 2) is None
