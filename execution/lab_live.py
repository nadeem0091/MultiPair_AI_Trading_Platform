"""Live signals from Strategy Lab strategies (used by the autopilot every closed M15 candle).

Active strategies: lab log entries whose decision reaches ``config/ea_lab.json:lab_live_min_status``
(``PASS`` by default; set ``WATCH`` to also trade WATCH-level strategies). Each one is a base rule x
timeframe + signal-time conditions. On the latest closed candle of every eligible pair, the rule is
evaluated with the vectorised engine (identical to the live engine) and the conditions are checked;
matching candidates become bridge signals with their own magic (965000 + n) and 0.5% risk.
"""
from __future__ import annotations

import json
import os
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from ai_engine.strategy_lab import LAB_LOG, _read_log, cond_mask

LAB_MAGIC_BASE = 965000
RISK_PCT = 0.5


def active_strategies(min_status: str = "PASS", log_path: str = LAB_LOG) -> List[Dict[str, Any]]:
    ok = {"PASS"} if min_status == "PASS" else {"PASS", "WATCH"}
    seen, out = set(), []
    for h in _read_log(log_path):
        if h.get("decision") in ok and h["key"] not in seen:
            seen.add(h["key"])
            out.append(h)
    for i, h in enumerate(out):
        h["magic"] = LAB_MAGIC_BASE + i + 1
        h["lab_id"] = f"LAB{i + 1:03d}"
    return out


def lot_size(balance: float, risk_pct: float, sl_dist: float, spec: Dict[str, Any]) -> float:
    tick_size, tick_value = float(spec["tick_size"]), float(spec["tick_value"])
    if sl_dist <= 0 or tick_size <= 0 or tick_value <= 0:
        return 0.0
    loss_per_lot = sl_dist / tick_size * tick_value
    lots = balance * risk_pct / 100.0 / loss_per_lot
    step = float(spec.get("volume_step", 0.01)) or 0.01
    lots = np.floor(lots / step + 1e-9) * step
    lots = min(lots, float(spec.get("volume_max", 100.0)))
    return round(float(lots), 2) if lots >= float(spec.get("volume_min", 0.01)) - 1e-9 else 0.0


def lab_signals(server_offset_sec: int, server_now_epoch: float, open_symbols: Optional[set] = None,
                min_status: str = "PASS", bars: int = 1500) -> List[Dict[str, Any]]:
    """Signals (kwargs for ``publish_validated_signal``) of active lab strategies on the latest closed candle."""
    strats = active_strategies(min_status)
    if not strats:
        return []
    from core.symbol_discovery import compute_pip_size
    from data_center.duckdb_store import DuckDBStore
    from data_center.feature_engineer import FeatureEngineer
    from data_center.time_utils import to_epoch_seconds
    from execution.autopilot import signal_is_fresh
    from research.build_ledger import research_genome, signal_features
    from strategies.engine_60_vectorized import generate_candidates

    with open(os.path.join("reports", "phase2_broker_audit.json"), "r", encoding="utf-8-sig") as f:
        p2 = json.load(f)
    balance = float(p2.get("readiness", {}).get("account", {}).get("balance", 0.0))
    genome = research_genome()
    taken = set(open_symbols or ())
    by_tf: Dict[str, List[Dict[str, Any]]] = {}
    for h in strats:
        by_tf.setdefault(h["timeframe"], []).append(h)
    out = []
    store = DuckDBStore()
    try:
        for s in p2.get("eligible_forex_symbols", []):
            sym = s["broker_symbol"]
            pip = compute_pip_size(int(s["digits"]), float(s["point"]), s["asset_class"])
            for tf, hs in by_tf.items():
                if sym in taken:
                    break
                raw = store.load_ohlc(sym, tf, limit=bars)
                if len(raw) < 400:
                    continue
                last_bar = raw["timestamp_utc"].iloc[-1]
                if not signal_is_fresh(last_bar, tf, server_now_epoch):
                    continue
                utc = to_epoch_seconds(raw["timestamp_utc"]) - server_offset_sec
                raw = raw.assign(timestamp_utc=pd.to_datetime(utc, unit="s", utc=True))
                feat = FeatureEngineer.compute_features(raw)
                cand = generate_candidates(feat, sym, s["asset_class"], tf, pip, genome)
                if cand.empty:
                    continue
                cand = cand[cand["bar_idx"] == len(feat) - 1].reset_index(drop=True)
                if cand.empty:
                    continue
                fe = signal_features(feat).iloc[cand["bar_idx"].to_numpy()].reset_index(drop=True)
                cand = pd.concat([cand, fe[["f_hour", "f_atr_rank", "f_adx"]]], axis=1)
                for h in hs:
                    c = cand[cand["strategy_id"] == h["strategy_id"]]
                    if c.empty:
                        continue
                    m = np.logical_and.reduce([cond_mask(c, tuple(x)) for x in h["conditions"]])
                    c = c[m]
                    if c.empty:
                        continue
                    row = c.iloc[0]
                    entry = float(feat["close"].iloc[-1])
                    sl_d = float(row["sl_distance_price"])
                    buy = str(row["direction"]) == "BUY"
                    sl = entry - sl_d if buy else entry + sl_d
                    tp = entry + sl_d * float(row["rr_ratio"]) if buy else entry - sl_d * float(row["rr_ratio"])
                    lots = lot_size(balance, RISK_PCT, sl_d, s)
                    if lots <= 0:
                        continue
                    out.append({"symbol": sym, "direction": "BUY" if buy else "SELL", "strategy_id": h["lab_id"],
                                "magic_number": int(h["magic"]), "entry_price": entry, "stop_loss": sl,
                                "take_profit": tp, "lots": lots, "risk_percent": RISK_PCT, "max_spread_pips": 3.5,
                                "model_version": "strategy-lab", "portfolio_risk_authorized": True,
                                "decision_reason": f"{h['lab_id']} {h['key']} ({h['decision']})"})
                    taken.add(sym)
                    break
    finally:
        store.close()
    return out
