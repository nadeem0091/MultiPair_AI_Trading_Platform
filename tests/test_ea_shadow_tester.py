"""Uploaded-EA backtests: report deals -> trades -> per-strategy shadow verdicts -> store / guard."""
from __future__ import annotations

import json

import pandas as pd
import pytest

from execution import ea_shadow_tester as t


def _row(*cells):
    return "<tr>" + "".join(f"<td>{c}</td>" for c in cells) + "</tr>"


HTML = ("<table><tr><td>Deals</td></tr>"
        + _row("Time", "Deal", "Symbol", "Type", "Direction", "Volume", "Price", "Order", "Commission", "Swap",
               "Profit", "Balance", "Comment")
        + _row("2026.01.01 00:00:00", "1", "", "balance", "", "", "", "", "0.00", "0.00", "10 000.00", "10 000.00", "")
        + _row("2026.01.02 10:00:00", "2", "XAUUSD", "buy", "in", "0.10", "2000.00", "2", "-0.50", "0.00", "0.00",
               "9 999.50", "V01_Wyckoff_JAC_M15")
        + _row("2026.01.02 10:05:00", "3", "XAUUSD", "sell", "in", "0.20", "2001.00", "3", "-1.00", "0.00", "0.00",
               "9 998.50", "V07_Upthrust_H1")
        + _row("2026.01.02 12:00:00", "4", "XAUUSD", "sell", "out", "0.10", "2010.00", "4", "-0.50", "0.00",
               "100.00", "10 098.00", "tp 2010.00")
        + _row("2026.01.02 13:00:00", "5", "XAUUSD", "buy", "out", "0.20", "2006.00", "5", "-1.00", "-0.20",
               "-100.00", "9 996.80", "sl 2006.00")
        + "</table>")


def test_report_deals_and_fifo_trades() -> None:
    deals = t.report_deals(HTML)
    assert [d["deal"] for d in deals] == ["1", "2", "3", "4", "5"]
    tr = t.deals_to_trades(deals)
    assert list(tr["strategy"]) == ["V01_Wyckoff_JAC", "V07_Upthrust"]
    assert list(tr["direction"]) == ["BUY", "SELL"]
    assert tr["net"].tolist() == pytest.approx([99.0, -102.2])     # profit + swap + both commissions


def test_strategy_names_and_magic_map(tmp_path) -> None:
    assert t.strategy_of("V02_3Bar_VolAccel_M15") == "V02_3Bar_VolAccel"
    assert t.strategy_of("") == "EA"
    src = tmp_path / "x.mq5"
    src.write_text('input ulong InpV01_Magic = 906001;\nvoid f(){ Go(s, InpV01_Magic, "V01_Wyckoff_JAC_" + tf); }')
    assert t.magic_map(str(src)) == {"V01_Wyckoff_JAC": 906001}


def test_summary_store_and_guard_verdicts(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(t, "_root", lambda: str(tmp_path))
    rows = [{"symbol": "EURUSD", "direction": "BUY", "strategy": "S1", "open_time": i * 3600,
             "close_time": i * 3600 + 1800, "volume": 0.1, "open_price": 1.0, "close_price": 1.0,
             "net": -20.0 if i % 4 else 5.0, "comment": "S1"} for i in range(40)]
    trades = pd.DataFrame(rows)
    s = t.summarize(trades, 10000.0)
    assert s["strategies"]["S1"]["trades"] == 40 and s["strategies"]["S1"]["verdict"] == "LOSING"
    assert t.shadow_status("LOSING") == "BLOCK" and t.shadow_status("EDGE") == "SHADOW_PASS"
    assert t.store_trades(trades, 123, "Srv", "MyEA", 10000.0, "r1", {"S1": 906001}) == 40
    t.store_trades(trades, 123, "Srv", "MyEA", 10000.0, "r2", {"S1": 906001})   # re-test replaces
    pos, acc = t.backtest_positions()
    assert len(pos) == 40 and set(pos["login"]) == {-123} and set(pos["magic"]) == {906001}
    assert acc["balance"].iloc[0] == 10000.0
    t._save_report({"ea": "MyEA", "utc": "x", "accounts": {"exness": {"login": 123, "strategies": {
        "S1": {"magic": 906001, "verdict": "LOSING"}}}}})
    assert t.backtest_verdicts() == {(123, 906001): "LOSING"}
    assert json.load(open(tmp_path / "reports" / "ea_backtests.json"))["eas"]["MyEA"]["accounts"]


def test_watch_retests_new_and_changed_files(tmp_path, monkeypatch) -> None:
    f = tmp_path / "my.mq5"
    f.write_text("v1")
    monkeypatch.setattr(t, "watched_files", lambda root=None: [str(f)])
    (tmp_path / "config").mkdir()
    assert t.changed_files(str(tmp_path)) == [str(f)]
    t.mark_tested(str(f), "ok", str(tmp_path))
    assert t.changed_files(str(tmp_path)) == []
    f.write_text("v2")                                            # you updated the EA
    assert t.changed_files(str(tmp_path)) == [str(f)]
    t.mark_tested(str(f), "ok", str(tmp_path))
    t.forget(str(f), str(tmp_path))                               # 'Re-test' button
    assert t.changed_files(str(tmp_path)) == [str(f)]
