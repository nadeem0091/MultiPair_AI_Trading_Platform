"""MT5 adapter, health checks, reconciliation and execution quality (Phase 3.4).

* :class:`MT5Adapter` wraps the MetaTrader5 package with timeouts, bounded retries and
  typed exceptions. Tests inject a fake module, so no terminal is needed.
* :func:`health_check` verifies terminal connection, account trade permission and EA
  heartbeat freshness; any failure means *halt new orders and alert*.
* :func:`reconcile` compares broker positions/orders with SQLite intended state on
  every start. It never assumes a clean slate. Orphans are adopted or flattened
  according to ``orphan_policy``; the default only adopts and alerts.
* :class:`ExecutionQuality` records expected vs actual fills and summarises slippage
  per symbol / session; the summary feeds the cost model.
"""
from __future__ import annotations

import concurrent.futures as cf
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

import numpy as np


class MT5Error(RuntimeError):
    pass


class MT5ConnectionError(MT5Error):
    pass


class MT5Timeout(MT5Error):
    pass


class MT5OrderRejected(MT5Error):
    def __init__(self, retcode: int, comment: str) -> None:
        super().__init__(f"order rejected retcode={retcode} {comment}")
        self.retcode, self.comment = retcode, comment


RETRYABLE_RETCODES = {10004, 10020, 10021, 10024, 10031}   # requote, prices changed, off quotes, too many, no connection
TRADE_RETCODE_DONE = {10008, 10009}


class MT5Adapter:
    def __init__(self, mt5_module: Any = None, terminal_path: Optional[str] = None, timeout_s: float = 10.0,
                 retries: int = 3, backoff_s: float = 0.5) -> None:
        if mt5_module is None:
            import MetaTrader5 as mt5_module  # noqa: N813
        self.mt5 = mt5_module
        self.terminal_path = terminal_path
        self.timeout_s, self.retries, self.backoff_s = timeout_s, retries, backoff_s
        self._pool = cf.ThreadPoolExecutor(max_workers=1)

    def _call(self, fn: Callable, *args, **kw):
        fut = self._pool.submit(fn, *args, **kw)
        try:
            return fut.result(timeout=self.timeout_s)
        except cf.TimeoutError as exc:
            raise MT5Timeout(f"{getattr(fn, '__name__', fn)} timed out after {self.timeout_s}s") from exc

    def connect(self) -> None:
        for attempt in range(self.retries):
            ok = self._call(self.mt5.initialize, path=self.terminal_path) if self.terminal_path else self._call(self.mt5.initialize)
            if ok:
                return
            time.sleep(self.backoff_s * (2 ** attempt))
        raise MT5ConnectionError(f"initialize failed: {self.mt5.last_error()}")

    def account(self):
        info = self._call(self.mt5.account_info)
        if info is None:
            raise MT5ConnectionError(f"account_info None: {self.mt5.last_error()}")
        return info

    def terminal(self):
        info = self._call(self.mt5.terminal_info)
        if info is None:
            raise MT5ConnectionError("terminal_info None")
        return info

    def positions(self) -> list:
        return list(self._call(self.mt5.positions_get) or [])

    def orders(self) -> list:
        return list(self._call(self.mt5.orders_get) or [])

    def send(self, request: Dict[str, Any]):
        """order_send with retry on transient retcodes; raises MT5OrderRejected otherwise."""
        last = None
        for attempt in range(self.retries):
            res = self._call(self.mt5.order_send, request)
            if res is None:
                last = MT5ConnectionError(f"order_send None: {self.mt5.last_error()}")
            elif int(res.retcode) in TRADE_RETCODE_DONE:
                return res
            elif int(res.retcode) in RETRYABLE_RETCODES:
                last = MT5OrderRejected(int(res.retcode), str(getattr(res, "comment", "")))
            else:
                raise MT5OrderRejected(int(res.retcode), str(getattr(res, "comment", "")))
            time.sleep(self.backoff_s * (2 ** attempt))
        raise last  # type: ignore[misc]


@dataclass
class HealthReport:
    ok: bool
    problems: List[str]
    checked_utc: str


