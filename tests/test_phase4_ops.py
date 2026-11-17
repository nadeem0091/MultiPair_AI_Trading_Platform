"""Phase 4.4-4.6: scheduler idempotency, deployment ladder, config rollback, regression and chaos tests."""
from __future__ import annotations

import hashlib
import json
import os
from types import SimpleNamespace as NS

import numpy as np
import pandas as pd
import pytest

from core.bridge_server import AtomicMQL5Bridge
from data_center.feature_engineer import FeatureEngineer
from execution.deployment import ConfigVersionStore, check_rollback, evaluate_stage, load_ladder
from execution.mt5_adapter import reconcile
from execution.scheduler import ClosedCandleScheduler, last_closed_bar_open
from execution.state_store import SENT, VALIDATED, LiveStateStore
from research.trade_simulator import Bars, simulate
from strategies.engine_60_vectorized import generate_candidates


# ---------------------------------------------------------------- scheduler
def test_scheduler_exactly_once_and_never_forming_bar(tmp_path) -> None:
    db = str(tmp_path / "s.sqlite")
    seen = []
    sch = ClosedCandleScheduler(db)
    now = 1_700_000_000 + 450            # 7.5 min into an M15 bar
    sch.run_once([("EURUSD", "M15")], lambda s, t, b: seen.append(b), now)
    sch.run_once([("EURUSD", "M15")], lambda s, t, b: seen.append(b), now + 60)
    assert seen == [last_closed_bar_open(now, "M15")] and seen[0] + 900 <= now
    ClosedCandleScheduler(db).run_once([("EURUSD", "M15")], lambda s, t, b: seen.append(b), now + 120)  # restart
    assert len(seen) == 1


def test_scheduler_retries_failed_handler_and_waits_for_data(tmp_path) -> None:
    sch = ClosedCandleScheduler(str(tmp_path / "s.sqlite"))
    calls = []

    def boom(s, t, b):
        calls.append(b)
        raise RuntimeError("feature build failed")

    with pytest.raises(RuntimeError):
        sch.run_once([("EURUSD", "H1")], boom, 1_700_003_700)
    assert not sch.is_processed("EURUSD", "H1", calls[0])                     # retried next tick
    assert sch.run_once([("EURUSD", "H1")], lambda *a: None, 1_700_003_700, latest_bar_open=lambda s, t: 0) == []


# ---------------------------------------------------------------- ladder & rollback
def test_ladder_gates_and_rollback_triggers() -> None:
    lad = load_ladder()
    ok = evaluate_stage("BACKTEST", {"promotion_decision_pass": 1, "oos_trades": 300, "dsr": 0.97, "pbo": 0.1,
                                     "p_breach_30d": 0.01}, lad)
    assert ok["passed"] and ok["next_stage"] == "SHADOW"
    bad = evaluate_stage("BACKTEST", {"promotion_decision_pass": 0, "oos_trades": 300}, lad)
    assert not bad["passed"] and any("missing" in f for f in bad["failures"])
    assert check_rollback("DEMO", {"duplicate_positions": 1}, lad) == "SHADOW"
    assert check_rollback("DEMO", {"duplicate_positions": 0, "demo_max_dd_r": 3}, lad) is None


def test_config_rollback_restores_parameters(tmp_path) -> None:
    (tmp_path / "config").mkdir()
    g = tmp_path / "config" / "strategy_genomes.json"
    g.write_text(json.dumps({"per_symbol_overrides": {}}), encoding="utf-8")
    store = ConfigVersionStore(str(tmp_path), tracked=["config/strategy_genomes.json"])
    v1 = store.snapshot("baseline")
    g.write_text(json.dumps({"per_symbol_overrides": {"EURUSD": {"rr_ratio": 2.5}}}), encoding="utf-8")   # Module 6 promotion
    store.rollback(v1)
    assert json.loads(g.read_text())["per_symbol_overrides"] == {}          # parameters really restored (audit R-9)
    assert len(store.versions()) == 2


