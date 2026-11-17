"""Phase 1.3: position aggregation and shadow signal logging."""
from __future__ import annotations

from collections import namedtuple

import numpy as np
import pytest

from ai_engine.position_aggregator import aggregate_positions
from execution.shadow_log import ShadowSignalLog, resolve_counterfactuals
from research.trade_simulator import Bars

Deal = namedtuple("Deal", "position_id entry type symbol volume price profit commission swap fee time magic")


def _risk(symbol, direction, vol, entry, sl):
    return abs(entry - sl) * vol * 100000.0


def test_partial_plus_breakeven_is_one_win() -> None:
    deals = [
        Deal(1, 0, 0, "EURUSD", 1.0, 1.1000, 0.0, -2.5, 0, 0, 100, 960001),
        Deal(1, 1, 1, "EURUSD", 0.5, 1.1015, 75.0, -1.25, 0, 0, 200, 960001),   # partial +1.5R on half
        Deal(1, 1, 1, "EURUSD", 0.5, 1.10005, 0.25, -1.25, 0, 0, 300, 960001),  # BE exit with commission
        Deal(2, 0, 1, "GBPUSD", 1.0, 1.3000, 0.0, -2.5, 0, 0, 150, 960002),      # still open: excluded
    ]
    trades = aggregate_positions(deals, {1: 1.0990, 2: 1.3010}, _risk)
    assert len(trades) == 1
    t = trades[0]
    assert t.n_exit_deals == 2 and t.outcome == "WIN"
    assert t.net_r == pytest.approx((75.0 + 0.25 - 5.0) / 100.0)


def test_breakeven_band_and_unknown_risk() -> None:
    deals = [Deal(3, 0, 0, "EURUSD", 1.0, 1.1, 0, -2.5, 0, 0, 1, 960001),
             Deal(3, 1, 1, "EURUSD", 1.0, 1.1, 0.5, -2.5, 0, 0, 2, 960001),
             Deal(4, 0, 0, "EURUSD", 1.0, 1.1, 0, 0, 0, 0, 1, 960001),
             Deal(4, 1, 1, "EURUSD", 1.0, 1.1, 30, 0, 0, 0, 2, 960001)]
    tr = {t.position_id: t for t in aggregate_positions(deals, {3: 1.099}, _risk)}
    assert tr[3].outcome == "BREAKEVEN"
    assert tr[4].outcome == "UNKNOWN_RISK" and tr[4].net_r is None


def test_shadow_log_records_rejections_and_resolves(tmp_path) -> None:
    log = ShadowSignalLog(str(tmp_path / "s.sqlite"))
    ts = 1_700_000_000 + np.arange(60) * 900
    c = np.full(60, 1.1)
    c[2:] = 1.1035                                    # rallies after the signal bar
    bars = Bars(ts, np.r_[1.1, 1.1, c[2:]], c + 0.0001, np.r_[1.0999, 1.0999, c[2:] - 0.0001], c, 900)
    bar_time = "2023-11-14T22:13:20+00:00"            # = ts[0]
    log.log("run1", "EURUSD", "M15", bar_time, "S01", "BUY", 1.1, 1.099, 1.103, {"consensus": "PASS", "risk": "REJECT"},
            "REJECTED", "MAX_CONCURRENT")
    log.log("run1", "EURUSD", "M15", bar_time, "S02", "BUY", 1.1, 1.099, 1.103, {"consensus": "PASS"}, "AUTHORIZED")
    assert resolve_counterfactuals(log, "EURUSD", "M15", bars, 1e-5, cost_r=0.1) == 2
    s = log.summary()
    assert s["REJECTED"]["resolved"] == 1 and s["REJECTED"]["avg_cf_net_r"] > 0   # the rejected one would have won
