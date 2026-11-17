"""Live trading state in SQLite (OLTP), separate from research DuckDB (OLAP).

* Order lifecycle state machine with every transition persisted (Phase 3.4).
* Account and position snapshots for reconciliation.
* Append-only audit log, enforced by SQLite triggers (Phase 4.3): it must answer
  "why did this trade happen?" months later.
* One connection guarded by a lock = a single controlled writer. WAL mode lets
  readers (GUI, reports) work while the trading loop writes.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

STATE_DB = os.path.join("database", "live_state.sqlite")

CREATED, RECEIVED, VALIDATED, SENT = "CREATED", "RECEIVED", "VALIDATED", "SENT_TO_BROKER"
PARTIAL, FILLED, CLOSED = "PARTIALLY_FILLED", "FILLED", "CLOSED"
REJECTED, EXPIRED, CANCELLED, FAILED, RECON = "REJECTED", "EXPIRED", "CANCELLED", "FAILED", "RECONCILIATION_REQUIRED"

ALLOWED: Dict[str, set] = {
    CREATED: {RECEIVED, VALIDATED, REJECTED, EXPIRED, CANCELLED, FAILED},
    RECEIVED: {VALIDATED, REJECTED, EXPIRED, CANCELLED, FAILED},
    VALIDATED: {SENT, REJECTED, EXPIRED, CANCELLED, FAILED},
    SENT: {PARTIAL, FILLED, REJECTED, FAILED, RECON},
    PARTIAL: {FILLED, CANCELLED, FAILED, RECON},
    FILLED: {CLOSED, RECON},
    RECON: {FILLED, CLOSED, CANCELLED, FAILED},
    CLOSED: set(), REJECTED: set(), EXPIRED: set(), CANCELLED: set(), FAILED: set(),
}
TERMINAL = {k for k, v in ALLOWED.items() if not v}


class InvalidTransition(RuntimeError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS orders (
    signal_id TEXT PRIMARY KEY, execution_id TEXT, schema_version INTEGER, symbol TEXT, side TEXT,
    volume REAL, entry REAL, sl REAL, tp REAL, max_spread REAL, max_deviation REAL, risk_amount REAL,
    account_profile TEXT, strategy_version TEXT, model_version TEXT, created_utc TEXT, expires_utc TEXT,
    state TEXT NOT NULL, broker_ticket INTEGER, updated_utc TEXT
);
CREATE TABLE IF NOT EXISTS order_transitions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, signal_id TEXT, from_state TEXT, to_state TEXT, reason TEXT, utc TEXT
);
CREATE TABLE IF NOT EXISTS account_snapshots (
    utc TEXT, login INTEGER, balance REAL, equity REAL, margin REAL, free_margin REAL, day_start_balance REAL
);
CREATE TABLE IF NOT EXISTS positions_snapshot (
    utc TEXT, ticket INTEGER, symbol TEXT, side TEXT, volume REAL, price_open REAL, sl REAL, tp REAL,
    magic INTEGER, comment TEXT
);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp_utc TEXT, correlation_id TEXT, signal_id TEXT, symbol TEXT,
    features_hash TEXT, model_version TEXT, regime TEXT, gates_json TEXT, risk_decision TEXT,
    order_ticket INTEGER, fill_price REAL, slippage REAL, final_r REAL, event TEXT
);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_log
    BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_log
    BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
"""


