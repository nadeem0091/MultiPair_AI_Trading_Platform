"""Autopilot: scheduling, freshness guard (the 2026-11-17 stale-candle incident), guards, full cycle with fakes."""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone

import pytest

from execution import autopilot as ap


def _ep(*a: int) -> int:
    return int(datetime(*a, tzinfo=timezone.utc).timestamp())


def test_cycle_due_once_per_candle_after_delay() -> None:
    b = _ep(2026, 11, 17, 9, 15)
    assert ap.cycle_due(b + 5, None) is None                 # before the 20 s delay
    assert ap.cycle_due(b + 25, None) == b
    assert ap.cycle_due(b + 300, b) is None                  # same candle: never twice
    assert ap.cycle_due(b + 900 + 25, b) == b + 900


def test_next_cycle_epoch() -> None:
    b = _ep(2026, 11, 17, 9, 15)
    assert ap.next_cycle_epoch(b + 5) == b + 20
    assert ap.next_cycle_epoch(b + 30) == b + 900 + 20


def test_measured_server_offset_any_broker() -> None:
    now = _ep(2026, 11, 17, 9, 0) + 0.4
    assert ap.measured_server_offset([0, int(now) + 7200 - 3], now) == 7200     # FTMO winter
    assert ap.measured_server_offset([int(now) - 2], now) == 0                  # Exness GMT+0
    assert ap.measured_server_offset([0, 0], now) is None


def test_signal_freshness_rejects_the_19h_old_candle() -> None:
    server_now = _ep(2026, 11, 17, 8, 36)          # 06:36 UTC = 08:36 FTMO server time
    assert not ap.signal_is_fresh("2026-11-16 11:30:00", "M15", server_now)   # the real incident
    assert ap.signal_is_fresh("2026-11-17 08:15:00", "M15", server_now)       # closed 08:30, latest
    assert not ap.signal_is_fresh("2026-11-17 08:30:00", "M15", server_now)   # still forming
    assert not ap.signal_is_fresh("2026-11-17 08:00:00", "M15", server_now)   # one candle behind
    assert ap.signal_is_fresh("2026-11-17 07:00:00", "H1", server_now)        # H1 closed 08:00
    assert not ap.signal_is_fresh("garbage", "M15", server_now)
    assert not ap.signal_is_fresh("2026-11-17 08:15:00", "M7", server_now)


def test_ea_guard() -> None:
    now = time.time()
    assert ap.ea_guard({"ea_epoch": int(now) - 5, "floor_guard": ""}, now) is None
    assert "old" in ap.ea_guard({"ea_epoch": int(now) - 600}, now)
    assert "floor" in ap.ea_guard({"ea_epoch": int(now), "floor_guard": "DAILY_LOSS_FLOOR"}, now)


def _opp(sym: str, bar: str, status: str = "AUTHORIZED", tf: str = "M15") -> dict:
    return {"portfolio_status": status, "authorized_lots": 0.5,
            "consensus": {"symbol": sym, "timeframe": tf, "timestamp_utc": bar, "final_action": "BUY",
                          "entry_price": 1.1, "original_sl_price": 1.09, "tp_price": 1.13,
                          "lead_strategy_id": "S01", "lead_magic_number": 960001},
            "prediction": {"model_version": "t"}}


def test_select_signals_fresh_unique_capped() -> None:
    now = _ep(2026, 11, 17, 8, 31)
    fresh = "2026-11-17 08:15:00"
    opps = [_opp("EURUSD", fresh), _opp("EURUSD", fresh), _opp("GBPUSD", "2026-11-16 11:30:00"),
            _opp("USDJPY", fresh, status="REJECTED"), _opp("AUDUSD", fresh), _opp("USDCHF", fresh),
            _opp("NZDUSD", fresh)]
    chosen, stale = ap.select_signals(opps, now, max_signals=2, open_symbols={"AUDUSD"})
    assert [c["consensus"]["symbol"] for c in chosen] == ["EURUSD", "USDCHF"]
    assert stale == 1


class _FakeBridge:
    def __init__(self, d: str, hb_age: int = 2) -> None:
        self.bridge_dir = d
        self.hb_age = hb_age
        self.login = 111
        self.published: list = []

    def read_ea_heartbeat(self) -> dict:
        return {"ea_epoch": int(time.time()) - self.hb_age, "floor_guard": "", "login": self.login}

    def publish_validated_signal(self, **kw) -> dict:
        self.published.append(kw)
        return {"published": True, "signal_id": f"SIG_{kw['symbol']}"}


