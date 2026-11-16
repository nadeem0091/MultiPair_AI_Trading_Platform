"""Phase 0-A bridge safety tests (docs/UPGRADE_AUDIT.md §0, items U1-U4, U9)."""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict

import pytest

import core.bridge_server as bs
from core.bridge_server import AtomicMQL5Bridge, signal_checksum


def _publish(bridge: AtomicMQL5Bridge, sig_id: str | None = None, expiry_seconds: int = 180) -> Dict[str, Any]:
    return bridge.publish_validated_signal(
        symbol="EURUSD", direction="BUY", strategy_id="S01", magic_number=960001,
        entry_price=1.10000, stop_loss=1.09800, take_profit=1.10600,
        lots=0.37, risk_percent=0.5, max_spread_pips=2.0, model_version="test",
        portfolio_risk_authorized=True, decision_reason="unit test",
        expiry_seconds=expiry_seconds, custom_signal_id=sig_id,
    )


def _write_outbox(bridge: AtomicMQL5Bridge, signals: list) -> None:
    with open(bridge.outbox_file, "w", encoding="utf-8") as f:
        json.dump({"python_heartbeat_epoch": 0, "signals": signals}, f)


@pytest.fixture
def flags_off(monkeypatch: pytest.MonkeyPatch):
    """Simulate config/features.yaml with every Phase 0-A flag set to false."""
    monkeypatch.setattr(bs, "is_enabled", lambda name: False)


def test_v2_packet_has_schema_expiry_and_valid_checksum(tmp_path) -> None:
    bridge = AtomicMQL5Bridge(bridge_dir=str(tmp_path))
    res = _publish(bridge)
    assert res["published"]
    pkt = res["packet"]
    assert pkt["schema_version"] == 2
    assert pkt["expiry_epoch"] > int(time.time())
    assert pkt["checksum"] == signal_checksum(
        pkt["signal_id"], "EURUSD", "BUY", 0.37, 1.098, 1.106, pkt["expiry_epoch"]
    )
    outbox = bridge.read_outbox()
    assert outbox["schema_version"] == 2
    assert list(outbox.keys())[-1] == "signals", "signals must stay last for the EA chunk parser"
    # signal_id must be the first key of each packet: the EA splits packets on it
    assert list(outbox["signals"][0].keys())[0] == "signal_id"


def test_checksum_canonical_string_matches_ea_format() -> None:
    # EA: id|sym|dir|DoubleToString(lots,2)|DoubleToString(sl,6)|DoubleToString(tp,6)|expiry
    import hashlib
    expected = hashlib.sha256(b"SIG_X|GBPJPY|SELL|1.50|191.234000|190.100500|1794841615").hexdigest()
    assert signal_checksum("SIG_X", "GBPJPY", "SELL", 1.5, 191.234, 190.1005, 1794841615) == expected


def test_legacy_v1_format_when_flags_off(tmp_path, flags_off) -> None:
    bridge = AtomicMQL5Bridge(bridge_dir=str(tmp_path))
    pkt = _publish(bridge)["packet"]
    assert "schema_version" not in pkt and "checksum" not in pkt and "expiry_epoch" not in pkt
    assert "schema_version" not in bridge.read_outbox()


def test_heartbeat_prunes_expired_signals_including_legacy_iso(tmp_path) -> None:
    bridge = AtomicMQL5Bridge(bridge_dir=str(tmp_path))
    now = datetime.now(timezone.utc)
    _write_outbox(bridge, [
        {"signal_id": "OLD_V1", "expiry_utc": (now - timedelta(minutes=81)).isoformat()},
        {"signal_id": "OLD_V2", "expiry_epoch": int(now.timestamp()) - 5},
        {"signal_id": "NO_EXPIRY"},
        {"signal_id": "LIVE_V1", "expiry_utc": (now + timedelta(minutes=2)).isoformat()},
        {"signal_id": "LIVE_V2", "expiry_epoch": int(now.timestamp()) + 120},
    ])
    hb = bridge.send_heartbeat("UNIT_TEST")
    assert [s["signal_id"] for s in hb["signals"]] == ["LIVE_V1", "LIVE_V2"]
    assert [s["signal_id"] for s in bridge.read_outbox()["signals"]] == ["LIVE_V1", "LIVE_V2"]