class LiveStateStore:
    def __init__(self, path: str = STATE_DB) -> None:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self.path = path
        self._lock = threading.Lock()
        self._con = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._con.row_factory = sqlite3.Row
        self._con.executescript(SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._con.close()

    # -------------------------------------------------------------- orders
    def create_order(self, cmd: Dict[str, Any]) -> None:
        cols = ["signal_id", "execution_id", "schema_version", "symbol", "side", "volume", "entry", "sl", "tp",
                "max_spread", "max_deviation", "risk_amount", "account_profile", "strategy_version",
                "model_version", "created_utc", "expires_utc"]
        vals = [cmd.get(c) for c in cols]
        with self._lock:
            try:
                self._con.execute(
                    f"INSERT INTO orders ({','.join(cols)}, state, updated_utc) VALUES ({','.join('?' * len(cols))}, ?, ?)",
                    vals + [CREATED, _now()])
            except sqlite3.IntegrityError as exc:
                raise InvalidTransition(f"Duplicate signal_id {cmd.get('signal_id')}: idempotency violation") from exc
            self._con.execute("INSERT INTO order_transitions (signal_id, from_state, to_state, reason, utc) VALUES (?,?,?,?,?)",
                              (cmd["signal_id"], None, CREATED, "created", _now()))

    def transition(self, signal_id: str, to_state: str, reason: str = "", broker_ticket: Optional[int] = None) -> str:
        with self._lock:
            row = self._con.execute("SELECT state FROM orders WHERE signal_id=?", (signal_id,)).fetchone()
            if row is None:
                raise InvalidTransition(f"Unknown signal_id {signal_id}")
            cur = row["state"]
            if to_state not in ALLOWED.get(cur, set()):
                raise InvalidTransition(f"{signal_id}: {cur} -> {to_state} not allowed")
            self._con.execute("BEGIN")
            self._con.execute("UPDATE orders SET state=?, updated_utc=?, broker_ticket=COALESCE(?, broker_ticket) WHERE signal_id=?",
                              (to_state, _now(), broker_ticket, signal_id))
            self._con.execute("INSERT INTO order_transitions (signal_id, from_state, to_state, reason, utc) VALUES (?,?,?,?,?)",
                              (signal_id, cur, to_state, reason, _now()))
            self._con.execute("COMMIT")
            return cur

    def order(self, signal_id: str) -> Optional[Dict[str, Any]]:
        r = self._con.execute("SELECT * FROM orders WHERE signal_id=?", (signal_id,)).fetchone()
        return dict(r) if r else None

    def open_orders(self) -> List[Dict[str, Any]]:
        q = f"SELECT * FROM orders WHERE state NOT IN ({','.join('?' * len(TERMINAL))})"
        return [dict(r) for r in self._con.execute(q, tuple(TERMINAL)).fetchall()]

    def transitions(self, signal_id: str) -> List[Dict[str, Any]]:
        return [dict(r) for r in self._con.execute(
            "SELECT * FROM order_transitions WHERE signal_id=? ORDER BY id", (signal_id,)).fetchall()]

    # -------------------------------------------------------------- snapshots
    def snapshot_account(self, login: int, balance: float, equity: float, margin: float, free_margin: float,
                         day_start_balance: Optional[float]) -> None:
        with self._lock:
            self._con.execute("INSERT INTO account_snapshots VALUES (?,?,?,?,?,?,?)",
                              (_now(), login, balance, equity, margin, free_margin, day_start_balance))

    def snapshot_positions(self, positions: List[Dict[str, Any]]) -> None:
        now = _now()
        with self._lock:
            self._con.executemany("INSERT INTO positions_snapshot VALUES (?,?,?,?,?,?,?,?,?,?)",
                                  [(now, p["ticket"], p["symbol"], p["side"], p["volume"], p["price_open"],
                                    p.get("sl"), p.get("tp"), p.get("magic"), p.get("comment")) for p in positions])

    # -------------------------------------------------------------- audit
    def audit(self, event: str, **kw: Any) -> None:
        gates = kw.get("gates")
        with self._lock:
            self._con.execute(
                "INSERT INTO audit_log (timestamp_utc, correlation_id, signal_id, symbol, features_hash, model_version, "
                "regime, gates_json, risk_decision, order_ticket, fill_price, slippage, final_r, event) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (_now(), kw.get("correlation_id"), kw.get("signal_id"), kw.get("symbol"), kw.get("features_hash"),
                 kw.get("model_version"), kw.get("regime"), json.dumps(gates) if gates is not None else None,
                 kw.get("risk_decision"), kw.get("order_ticket"), kw.get("fill_price"), kw.get("slippage"),
                 kw.get("final_r"), event))

    def audit_trail(self, signal_id: str) -> List[Dict[str, Any]]:
        return [dict(r) for r in self._con.execute(
            "SELECT * FROM audit_log WHERE signal_id=? ORDER BY id", (signal_id,)).fetchall()]
