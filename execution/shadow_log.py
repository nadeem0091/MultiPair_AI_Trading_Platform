"""Shadow signal logging (Phase 1.3).

Logs **every** candidate the live pipeline sees, including rejected ones, with each
gate's decision and the hypothetical entry/SL/TP. ``resolve_counterfactuals`` later
fills in what the trade would have done (same simulator and costs as research), so
Module 7 can learn from all candidates instead of only the trades that were taken.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import numpy as np

SHADOW_DB = os.path.join("database", "live_state.sqlite")

SCHEMA = """
CREATE TABLE IF NOT EXISTS shadow_candidates (
    id INTEGER PRIMARY KEY AUTOINCREMENT, logged_utc TEXT, run_id TEXT, symbol TEXT, timeframe TEXT,
    bar_time_utc TEXT, strategy_id TEXT, regime TEXT, raw_direction TEXT, ml_probability REAL,
    gates_json TEXT, final_decision TEXT, rejection_reason TEXT,
    entry REAL, sl REAL, tp REAL, sl_distance REAL,
    cf_outcome TEXT, cf_gross_r REAL, cf_net_r REAL, cf_resolved_utc TEXT
);
CREATE INDEX IF NOT EXISTS ix_shadow_unresolved ON shadow_candidates(cf_outcome, symbol, timeframe);
"""


class ShadowSignalLog:
    def __init__(self, path: str = SHADOW_DB) -> None:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self._con = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._con.execute("PRAGMA journal_mode=WAL")
        self._con.executescript(SCHEMA)
        self._lock = threading.Lock()

    def log(self, run_id: str, symbol: str, timeframe: str, bar_time_utc: str, strategy_id: str,
            raw_direction: str, entry: float, sl: float, tp: float, gates: Dict[str, str], final_decision: str,
            rejection_reason: str = "", regime: str = "", ml_probability: Optional[float] = None) -> None:
        with self._lock:
            self._con.execute(
                "INSERT INTO shadow_candidates (logged_utc, run_id, symbol, timeframe, bar_time_utc, strategy_id, regime, "
                "raw_direction, ml_probability, gates_json, final_decision, rejection_reason, entry, sl, tp, sl_distance) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (datetime.now(timezone.utc).isoformat(), run_id, symbol, timeframe, bar_time_utc, strategy_id, regime,
                 raw_direction, ml_probability, json.dumps(gates), final_decision, rejection_reason,
                 entry, sl, tp, abs(entry - sl)))

    def unresolved(self, symbol: str, timeframe: str) -> List[Dict[str, Any]]:
        cur = self._con.execute("SELECT * FROM shadow_candidates WHERE cf_outcome IS NULL AND symbol=? AND timeframe=?",
                                (symbol, timeframe))
        cols = [c[0] for c in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]

    def resolve(self, row_id: int, outcome: str, gross_r: float, net_r: float) -> None:
        with self._lock:
            self._con.execute("UPDATE shadow_candidates SET cf_outcome=?, cf_gross_r=?, cf_net_r=?, cf_resolved_utc=? WHERE id=?",
                              (outcome, gross_r, net_r, datetime.now(timezone.utc).isoformat(), row_id))

    def summary(self) -> Dict[str, Any]:
        cur = self._con.execute(
            "SELECT final_decision, COUNT(*), AVG(cf_net_r), SUM(cf_outcome IS NOT NULL) FROM shadow_candidates GROUP BY 1")
        return {r[0]: {"n": r[1], "avg_cf_net_r": r[2], "resolved": r[3]} for r in cur.fetchall()}


def resolve_counterfactuals(log: ShadowSignalLog, symbol: str, timeframe: str, bars, point: float,
                            cost_r: float = 0.1, max_hold: int = 32) -> int:
    """Fill counterfactual outcomes for rows whose 32-bar window is complete in ``bars``."""
    from research.trade_simulator import simulate

    rows = log.unresolved(symbol, timeframe)
    if not rows:
        return 0
    bar_ts = bars.ts
    idx, keep = [], []
    for r in rows:
        t = int(datetime.fromisoformat(r["bar_time_utc"]).replace(tzinfo=timezone.utc).timestamp()) \
            if "+" not in r["bar_time_utc"] else int(datetime.fromisoformat(r["bar_time_utc"]).timestamp())
        i = int(np.searchsorted(bar_ts, t))
        if i < len(bar_ts) and bar_ts[i] == t and i + max_hold < len(bar_ts):
            idx.append(i)
            keep.append(r)
    if not keep:
        return 0
    res = simulate(bars, np.array(idx), np.array([r["raw_direction"] for r in keep]),
                   np.array([r["sl_distance"] for r in keep]),
                   np.array([abs(r["tp"] - r["entry"]) / max(r["sl_distance"], 1e-12) for r in keep]), point, max_hold)
    for r, (_, o) in zip(keep, res.iterrows()):
        log.resolve(r["id"], str(o["ea_exit"]), float(o["ea_gross_r"]), float(o["ea_gross_r"] - cost_r))
    return len(keep)