def test_heartbeat_keeps_expired_signals_when_flag_off(tmp_path, flags_off) -> None:
    bridge = AtomicMQL5Bridge(bridge_dir=str(tmp_path))
    _write_outbox(bridge, [{"signal_id": "OLD", "expiry_epoch": 1}])
    assert [s["signal_id"] for s in bridge.send_heartbeat()["signals"]] == ["OLD"]


def test_publish_prunes_expired_before_appending(tmp_path) -> None:
    bridge = AtomicMQL5Bridge(bridge_dir=str(tmp_path))
    _write_outbox(bridge, [{"signal_id": f"OLD_{i}", "expiry_epoch": 1} for i in range(25)])
    res = _publish(bridge)
    ids = [s["signal_id"] for s in bridge.read_outbox()["signals"]]
    assert ids == [res["signal_id"]]


def test_sent_ids_survive_restart(tmp_path) -> None:
    first = AtomicMQL5Bridge(bridge_dir=str(tmp_path))
    assert _publish(first, sig_id="SIG_RESTART_1")["published"]
    second = AtomicMQL5Bridge(bridge_dir=str(tmp_path))  # simulates an app restart
    res = _publish(second, sig_id="SIG_RESTART_1")
    assert not res["published"]
    assert "DUPLICATE_SIGNAL_ID" in res["reason"]


def test_corrupt_sent_ids_file_does_not_block_startup(tmp_path) -> None:
    (tmp_path / "python_sent_ids.json").write_text("{not json", encoding="utf-8")
    bridge = AtomicMQL5Bridge(bridge_dir=str(tmp_path))
    assert bridge.sent_signal_ids == set()


def test_replace_retries_through_sharing_violation(tmp_path, monkeypatch) -> None:
    bridge = AtomicMQL5Bridge(bridge_dir=str(tmp_path))
    real_replace = os.replace
    calls = {"n": 0}

    def flaky_replace(src, dst):
        calls["n"] += 1
        if calls["n"] <= 3:
            raise PermissionError(32, "The process cannot access the file")
        return real_replace(src, dst)

    monkeypatch.setattr(bs.os, "replace", flaky_replace)
    monkeypatch.setattr(bs, "_REPLACE_RETRY_SLEEP_SEC", 0.0)
    assert bridge._atomic_write_json(bridge.outbox_file, {"signals": []})
    assert calls["n"] == 4
    assert not list(tmp_path.glob("*.tmp.*"))


def test_failed_write_is_reported_and_leaves_no_tmp(tmp_path, monkeypatch) -> None:
    bridge = AtomicMQL5Bridge(bridge_dir=str(tmp_path))

    def always_locked(src, dst):
        raise PermissionError(32, "locked")

    monkeypatch.setattr(bs.os, "replace", always_locked)
    monkeypatch.setattr(bs, "_REPLACE_RETRY_SLEEP_SEC", 0.0)
    res = _publish(bridge, sig_id="SIG_LOCKED")
    assert not res["published"]
    assert res["reason"].startswith("BRIDGE_WRITE_FAILED")
    assert "SIG_LOCKED" not in bridge.sent_signal_ids, "a failed write must not burn the signal ID"
    assert not list(tmp_path.glob("signals_outbox.json.tmp.*"))


def test_orphan_tmp_files_are_cleaned_on_startup(tmp_path) -> None:
    old = tmp_path / "signals_outbox.json.tmp.abc123"
    fresh = tmp_path / "signals_outbox.json.tmp.def456"
    old.write_text("{}", encoding="utf-8")
    fresh.write_text("{}", encoding="utf-8")
    past = time.time() - 3600
    os.utime(old, (past, past))
    AtomicMQL5Bridge(bridge_dir=str(tmp_path))
    assert not old.exists()
    assert fresh.exists(), "a tmp file from a write in progress must not be deleted"


@pytest.mark.parametrize("age,connected", [(5, True), (120, False)])
def test_ea_heartbeat_staleness(tmp_path, age, connected) -> None:
    bridge = AtomicMQL5Bridge(bridge_dir=str(tmp_path))
    with open(bridge.ea_heartbeat_file, "w", encoding="utf-8") as f:
        json.dump({"ea_epoch": int(time.time()) - age, "login": 1}, f)
    hb = bridge.read_ea_heartbeat()
    assert hb["ea_connected"] is connected
    assert abs(hb["ea_heartbeat_age_sec"] - age) <= 2