@pytest.fixture()
def in_tmp(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "reports").mkdir()
    return tmp_path


def _write_p5(opps) -> None:
    with open(ap.P5_REPORT, "w", encoding="utf-8") as f:
        json.dump({"evaluated_opportunities": opps}, f)


def _refresh(offset: int = 7200):
    def fn():
        now = time.time()
        return {"server_offset_sec": offset, "newest_tick_server": int(now) + offset, "bars": 10,
                "open_ai_symbols": set(), "account": {"login": 111}}
    return fn


def _latest_closed_m15(offset: int = 7200) -> str:
    srv = int(time.time()) + offset
    open_ = srv - srv % 900 - 900
    return datetime.fromtimestamp(open_, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def test_full_cycle_publishes_only_fresh(in_tmp) -> None:
    bridge = _FakeBridge(str(in_tmp))
    scans = []
    res = ap.run_cycle(bridge, ap.AutopilotState(enabled=True),
                       scan_fn=lambda: (scans.append(1), _write_p5([_opp("EURUSD", _latest_closed_m15()),
                                                                     _opp("GBPUSD", "2026-11-16 11:30:00")])),
                       refresh_fn=_refresh())
    assert res.status == "OK", res.reason
    assert scans == [1]
    assert res.published == 1 and res.rejected_stale == 1
    assert bridge.published[0]["symbol"] == "EURUSD"
    log = (in_tmp / "logs" / "autopilot.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert json.loads(log[-1])["published_ids"] == ["SIG_EURUSD"]


def test_cycle_skips_on_kill_switch_and_dead_ea(in_tmp) -> None:
    from execution import kill_switch
    called = []
    bridge = _FakeBridge(str(in_tmp), hb_age=600)
    res = ap.run_cycle(bridge, ap.AutopilotState(), scan_fn=lambda: called.append(1), refresh_fn=_refresh())
    assert res.status == "SKIPPED" and "heartbeat" in res.reason and not called

    bridge = _FakeBridge(str(in_tmp))
    kill_switch.engage("test", bridge_dir=str(in_tmp))
    res = ap.run_cycle(bridge, ap.AutopilotState(), scan_fn=lambda: called.append(1), refresh_fn=_refresh())
    assert res.status == "SKIPPED" and "kill" in res.reason and not called and not bridge.published


def test_cycle_skips_when_market_closed(in_tmp) -> None:
    def stale_feed():
        return {"server_offset_sec": 7200, "newest_tick_server": int(time.time()) + 7200 - 3 * 86400,
                "bars": 0, "open_ai_symbols": set(), "account": {"login": 111}}
    res = ap.run_cycle(_FakeBridge(str(in_tmp)), ap.AutopilotState(), scan_fn=lambda: None, refresh_fn=stale_feed)
    assert res.status == "SKIPPED" and "market closed" in res.reason


def test_cycle_never_raises(in_tmp) -> None:
    def boom():
        raise RuntimeError("MT5 connection failed")
    res = ap.run_cycle(_FakeBridge(str(in_tmp)), ap.AutopilotState(), scan_fn=lambda: None, refresh_fn=boom)
    assert res.status == "ERROR" and "MT5" in res.reason


def test_state_roundtrip(in_tmp) -> None:
    p = str(in_tmp / "config" / "autopilot.json")
    assert ap.AutopilotState.load(p).enabled is False                 # default OFF
    ap.AutopilotState(enabled=True, execution_mode="LIMITED_DEMO_AUTO_EXECUTION").save(p)
    st = ap.AutopilotState.load(p)
    assert st.enabled and st.execution_mode == "LIMITED_DEMO_AUTO_EXECUTION"


def test_cycle_refuses_ea_of_another_account(in_tmp) -> None:
    """Multi-broker: the EA on this bridge folder must run on the account this profile is connected to."""
    bridge = _FakeBridge(str(in_tmp))
    bridge.login = 222
    called = []
    res = ap.run_cycle(bridge, ap.AutopilotState(), scan_fn=lambda: called.append(1), refresh_fn=_refresh())
    assert res.status == "SKIPPED" and "222" in res.reason and not called and not bridge.published
    assert ap.account_guard({"login": 5}, 5) is None
    assert ap.account_guard({}, 5) is not None
