"""Background engines, EA guard (GUARD / COPY) and the EA tester."""
from __future__ import annotations

import json
import os
import time
from types import SimpleNamespace

import pytest

from execution import ea_guard, engine
from execution import ea_tester


# ---------------------------------------------------------------- engine

class FakeBridge:
    def __init__(self, d) -> None:
        self.bridge_dir = str(d)
        self.execution_mode = "SHADOW_VALIDATION_ONLY"
        self.heartbeats, self.published = [], []

    def send_heartbeat(self, ai_status="x"):
        self.heartbeats.append((ai_status, self.execution_mode))

    def publish_validated_signal(self, **kw):
        self.published.append(kw)
        return {"published": True, "signal_id": "S" + str(len(self.published))}

    def read_ea_heartbeat(self):
        return {"ea_epoch": int(time.time()), "login": 1}


@pytest.fixture()
def cwd(tmp_path, monkeypatch):
    for d in ("config", "logs", "database", "reports"):
        (tmp_path / d).mkdir()
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_engine_heartbeat_mode_commands_and_copy_queue(cwd, monkeypatch) -> None:
    from execution import autopilot
    autopilot.AutopilotState(enabled=False, execution_mode="LIMITED_DEMO_AUTO_EXECUTION").save()
    b = FakeBridge(cwd)
    e = engine.Engine("acct1", bridge=b)
    cycles = []
    monkeypatch.setattr(autopilot, "run_cycle", lambda br, st: cycles.append(st) or autopilot.CycleResult("x", "OK"))
    e.tick(now=1000.0)
    assert b.heartbeats and b.heartbeats[-1][1] == "LIMITED_DEMO_AUTO_EXECUTION"
    assert not cycles                                          # autopilot off -> no cycle
    engine.send_command(str(cwd), run_now=True)
    engine.queue_copy(str(cwd), {"symbol": "EURUSD", "direction": "BUY", "lots": 0.1})
    e.tick(now=1001.0)
    e.cycle_thread.join(5)
    assert len(cycles) == 1 and b.published[0]["symbol"] == "EURUSD"
    assert not os.path.exists(engine.COPY_QUEUE)               # drained
    st = json.load(open(engine.STATUS_FILE))
    assert st["profile"] == "acct1"
    engine.send_command(str(cwd), stop=True)
    e.tick(now=1010.0)
    assert e.stop


def test_engine_pause_and_unpause(cwd, monkeypatch) -> None:
    from execution import autopilot
    autopilot.AutopilotState(enabled=True).save()
    e = engine.Engine("acct1", bridge=FakeBridge(cwd))
    monkeypatch.setattr(autopilot, "run_cycle", lambda br, st: autopilot.CycleResult("x", "OK"))
    engine.send_command(str(cwd), pause_until=time.time() + 600)
    e.tick(now=time.time())
    assert e.cycle_thread is None
    engine.send_command(str(cwd), pause_until=0, run_now=True)
    e.tick(now=time.time())
    assert e.cycle_thread is not None


def test_single_instance_pid(cwd) -> None:
    assert engine.claim_pid()
    json.dump({"pid": os.getpid()}, open(engine.PID_FILE, "w"))
    assert engine.claim_pid()                                  # our own pid is fine
    json.dump({"pid": 999_999_9}, open(engine.PID_FILE, "w"))
    assert engine.claim_pid()                                  # dead pid is taken over


# ---------------------------------------------------------------- guard decisions

POS = {"ticket": 7, "symbol": "EURUSD", "magic": 906001, "volume": 1.0, "direction": "BUY",
       "price_open": 1.1000, "sl": 1.0980, "tp": 1.1060}
SRC = ea_guard.source_defaults("My EA")


def test_evaluate_reasons() -> None:
    ok = {"equity": 10000.0, "max_risk_pct": 1.0, "risk_usd": 50.0}
    assert ea_guard.evaluate(POS, SRC, ok)[0] == "ALLOW"
    assert ea_guard.evaluate(POS, SRC, {**ok, "news_reason": "NEWS USD NFP"}) == ("CLOSE", ["NEWS USD NFP"], 0.0)
    assert ea_guard.evaluate(POS, SRC, {**ok, "ea_verdict": "LOSING"})[0] == "CLOSE"
    assert ea_guard.evaluate(POS, {**SRC, "block_losing_ea": False}, {**ok, "ea_verdict": "LOSING"})[0] == "ALLOW"
    assert ea_guard.evaluate(POS, SRC, {**ok, "circuit": "STOP_NEW_ENTRIES"})[0] == "CLOSE"
    assert ea_guard.evaluate(dict(POS, sl=0.0), {**SRC, "close_without_sl": True}, ok)[0] == "CLOSE"


def test_evaluate_reduces_oversized_risk() -> None:
    # 1 lot risks $300 = 3% of 10k; max 1% -> keep 0.33 lots
    act, reasons, vol = ea_guard.evaluate(POS, SRC, {"equity": 10000.0, "max_risk_pct": 1.0, "risk_usd": 300.0,
                                                     "volume_step": 0.01, "volume_min": 0.01})
    assert act == "REDUCE" and vol == pytest.approx(0.33)


