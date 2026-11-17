"""EA monitor, analyzer, EA optimizer + deployer, Strategy Lab, lab live signals, scheduler."""
from __future__ import annotations

import json
import os
import shutil
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import pytest

from ai_engine import ea_analyzer, ea_optimizer, strategy_lab
from execution import ea_deployer, lab_live
from execution.terminal_monitor import positions_from_deals

METAEDITOR = r"C:\Program Files\FTMO Global Markets MT5 Terminal\MetaEditor64.exe"
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _deal(pid, t, typ, entry, vol, price, profit, magic=903001, sym="EURUSD", comm=-2.5):
    return {"ticket": pid * 10 + entry, "position_id": pid, "time": t, "type": typ, "entry": entry, "volume": vol,
            "price": price, "profit": profit, "swap": 0.0, "commission": comm, "fee": 0.0, "magic": magic,
            "symbol": sym, "reason": 3, "comment": ""}


def test_positions_from_deals_folds_partials_and_skips_open() -> None:
    deals = pd.DataFrame([
        _deal(1, 100, 0, 0, 1.0, 1.10, 0.0), _deal(1, 200, 1, 1, 0.5, 1.11, 50.0), _deal(1, 300, 1, 1, 0.5, 1.12, 100.0),
        _deal(2, 100, 1, 0, 1.0, 1.10, 0.0),                       # still open
        {**_deal(3, 50, 2, 0, 0, 0, 1000.0), "type": 2},            # balance deposit
    ])
    p = positions_from_deals(deals)
    assert len(p) == 1
    r = p.iloc[0]
    assert r["direction"] == "BUY" and r["close_time"] == 300 and r["net"] == pytest.approx(150.0 - 7.5)


def _positions(n_per=60, seed=0) -> tuple[pd.DataFrame, pd.DataFrame]:
    rng = np.random.default_rng(seed)
    rows = []
    t0 = int(datetime(2026, 8, 3, tzinfo=timezone.utc).timestamp())
    for login, magic, sym, mu in ((1, 903001, "GBPUSD", -40), (1, 960001, "GBPUSD", -35), (2, 7001, "GBPUSDm", -30),
                                  (1, 903001, "EURUSD", 25), (2, 7001, "EURUSDm", 30), (1, 960001, "EURUSD", 20)):
        for k in range(n_per):
            t = t0 + k * 7200 + 9 * 3600
            rows.append({"login": login, "position_id": len(rows), "server": "FTMO-Demo" if login == 1 else "Exness-MT5Trial",
                         "terminal": "x", "symbol": sym, "magic": magic, "ea_name": "AI_Execution_Bridge" if magic == 960001 else f"EA{magic}", "direction": "BUY",
                         "open_time": t, "close_time": t + 3600, "volume": 1.0, "open_price": 1, "close_price": 1,
                         "net": float(rng.normal(mu, 15)), "commission": -5, "swap": 0, "exit_reason": 4, "comment": "",
                         "currency": "USD"})
    acc = pd.DataFrame({"login": [1, 2], "balance": [100000.0, 10000.0]})
    return pd.DataFrame(rows), acc


def test_analyzer_finds_losing_cells_and_ranks_eas() -> None:
    pos, acc = _positions()
    a = ea_analyzer.analyze(pos, acc, now_epoch=pos["close_time"].max())
    assert len(a["eas"]) == 3                       # (login, magic) pairs
    assert any(c["symbol"] == "GBPUSD" for c in a["avoid_cells"])
    assert not any(c["symbol"].startswith("EURUSD") for c in a["avoid_cells"])
    assert a["insights"]


def test_optimizer_rules_render_and_compile(tmp_path) -> None:
    pos, acc = _positions()
    p = ea_analyzer.prepare(pos, acc)
    s = ea_optimizer.build_settings(p, ea_analyzer.analyze(pos, acc)["avoid_cells"], "EA_BE_PARTIAL")
    rules = {r.symbol: r for r in s.rules}
    assert rules["GBPUSD"].blocked and rules["GBPUSD"].risk_mult == 0.0   # AI + every EA lose (suffix-merged)
    assert rules["EURUSD"].risk_mult == 1.25 and not rules["EURUSD"].blocked
    mqh = ea_optimizer.render_mqh(s, "L-test", "2026-11-17 00:00:00")
    assert '"GBPUSD"' in mqh and "#define AIL_N" in mqh
    if not os.path.isfile(METAEDITOR):
        pytest.skip("MetaEditor not installed")
    shutil.copy(os.path.join(REPO, "mql5_bridge", "AI_Execution_Bridge_EA.mq5"), tmp_path / "AI_Execution_Bridge_EA.mq5")
    (tmp_path / "AI_EA_Learned.mqh").write_text(mqh, encoding="utf-8")
    res = ea_deployer.compile_ea(METAEDITOR, str(tmp_path / "AI_Execution_Bridge_EA.mq5"), str(tmp_path / "c.log"))
    assert res["ok"] and res["warnings"] == 0, res


