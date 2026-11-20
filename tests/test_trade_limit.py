"""Max trades per day (your setting) on every publish path."""
from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

from execution import autopilot, trade_limit


def test_counter_and_day_rollover(tmp_path) -> None:
    p = str(tmp_path / "t.json")
    st = SimpleNamespace(max_trades_per_day=3)
    d1 = datetime(2026, 11, 20, 10, tzinfo=timezone.utc)
    assert trade_limit.allow(5, st, p, d1) == 3
    trade_limit.record(2, p, d1)
    assert trade_limit.used_today(p, d1) == 2 and trade_limit.allow(5, st, p, d1) == 1
    trade_limit.record(1, p, d1)
    assert trade_limit.allow(1, st, p, d1) == 0
    d2 = datetime(2026, 11, 20, 23, 30, tzinfo=timezone.utc)        # 00:30 in Prague: a new trading day
    assert trade_limit.used_today(p, d2) == 0 and trade_limit.allow(5, st, p, d2) == 3
    assert trade_limit.allow(7, SimpleNamespace(max_trades_per_day=0), p, d1) == 7   # 0 = no limit


class _Bridge:
    def __init__(self) -> None:
        self.sent = []

    def publish_validated_signal(self, **kw):
        self.sent.append(kw)
        return {"published": True, "signal_id": f"S{len(self.sent)}"}


def test_publish_signals_respects_the_limit(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    autopilot.AutopilotState(max_trades_per_day=2).save()
    monkeypatch.setattr("execution.news_filter.news_block_reason", lambda s, now_utc=None: None)
    b = _Bridge()
    sigs = [{"symbol": f"EURUSD{i}"} for i in range(3)]
    assert autopilot.publish_signals(b, sigs) == ["S1", "S2"]
    assert autopilot.publish_signals(b, [{"symbol": "GBPUSD"}]) == []          # used up today
    assert any("daily trade limit 2" in n for n in autopilot.SIZING_NOTES)
    st = autopilot.AutopilotState.load()
    assert st.max_trades_per_day == 2
