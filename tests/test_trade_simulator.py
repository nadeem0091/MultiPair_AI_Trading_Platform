"""Phase 0-C/1.2: execution-realistic outcome simulation."""
from __future__ import annotations

import numpy as np
import pytest

from research.trade_simulator import Bars, simulate

PT = 1e-5
D = 0.0010  # 10-pip stop


def _bars(path_hlc, start=1.1000, tf=900):
    """Signal bar 0 then the given (open, high, low, close) bars; padding bars stay flat at the last close."""
    rows = [(start, start, start, start)] + list(path_hlc)
    last = rows[-1][3]
    rows += [(last, last + 1e-5, last - 1e-5, last)] * 40
    a = np.array(rows, dtype=float)
    ts = 1_700_000_000 + np.arange(len(a)) * tf
    return Bars(ts, a[:, 0], a[:, 1], a[:, 2], a[:, 3], tf)


def _run(bars, direction="BUY", rr=3.0, m1=None, H=32):
    return simulate(bars, np.array([0]), np.array([direction]), np.array([D]), np.array([rr]), PT, H, m1).iloc[0]


def test_clean_take_profit_long() -> None:
    r = _run(_bars([(1.1, 1.1005, 1.0998, 1.1004), (1.1004, 1.1031, 1.1003, 1.1030)]))
    assert r.fixed_exit == "TP" and r.fixed_gross_r == pytest.approx(3.0)
    assert r.ea_exit == "TP" and r.ea_partial and r.ea_gross_r == pytest.approx(0.75 + 1.5)


def test_stop_loss_and_gap_through_stop() -> None:
    r = _run(_bars([(1.1, 1.1002, 1.0989, 1.0990)]))
    assert r.fixed_exit == "SL" and r.fixed_gross_r == pytest.approx(-1.0)
    g = _run(_bars([(1.1, 1.1002, 1.0995, 1.0996), (1.0970, 1.0975, 1.0965, 1.0970)]))   # opens 30 pips lower
    assert g.fixed_exit == "SL" and g.fixed_gross_r == pytest.approx(-3.0)


def test_same_bar_tie_is_stop_without_m1_and_m1_can_resolve() -> None:
    b = _bars([(1.1, 1.1035, 1.0985, 1.1000)])                                          # both levels in one bar
    assert _run(b).fixed_exit == "SL"
    t0 = int(b.ts[1])
    m1_ts = t0 + np.arange(15) * 60
    hi = np.full(15, 1.1001)
    lo = np.full(15, 1.0999)
    hi[3] = 1.1035                                                                       # TP minute 3
    lo[9] = 1.0985                                                                       # SL minute 9
    m1 = Bars(m1_ts, np.full(15, 1.1), hi, lo, np.full(15, 1.1), 60)
    r = _run(b, m1=m1)
    assert r.same_bar_tie and r.tie_resolved_tp and r.fixed_exit == "TP"


def test_ea_break_even_protects_where_fixed_loses() -> None:
    r = _run(_bars([(1.1, 1.1012, 1.0999, 1.1011), (1.1011, 1.1011, 1.0985, 1.0986)]))   # +1.2R then crash
    assert r.fixed_exit == "SL" and r.fixed_gross_r == pytest.approx(-1.0)
    assert r.ea_exit == "BE" and r.ea_gross_r == pytest.approx(5 * PT / D)


def test_ea_stop_in_trigger_bar_is_conservative() -> None:
    r = _run(_bars([(1.1, 1.1012, 1.0988, 1.0995)]))                                     # +1.2R and -1.2R same bar
    assert r.ea_exit == "SL" and r.ea_gross_r == pytest.approx(-1.0)


def test_time_exit_when_nothing_is_touched() -> None:
    r = _run(_bars([(1.1, 1.1003, 1.0997, 1.1002)]), H=5)
    assert r.fixed_exit == "TIME" and r.ea_exit == "TIME"
    assert r.fixed_gross_r == pytest.approx(r.ea_gross_r) and abs(r.fixed_gross_r) < 0.5


def test_short_side_mirror() -> None:
    r = _run(_bars([(1.1, 1.1001, 1.0969, 1.0970)]), direction="SELL")
    assert r.fixed_exit == "TP" and r.fixed_gross_r == pytest.approx(3.0)


def test_incomplete_window_flagged() -> None:
    b = _bars([(1.1, 1.1001, 1.0999, 1.1)])
    res = simulate(b, np.array([len(b.ts) - 3]), np.array(["BUY"]), np.array([D]), np.array([3.0]), PT, 32)
    assert not res.complete.iloc[0]