@pytest.mark.skipif(not os.path.isfile(METAEDITOR), reason="MetaEditor not installed")
def test_deployer_deploys_and_rolls_back_on_compile_error(tmp_path) -> None:
    ex = tmp_path / "MQL5" / "Experts"
    ex.mkdir(parents=True)
    (ex / "AI_Execution_Bridge_EA.mq5").write_text("// old", encoding="utf-8")
    (ex / "AI_Execution_Bridge_EA.ex5").write_bytes(b"OLD")
    target = {"experts": str(ex), "metaeditor": METAEDITOR, "install_dir": "test"}
    log = str(tmp_path / "deploy.jsonl")
    ok = ea_deployer.deploy(targets=[target], log_path=log, reason="test")[0]
    assert ok["status"] == "DEPLOYED", ok
    assert (ex / "AI_EA_Learned.mqh").exists() and (ex / "AI_Execution_Bridge_EA.ex5").read_bytes() != b"OLD"
    bad = ea_deployer.deploy(learned_text="this is not mql5 ;;;", targets=[target], log_path=log, reason="bad")[0]
    assert bad["status"] in ("ROLLED_BACK", "ROLLBACK_COMPILE_FAILED")
    assert "AIL_VERSION" in (ex / "AI_EA_Learned.mqh").read_text(encoding="utf-8")   # good file restored
    assert len(open(log, encoding="utf-8").read().splitlines()) == 2


def test_optimizer_run_deploys_only_on_change_and_rolls_back(tmp_path) -> None:
    pos, acc = _positions()
    p = ea_analyzer.prepare(pos, acc)
    calls = []

    def fake_deploy(learned_text, reason):
        calls.append(reason)
        return [{"status": "DEPLOYED", "terminal": "x"}]
    st = str(tmp_path / "state.json")
    r1 = ea_optimizer.run(state_path=st, deploy_fn=fake_deploy, positions=p, avoid_cells=[])
    r2 = ea_optimizer.run(state_path=st, deploy_fn=fake_deploy, positions=p, avoid_cells=[])
    assert r1["action"] == "DEPLOYED" and r2["action"] == "UNCHANGED" and len(calls) == 1
    # a second, different version, then AI trades after it are much worse -> rollback to the first
    r3 = ea_optimizer.run(state_path=st, deploy_fn=fake_deploy, positions=p[p["symbol"].str.startswith("GBP")], avoid_cells=[])
    assert r3["action"] == "DEPLOYED"
    hist = json.load(open(st))["history"]
    after = p[p["ea_name"] == "AI_Execution_Bridge"].copy()
    after["open_time"] += 10**7
    after["close_time"] += 10**7
    after["ret_pct"] = -1.0
    worse = pd.concat([p, after], ignore_index=True)
    hist[-1]["deployed_epoch"] = float(after["open_time"].min())
    json.dump({"history": hist}, open(st, "w"))
    r4 = ea_optimizer.run(state_path=st, deploy_fn=fake_deploy, positions=worse, avoid_cells=[])
    assert r4["action"] == "ROLLBACK" and r4["version"] == hist[0]["version"]


def test_condition_sql_matches_mask() -> None:
    rng = np.random.default_rng(0)
    df = pd.DataFrame({"f_hour": rng.integers(0, 24, 500), "f_atr_rank": rng.random(500),
                       "f_adx": rng.uniform(5, 50, 500), "direction": rng.choice(["BUY", "SELL"], 500)})
    import duckdb
    con = duckdb.connect()
    con.register("t", df)
    for c in strategy_lab.CONDITIONS:
        n_sql = con.execute(f"SELECT COUNT(*) FROM t WHERE {strategy_lab.cond_sql(c)}").fetchone()[0]
        assert n_sql == int(strategy_lab.cond_mask(df, c).sum()), c


def _exp() -> pd.DataFrame:
    rng = np.random.default_rng(2)
    n = 400
    return pd.DataFrame({"symbol": rng.choice(["EURUSD", "GBPUSD"], n), "timeframe": "M15",
                         "strategy_id": rng.choice(["S01", "S24_G04"], n), "direction": rng.choice(["BUY", "SELL"], n),
                         "entry_ts": 0, "ea_gross_r": rng.normal(0, 1, n), "f_hour": rng.integers(0, 24, n),
                         "f_atr_rank": rng.random(n), "f_adx": rng.uniform(5, 50, n)})


def test_hypotheses_one_per_rule_and_positive() -> None:
    hs = strategy_lab.hypotheses(_exp(), max_h=10)
    assert hs and len({(h["strategy_id"], h["timeframe"]) for h in hs}) == len(hs)
    assert all(h["today_score"] > 0 and h["today_n"] >= 3 for h in hs)


