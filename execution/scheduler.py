"""Closed-candle, exactly-once scheduler (Phase 4.4).

Each (symbol, timeframe, bar_open_utc) is evaluated **once**, and only after the bar
closed. The key is persisted in SQLite, so a restart never re-evaluates (or
double-trades) a bar. A handler that raises leaves the bar unprocessed, so it is
retried on the next tick.
"""
from __future__ import annotations

import os
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Callable, Dict, Iterable, List, Optional, Tuple

STATE_DB = os.path.join("database", "live_state.sqlite")
TF_SECONDS = {"M1": 60, "M5": 300, "M15": 900, "M30": 1800, "H1": 3600, "H4": 14400, "D1": 86400}


def last_closed_bar_open(now_utc_epoch: int, tf: str) -> int:
    """Open time (UTC epoch) of the most recent fully closed bar of ``tf`` at ``now``."""
    s = TF_SECONDS[tf]
    return (now_utc_epoch // s) * s - s


class ClosedCandleScheduler:
    def __init__(self, path: str = STATE_DB) -> None:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self._con = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._con.execute("PRAGMA journal_mode=WAL")
        self._con.execute("CREATE TABLE IF NOT EXISTS processed_bars (symbol TEXT, timeframe TEXT, bar_open_utc INTEGER, "
                          "processed_utc TEXT, PRIMARY KEY (symbol, timeframe, bar_open_utc))")
        self._lock = threading.Lock()

    def is_processed(self, symbol: str, tf: str, bar_open: int) -> bool:
        return self._con.execute("SELECT 1 FROM processed_bars WHERE symbol=? AND timeframe=? AND bar_open_utc=?",
                                 (symbol, tf, int(bar_open))).fetchone() is not None

    def run_once(self, pairs: Iterable[Tuple[str, str]], handler: Callable[[str, str, int], None],
                 now_utc_epoch: Optional[int] = None,
                 latest_bar_open: Optional[Callable[[str, str], Optional[int]]] = None) -> List[Tuple[str, str, int]]:
        """Run ``handler(symbol, tf, bar_open)`` for each pair whose last closed bar is new.

        ``latest_bar_open`` (optional) returns the newest *closed* bar the data source actually has;
        the scheduler waits if the data has not caught up yet, so it never evaluates a stale bar.
        """
        now = int(now_utc_epoch if now_utc_epoch is not None else datetime.now(timezone.utc).timestamp())
        done: List[Tuple[str, str, int]] = []
        for sym, tf in pairs:
            bar = last_closed_bar_open(now, tf)
            if latest_bar_open is not None:
                have = latest_bar_open(sym, tf)
                if have is None or have < bar:
                    continue
            with self._lock:
                if self.is_processed(sym, tf, bar):
                    continue
                handler(sym, tf, bar)
                try:
                    self._con.execute("INSERT INTO processed_bars VALUES (?,?,?,?)",
                                      (sym, tf, bar, datetime.now(timezone.utc).isoformat()))
                except sqlite3.IntegrityError:
                    pass
            done.append((sym, tf, bar))
        return done

    def stats(self) -> Dict[str, int]:
        rows = self._con.execute("SELECT timeframe, COUNT(*) FROM processed_bars GROUP BY 1").fetchall()
        return dict(rows)
