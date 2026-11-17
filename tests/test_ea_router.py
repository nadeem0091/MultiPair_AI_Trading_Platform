"""Routing validated strategies of an uploaded EA into the AI execution bridge."""
from __future__ import annotations

import json
import os
import time

from execution import ea_router as r


def test_routed_magic_is_stable_and_unique(tmp_path) -> None:
    p = str(tmp_path / "m.json")
    a = r.routed_magic("vsa", 906001, p)
    b = r.routed_magic("vsa", 906002, p)
    assert a == 967000 and b == 967001 and r.routed_magic("vsa", 906001, p) == a


def test_routed_source_puts_router_first() -> None:
    src = r.routed_source("#include <Trade\\Trade.mqh>\nCTrade trade;\n", "vsa", "AI_Trading_Bridge_exness",
                          {906003: 967002, 906001: 967000})
    assert src.index('#include "AI_Route.mqh"') < src.index("CTrade trade;")
    assert "AIR_ALLOWED[] = {906001, 906003}" in src and "AIR_ROUTED[]  = {967000, 967002}" in src
    assert 'AIR_BRIDGE = "AI_Trading_Bridge_exness"' in src


def test_chart_from_template() -> None:
    tpl = ("<chart>\nid=1\nsymbol=XAUUSD\nperiod_type=0\nperiod_size=15\n<expert>\nname=old\n</expert>\n"
           "<window>\nheight=100\n</window>\n</chart>\n")
    c = r._chart(tpl, "EURUSD", "H1", "vsa_AI", "Experts\\MyEAs\\vsa_AI.ex5")
    assert "symbol=EURUSD" in c and "period_type=1" in c and "period_size=1" in c
    assert "name=old" not in c and "name=vsa_AI" in c and c.count("<expert>") == 1 and "<window>" in c


def _setup(tmp_path):
    prof = tmp_path / "prof"
    (prof / "config").mkdir(parents=True)
    (prof / "reports").mkdir()
    json.dump({"eas": {"vsa": {"strategies": {"906001": {"name": "V01", "routed_magic": 967000, "risk_pct": 0.5}}}}},
              open(prof / "config" / "ea_routes.json", "w"))
    json.dump({"readiness": {"account": {"balance": 10000.0}},
               "eligible_forex_symbols": [{"broker_symbol": "EURUSD", "tick_size": 1e-5, "tick_value": 1.0,
                                           "volume_min": 0.01, "volume_max": 50, "volume_step": 0.01}]},
              open(prof / "reports" / "phase2_broker_audit.json", "w"))
    bridge = tmp_path / "bridge"
    (bridge / "ea_requests").mkdir(parents=True)
    return prof, bridge


def test_collect_requests_sizes_routed_and_drops_the_rest(tmp_path) -> None:
    prof, bridge = _setup(tmp_path)
    now = time.time()
    base = {"ea": "vsa", "symbol": "EURUSD", "direction": "BUY", "price": 1.1, "sl": 1.098, "tp": 1.106,
            "magic": 906001, "routed_magic": 967000, "comment": "V01_x", "epoch": now}
    reqs = {"ok": base, "stale": {**base, "epoch": now - 600}, "other": {**base, "magic": 906002},
            "nosym": {**base, "symbol": "XAUUSD"}, "notp": {**base, "tp": 0.0}}
    for k, v in reqs.items():
        json.dump(v, open(bridge / "ea_requests" / f"{k}.json", "w"))
    sigs = r.collect_requests(str(bridge), str(prof), now)
    assert len(sigs) == 2 and not os.listdir(bridge / "ea_requests")          # all files consumed
    s = sorted(sigs, key=lambda x: x["take_profit"])[0]
    assert s["magic_number"] == 967000 and s["lots"] == 0.25                  # 0.5% of 10k / $200 per lot
    assert sorted(x["take_profit"] for x in sigs) == [1.104, 1.106]           # no TP -> 2R
    log = [json.loads(x) for x in open(prof / "logs" / "ea_routes.jsonl")]
    assert sorted(x["why"] for x in log if x["decision"] == "DROPPED") == [
        "stale", "strategy not routed", "symbol not tradable on this account"]