# ---------------------------------------------------------------- regression
def _frozen_series(n=4000, seed=20261117):
    rng = np.random.default_rng(seed)
    c = 1.1 * np.exp(np.cumsum(rng.standard_t(5, n) * 0.0005))
    o = np.r_[c[0], c[:-1]]
    return pd.DataFrame({"timestamp_utc": pd.date_range("2022-01-03", periods=n, freq="h", tz="UTC"), "open": o,
                         "high": np.maximum(o, c) + 0.0004, "low": np.minimum(o, c) - 0.0004, "close": c,
                         "tick_volume": rng.integers(50, 500, n), "spread_points": 8})


def test_frozen_dataset_reproduces_exact_backtest() -> None:
    genome = json.load(open("config/strategy_genomes.json", encoding="utf-8-sig"))
    genome["per_symbol_overrides"] = {}

    def run() -> str:
        feat = FeatureEngineer.compute_features(_frozen_series())
        cand = generate_candidates(feat, "EURUSD", "FOREX_MAJOR", "H1", 1e-4, genome)
        sim = simulate(Bars.from_frame(feat, 3600, "timestamp_utc"), cand.bar_idx.to_numpy(), cand.direction.to_numpy(),
                       cand.sl_distance_price.to_numpy(), cand.rr_ratio.to_numpy(), 1e-5)
        out = pd.concat([cand[["bar_idx", "strategy_id", "direction"]], sim[["fixed_gross_r", "ea_gross_r"]]], axis=1)
        return hashlib.sha256(out.round(10).to_csv(index=False).encode()).hexdigest()

    a, b = run(), run()
    assert a == b
    golden = os.path.join("tests", "golden_regression.txt")
    if not os.path.exists(golden):
        open(golden, "w").write(a)                 # first run records the golden hash
    assert open(golden).read().strip() == a, "backtest output changed on frozen data: update golden only on purpose"


# ---------------------------------------------------------------- chaos
def test_chaos_corrupt_outbox_and_duplicate(tmp_path) -> None:
    b = AtomicMQL5Bridge(bridge_dir=str(tmp_path))
    (tmp_path / "signals_outbox.json").write_text('{"signals": [ {"signal_id": "half', encoding="utf-8")
    assert b.read_outbox() == {"signals": []}
    hb = b.send_heartbeat("RECOVER")
    assert json.loads((tmp_path / "signals_outbox.json").read_text())["ai_status"] == "RECOVER" and hb["signals"] == []
    kw = dict(symbol="EURUSD", direction="BUY", strategy_id="S01", magic_number=960001, entry_price=1.1,
              stop_loss=1.099, take_profit=1.103, lots=0.1, risk_percent=0.5, max_spread_pips=2,
              model_version="t", portfolio_risk_authorized=True, decision_reason="t", custom_signal_id="SIG_CHAOS_1")
    assert b.publish_validated_signal(**kw)["published"]
    assert not AtomicMQL5Bridge(bridge_dir=str(tmp_path)).publish_validated_signal(**kw)["published"]


def test_chaos_python_killed_mid_order_is_reconciled(tmp_path) -> None:
    st = LiveStateStore(str(tmp_path / "s.sqlite"))
    st.create_order({"signal_id": "SIG_EURUSD_BUY_1794836284_aa", "symbol": "EURUSD", "side": "BUY"})
    st.transition("SIG_EURUSD_BUY_1794836284_aa", VALIDATED)
    st.transition("SIG_EURUSD_BUY_1794836284_aa", SENT)
    st.close()                                                       # process dies here
    st2 = LiveStateStore(str(tmp_path / "s.sqlite"))
    intended = st2.open_orders()
    filled_at_broker = [NS(ticket=9, magic=960001, comment="SIG_EURUSD_BUY_179483628", sl=1.09)]
    assert reconcile(filled_at_broker, intended).matched == ["SIG_EURUSD_BUY_1794836284_aa"]
    nothing_at_broker = reconcile([], intended)
    assert nothing_at_broker.missing_on_broker == ["SIG_EURUSD_BUY_1794836284_aa"]