def test_run_daily_on_fake_ledger(tmp_path, monkeypatch) -> None:
    from data_center.lake import write_partitions
    from research import manifest
    rng = np.random.default_rng(5)
    for sym in ("EURUSD", "GBPUSD"):
        n = 4000
        entry = np.sort(rng.integers(1_300_000_000, 1_740_000_000, n))
        df = pd.DataFrame({"symbol": sym, "timeframe": "M15", "strategy_id": rng.choice(["S01", "S24_G04"], n),
                           "direction": rng.choice(["BUY", "SELL"], n), "entry_ts": entry,
                           "ea_exit_ts": entry + 3600, "ea_net_r": rng.normal(-0.1, 1, n),
                           "f_hour": rng.integers(0, 24, n), "f_atr_rank": rng.random(n), "f_adx": rng.uniform(5, 50, n),
                           "period": "dev"})
        df["ts_utc"] = pd.to_datetime(df["entry_ts"], unit="s", utc=True)
        write_partitions(df, sym, "M15", kind="ledger", root=str(tmp_path))
    monkeypatch.setattr(manifest, "RESEARCH_DB", str(tmp_path / "r.duckdb"))
    monkeypatch.setattr(manifest.TrialsLog.__init__, "__defaults__", (str(tmp_path / "r.duckdb"),))
    rep = strategy_lab.run_daily(max_new=2, exp=_exp(), root=str(tmp_path), log_path=str(tmp_path / "lab.jsonl"),
                                 report_path=str(tmp_path / "lab.json"))
    assert len(rep["created_today"]) == 2 and rep["hypotheses_tested"] >= 2
    assert all(t["dev"]["oos_trades"] > 0 for t in rep["created_today"])
    # same ideas are not re-tested the next day
    rep2 = strategy_lab.run_daily(max_new=2, exp=_exp(), root=str(tmp_path), log_path=str(tmp_path / "lab.jsonl"),
                                  report_path=str(tmp_path / "lab.json"))
    keys1 = {t["key"] for t in json.loads(open(tmp_path / "lab.json").read())["created_today"]}
    assert not keys1 & {t["key"] for t in rep["created_today"]} or rep2["hypotheses_tested"] == 0


def test_active_lab_strategies_and_lot_size(tmp_path) -> None:
    log = tmp_path / "lab.jsonl"
    rows = [{"key": "LAB|S01|M15|session=LONDON", "decision": "PASS"}, {"key": "LAB|S02|H1|dir=BUY", "decision": "WATCH"},
            {"key": "LAB|S03|H1|dir=BUY", "decision": "REJECT"}]
    log.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    assert [h["key"] for h in lab_live.active_strategies("PASS", str(log))] == [rows[0]["key"]]
    act = lab_live.active_strategies("WATCH", str(log))
    assert len(act) == 2 and act[0]["magic"] == 965001 and act[1]["lab_id"] == "LAB002"
    spec = {"tick_size": 1e-5, "tick_value": 1.0, "volume_step": 0.01, "volume_min": 0.01, "volume_max": 50}
    assert lab_live.lot_size(100000, 0.5, 0.0020, spec) == pytest.approx(2.5)   # $500 / (200 ticks * $1)
    assert lab_live.lot_size(100, 0.5, 0.0100, spec) == 0.0                      # below min lot


def test_scheduler_daily_and_hourly() -> None:
    from core.ea_lab_config import EALabConfig
    from execution.lab_jobs import job_my_eas
    from ui.ea_lab_dialog import due_jobs, job_improve, job_lab, job_monitor
    cfg = EALabConfig(last_monitor_utc=0.0, last_lab_date="2026-11-16")
    noon = datetime(2026, 11, 17, 12, 0, tzinfo=timezone.utc)
    assert due_jobs(cfg, noon) == [job_monitor, job_my_eas]
    assert due_jobs(cfg, noon) == []                                   # hourly, not every tick
    night = datetime(2026, 11, 17, 22, 5, tzinfo=timezone.utc)
    assert due_jobs(cfg, night) == [job_monitor, job_my_eas, job_lab, job_improve]
    assert due_jobs(cfg, night) == []                                  # once per day


def test_ai_attribution_needs_a_real_ai_heartbeat(tmp_path) -> None:
    from execution.terminal_monitor import ai_logins, ea_name
    (tmp_path / "AI_Trading_Bridge").mkdir()
    (tmp_path / "AI_Trading_Bridge" / "ea_heartbeat.json").write_text('{"login": 1515250040}')
    (tmp_path / "Other").mkdir()
    acc = ai_logins(str(tmp_path))
    assert acc == {1515250040}
    assert ea_name(1515250040, 960001, {}, acc) == "AI_Execution_Bridge"
    assert ea_name(474935991, 960001, {}, acc) == "EA magic 960001"     # another EA using 96xxxx magics