def test_copy_signal_maps_symbol_and_sizes() -> None:
    specs = [{"broker_symbol": "EURUSD", "tick_size": 1e-5, "tick_value": 1.0, "volume_min": 0.01,
              "volume_max": 50, "volume_step": 0.01}]
    sig = ea_guard.copy_signal(dict(POS, symbol="EURUSDm"), SRC, specs, 100000.0)
    assert sig["symbol"] == "EURUSD" and sig["lots"] == pytest.approx(2.5)     # 0.5% of 100k / $200 per lot
    assert ea_guard.copy_signal(dict(POS, sl=0.0), SRC, specs, 100000.0) is None
    assert ea_guard.copy_signal(dict(POS, symbol="XAUUSD"), SRC, specs, 100000.0) is None


class FakeMT5:
    TRADE_ACTION_DEAL, ORDER_TYPE_BUY, ORDER_TYPE_SELL = 1, 0, 1
    ORDER_FILLING_FOK, ORDER_FILLING_IOC, ORDER_FILLING_RETURN, TRADE_RETCODE_DONE = 0, 1, 2, 10009

    def __init__(self) -> None:
        self.positions, self.orders = [], []

    def positions_get(self):
        return self.positions

    def symbol_info_tick(self, s):
        return SimpleNamespace(bid=1.1, ask=1.1001, time=int(time.time()) + 7200)

    def symbol_info(self, s):
        return SimpleNamespace(volume_step=0.01, volume_min=0.01)

    def order_calc_profit(self, t, s, v, a, b):
        return -200.0 * v

    def order_send(self, req):
        self.orders.append(req)
        return SimpleNamespace(retcode=10009, comment="done")


def test_guard_closes_new_rejected_trade_only(cwd, monkeypatch) -> None:
    ea_guard.save_filter({"sources": {"906001": {**SRC, "mode": "GUARD"}}})
    mt5 = FakeMT5()
    old = SimpleNamespace(ticket=1, symbol="EURUSD", magic=906001, volume=1.0, type=0, price_open=1.1, sl=1.098, tp=0.0)
    mt5.positions = [old]
    g = ea_guard.Guard(mt5)
    g.ctx_cache = {"login": 5, "equity": 10000.0, "balance": 10000.0, "max_risk_pct": 1.0, "circuit": "OK",
                   "kill_switch": False, "verdicts": {(5, 906001): "LOSING"}, "avoid": []}
    g.ctx_time = time.time()
    monkeypatch.setattr("execution.news_filter.news_block_reason", lambda s, now_utc=None: None)
    assert g.step() == 0                                         # existing positions are never touched
    new = SimpleNamespace(ticket=2, symbol="EURUSD", magic=906001, volume=1.0, type=0, price_open=1.1, sl=1.098, tp=0.0)
    other = SimpleNamespace(ticket=3, symbol="EURUSD", magic=111, volume=1.0, type=0, price_open=1.1, sl=1.098, tp=0.0)
    mt5.positions = [old, new, other]
    assert g.step() == 1
    assert mt5.orders[0]["position"] == 2 and mt5.orders[0]["type"] == FakeMT5.ORDER_TYPE_SELL
    assert g.step() == 0                                         # each trade evaluated once
    log = [json.loads(x) for x in open(ea_guard.LOG_FILE, encoding="utf-8")]
    assert log[-1]["decision"] == "CLOSE" and "EA_VERDICT_LOSING" in log[-1]["reasons"]


# ---------------------------------------------------------------- EA tester

def test_tester_ini_and_report_parser(tmp_path) -> None:
    ini = ea_tester.tester_ini("MyEAs\\Trend.ex5", "EURUSD", "H1", "2024.01.01", "2026.04.30", 10000, "MyEAs_reports\\r")
    assert "Expert=MyEAs\\Trend.ex5" in ini and "ShutdownTerminal=1" in ini and "Model=1" in ini
    html = ("<table><tr><td>Total Net Profit:</td><td><b>1 234.56</b></td><td>Gross Profit:</td><td><b>5 000.00</b></td></tr>"
            "<tr><td>Profit Factor:</td><td><b>1.33</b></td><td>Total Trades:</td><td><b>412</b></td></tr>"
            "<tr><td>Equity Drawdown Maximal:</td><td><b>812.00 (7.10%)</b></td></tr></table>")
    p = tmp_path / "r.htm"
    p.write_bytes(html.encode("utf-16"))
    m = ea_tester.parse_report(str(p))
    assert m["total_net_profit_num"] == pytest.approx(1234.56) and m["profit_factor_num"] == pytest.approx(1.33)
    assert m["total_trades_num"] == 412 and m["equity_dd_max"].startswith("812.00")


def test_supervisor_guard_needed(tmp_path) -> None:
    from ui.supervisor import guard_needed
    (tmp_path / "config").mkdir()
    assert not guard_needed(str(tmp_path))
    ea_guard.save_filter({"sources": {"1": {"mode": "OFF"}}}, str(tmp_path / "config" / "ea_filter.json"))
    assert not guard_needed(str(tmp_path))
    ea_guard.save_filter({"sources": {"1": {"mode": "COPY"}}}, str(tmp_path / "config" / "ea_filter.json"))
    assert guard_needed(str(tmp_path))
