"""Phase 0-B/3.4/4.3: live state store, order state machine, audit log, manifest, trials."""
from __future__ import annotations

import json
import sqlite3

import pytest

from execution.state_store import (
    CREATED, EXPIRED, FILLED, SENT, VALIDATED, InvalidTransition, LiveStateStore,
)
from research.manifest import ExperimentManifest, TrialsLog, development_window, holdout_window


def _cmd(sid: str = "SIG_1") -> dict:
    return {"signal_id": sid, "execution_id": "EX1", "schema_version": 2, "symbol": "EURUSD", "side": "BUY",
            "volume": 0.5, "entry": 1.1, "sl": 1.098, "tp": 1.106, "max_spread": 2.0, "max_deviation": 3.0,
            "risk_amount": 100.0, "account_profile": "FTMO", "strategy_version": "s1", "model_version": "m1",
            "created_utc": "2026-11-17T00:00:00+00:00", "expires_utc": "2026-11-17T00:03:00+00:00"}


def test_lifecycle_and_persistence(tmp_path) -> None:
    p = str(tmp_path / "s.sqlite")
    st = LiveStateStore(p)
    st.create_order(_cmd())
    for s in (VALIDATED, SENT, FILLED):
        st.transition("SIG_1", s, broker_ticket=123 if s == FILLED else None)
    st.close()
    st2 = LiveStateStore(p)                     # survives a restart
    o = st2.order("SIG_1")
    assert o["state"] == FILLED and o["broker_ticket"] == 123
    assert [t["to_state"] for t in st2.transitions("SIG_1")] == [CREATED, VALIDATED, SENT, FILLED]


def test_illegal_transition_and_duplicate_signal(tmp_path) -> None:
    st = LiveStateStore(str(tmp_path / "s.sqlite"))
    st.create_order(_cmd())
    with pytest.raises(InvalidTransition):
        st.transition("SIG_1", FILLED)          # cannot skip VALIDATED/SENT
    st.transition("SIG_1", EXPIRED)
    with pytest.raises(InvalidTransition):
        st.transition("SIG_1", VALIDATED)       # terminal
    with pytest.raises(InvalidTransition):
        st.create_order(_cmd())                 # idempotency: same signal_id twice
    assert st.open_orders() == []


def test_audit_log_is_append_only(tmp_path) -> None:
    p = str(tmp_path / "s.sqlite")
    st = LiveStateStore(p)
    st.audit("DECISION", signal_id="SIG_1", symbol="EURUSD", gates={"regime": "PASS", "risk": "REJECT"},
             risk_decision="REJECT")
    trail = st.audit_trail("SIG_1")
    assert json.loads(trail[0]["gates_json"])["risk"] == "REJECT"
    con = sqlite3.connect(p)
    with pytest.raises(sqlite3.DatabaseError):
        con.execute("UPDATE audit_log SET risk_decision='PASS'")
    with pytest.raises(sqlite3.DatabaseError):
        con.execute("DELETE FROM audit_log")


def test_manifest_trials_and_holdout_log(tmp_path) -> None:
    cfg = tmp_path / "research.yaml"
    cfg.write_text('development_start_utc: "2010-01-04"\nholdout_start_utc: "2026-05-01"\nrandom_seed: 1\n', encoding="utf-8")
    m = ExperimentManifest("t", "hash", "f1", "s1", "m1", ("2010", "2020"), None, None, 1, "FTMO_2STEP_USD", "FTMO-Demo")
    assert m.code_version != "" and (tmp_path / "e").exists() is False
    path = m.save(str(tmp_path / "e"))
    assert json.load(open(path))["data_snapshot_hash"] == "hash"
    tl = TrialsLog(str(tmp_path / "r.duckdb"))
    tl.log(m.experiment_id, [{"trial_key": "S01|EURUSD|M15", "n_trades": 10}, {"trial_key": "S02|EURUSD|M15"}])
    tl.log(m.experiment_id, [{"trial_key": "S01|EURUSD|M15"}])
    assert tl.count() == 2 and tl.count(distinct=False) == 3
    assert development_window(str(cfg)) == ("2010-01-04", "2026-05-01")
    log = tmp_path / "h.jsonl"
    assert holdout_window("final check", m.experiment_id, str(cfg), str(log))[0] == "2026-05-01"
    assert json.loads(log.read_text().splitlines()[0])["purpose"] == "final check"