def health_check(adapter: MT5Adapter, ea_heartbeat: Dict[str, Any], max_heartbeat_age_s: int = 30) -> HealthReport:
    problems = []
    try:
        if not bool(adapter.terminal().connected):
            problems.append("TERMINAL_DISCONNECTED")
        if not bool(adapter.account().trade_allowed):
            problems.append("ACCOUNT_TRADING_DISABLED")
    except MT5Error as exc:
        problems.append(f"MT5_UNREACHABLE: {exc}")
    age = ea_heartbeat.get("ea_heartbeat_age_sec")
    if not ea_heartbeat.get("ea_connected") or (age is not None and age > max_heartbeat_age_s):
        problems.append(f"EA_HEARTBEAT_STALE ({age}s)")
    return HealthReport(not problems, problems, datetime.now(timezone.utc).isoformat())


@dataclass
class ReconciliationResult:
    matched: List[str] = field(default_factory=list)
    orphans_on_broker: List[int] = field(default_factory=list)       # broker positions with no intent
    missing_on_broker: List[str] = field(default_factory=list)       # intended FILLED but not at broker
    unprotected: List[int] = field(default_factory=list)             # broker positions without SL
    actions: List[str] = field(default_factory=list)

    @property
    def clean(self) -> bool:
        return not (self.orphans_on_broker or self.missing_on_broker or self.unprotected)


def reconcile(broker_positions: list, intended_open: List[Dict[str, Any]], magic_min: int = 960000,
              magic_max: int = 969999, orphan_policy: str = "ADOPT_AND_ALERT") -> ReconciliationResult:
    """Compare broker state with intended state. Pure function: actions are returned, not executed."""
    res = ReconciliationResult()
    ours = [p for p in broker_positions if magic_min <= int(p.magic) <= magic_max]
    by_comment = {str(p.comment): p for p in ours}
    matched_tickets = set()
    for o in intended_open:
        sid = str(o["signal_id"])
        hit = next((p for c, p in by_comment.items() if len(c) >= 20 and sid.startswith(c)), None)
        if hit is None and o.get("broker_ticket"):
            hit = next((p for p in ours if int(p.ticket) == int(o["broker_ticket"])), None)
        if hit is not None:
            res.matched.append(sid)
            matched_tickets.add(int(hit.ticket))
        elif o.get("state") in ("FILLED", "PARTIALLY_FILLED", "SENT_TO_BROKER"):
            res.missing_on_broker.append(sid)
            res.actions.append(f"MARK_RECONCILIATION_REQUIRED {sid}")
    for p in ours:
        if float(p.sl) == 0.0:
            res.unprotected.append(int(p.ticket))
            res.actions.append(f"CLOSE_UNPROTECTED {int(p.ticket)}")
        if int(p.ticket) not in matched_tickets:
            res.orphans_on_broker.append(int(p.ticket))
            res.actions.append(f"{'FLATTEN' if orphan_policy == 'FLATTEN' else 'ADOPT'}_ORPHAN {int(p.ticket)}")
    return res


class ExecutionQuality:
    def __init__(self) -> None:
        self.rows: List[Dict[str, Any]] = []

    def record(self, symbol: str, direction: str, expected_price: float, fill_price: float, pip_size: float,
               ts_utc: datetime, rejected: bool = False) -> None:
        sign = 1 if direction == "BUY" else -1
        slip = sign * (fill_price - expected_price) / pip_size if not rejected else np.nan   # >0 = worse for us
        h = ts_utc.hour
        session = "LDN_NY" if 12 <= h < 16 else "LONDON" if 7 <= h < 12 else "NY" if 16 <= h < 21 else "ASIA"
        self.rows.append({"symbol": symbol, "session": session, "slippage_pips": slip, "rejected": rejected})

    def summary(self) -> Dict[str, Dict[str, float]]:
        out: Dict[str, Dict[str, float]] = {}
        for key in {(r["symbol"], r["session"]) for r in self.rows}:
            rs = [r for r in self.rows if (r["symbol"], r["session"]) == key]
            s = np.array([r["slippage_pips"] for r in rs if not r["rejected"]], float)
            out[f"{key[0]}|{key[1]}"] = {"n": len(rs), "reject_rate": float(np.mean([r["rejected"] for r in rs])),
                                         "mean_slippage_pips": float(np.nanmean(s)) if len(s) else float("nan"),
                                         "p95_slippage_pips": float(np.nanquantile(s, 0.95)) if len(s) else float("nan")}
        return out
