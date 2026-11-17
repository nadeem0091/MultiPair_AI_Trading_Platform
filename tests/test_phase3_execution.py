"""Phase 3.4 / 3.5: adapter retries and timeouts, health, reconciliation, execution quality, kill switch."""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from types import SimpleNamespace as NS

import pytest

from execution import kill_switch
from execution.mt5_adapter import (
    ExecutionQuality, MT5Adapter, MT5ConnectionError, MT5OrderRejected, MT5Timeout, health_check, reconcile,
)


class FakeMT5:
    def __init__(self, retcodes=(10009,), connected=True, trade_allowed=True, init_ok=True, hang=False):
        self.retcodes, self.calls = list(retcodes), 0
        self._connected, self._trade, self._init, self._hang = connected, trade_allowed, init_ok, hang

    def initialize(self, path=None):
        return self._init

    def last_error(self):
        return (-10004, "no connection")

    def terminal_info(self):
        if self._hang:
            time.sleep(2)
        return NS(connected=self._connected)

    def account_info(self):
        return NS(trade_allowed=self._trade)

    def positions_get(self):
        return []

    def orders_get(self):
        return []

    def order_send(self, req):
        self.calls += 1
        return NS(retcode=self.retcodes.pop(0) if self.retcodes else 10009, comment="x")


def test_send_retries_transient_and_raises_on_hard_reject() -> None:
    a = MT5Adapter(FakeMT5(retcodes=(10004, 10020, 10009)), backoff_s=0)
    assert a.send({}).retcode == 10009 and a.mt5.calls == 3
    with pytest.raises(MT5OrderRejected) as e:
        MT5Adapter(FakeMT5(retcodes=(10019,)), backoff_s=0).send({})     # not enough money: no retry
    assert e.value.retcode == 10019


def test_connect_failure_and_timeout_are_typed() -> None:
    with pytest.raises(MT5ConnectionError):
        MT5Adapter(FakeMT5(init_ok=False), backoff_s=0, retries=2).connect()
    with pytest.raises(MT5Timeout):
        MT5Adapter(FakeMT5(hang=True), timeout_s=0.2).terminal()


def test_health_check_flags_every_problem() -> None:
    ok = health_check(MT5Adapter(FakeMT5()), {"ea_connected": True, "ea_heartbeat_age_sec": 3})
    assert ok.ok
    bad = health_check(MT5Adapter(FakeMT5(connected=False, trade_allowed=False)), {"ea_connected": False})
    assert not bad.ok and {"TERMINAL_DISCONNECTED", "ACCOUNT_TRADING_DISABLED"} <= set(bad.problems)


def test_reconcile_orphans_missing_and_unprotected() -> None:
    pos = [NS(ticket=1, magic=960001, comment="SIG_EURUSD_BUY_17948", sl=1.09),
           NS(ticket=2, magic=960002, comment="manual-ish", sl=0.0),
           NS(ticket=3, magic=123, comment="other bot", sl=0.0)]                   # not ours: ignored
    intended = [{"signal_id": "SIG_EURUSD_BUY_1794836284_aa", "state": "FILLED"},
                {"signal_id": "SIG_GBPUSD_SELL_1794836284_bb", "state": "FILLED"}]
    r = reconcile(pos, intended)
    assert r.matched == ["SIG_EURUSD_BUY_1794836284_aa"]
    assert r.missing_on_broker == ["SIG_GBPUSD_SELL_1794836284_bb"]
    assert r.orphans_on_broker == [2] and r.unprotected == [2] and not r.clean
    assert "ADOPT_ORPHAN 2" in r.actions and "CLOSE_UNPROTECTED 2" in r.actions
    assert "FLATTEN_ORPHAN 2" in reconcile(pos, intended, orphan_policy="FLATTEN").actions


def test_execution_quality_summary() -> None:
    q = ExecutionQuality()
    t = datetime(2026, 11, 17, 13, tzinfo=timezone.utc)
    q.record("EURUSD", "BUY", 1.1000, 1.1002, 1e-4, t)
    q.record("EURUSD", "SELL", 1.1000, 1.1001, 1e-4, t)
    q.record("EURUSD", "BUY", 1.1, 0, 1e-4, t, rejected=True)
    s = q.summary()["EURUSD|LDN_NY"]
    assert s["n"] == 3 and s["reject_rate"] == pytest.approx(1 / 3)
    assert s["mean_slippage_pips"] == pytest.approx((2 - 1) / 2)


def test_kill_switch_file_roundtrip_and_fail_safe(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(kill_switch, "ALERT_LOG", str(tmp_path / "alerts.jsonl"))
    monkeypatch.setattr(kill_switch, "alert", lambda k, m, **kw: None)
    assert kill_switch.status(str(tmp_path))["block_entries"] is False
    kill_switch.engage("test", flatten=True, bridge_dir=str(tmp_path))
    st = kill_switch.status(str(tmp_path))
    assert st["block_entries"] and st["flatten"]
    (tmp_path / "KILL_SWITCH.json").write_text("{garbage", encoding="utf-8")
    assert kill_switch.status(str(tmp_path))["block_entries"] is True                 # unreadable -> blocked
    assert kill_switch.release(str(tmp_path)) and not (tmp_path / "KILL_SWITCH.json").exists()


def test_alert_log_written_without_channels(tmp_path) -> None:
    log = tmp_path / "a.jsonl"
    kill_switch.alert("TEST", "hello", cfg_path=str(tmp_path / "none.yaml"), log_path=str(log))
    assert json.loads(log.read_text().splitlines()[0])["kind"] == "TEST"
