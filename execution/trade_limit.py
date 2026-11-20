"""Max trades per day, per account (your setting; 0 = no limit).

Every entry this account sends to its AI bridge EA (AI scan signals, lab strategies, COPY trades
and routed EA strategies) passes ``autopilot.publish_signals``. That path asks ``allow(n)`` how many
of ``n`` signals may still go out today, and calls ``record(k)`` for the ones the bridge accepted.
When the limit is used up, the rest wait for the next day (they are dropped, not queued: a signal
is only valid on its own candle).

The day is the prop-firm trading day (Europe/Prague midnight, which is FTMO's daily-loss reset),
the same for every account. The counter is ``database/trades_today.json`` in the account's folder.
"""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timezone
from typing import Any, Dict, Optional

COUNTER = os.path.join("database", "trades_today.json")
_LOCK = threading.Lock()


def trading_day(now: Optional[datetime] = None) -> str:
    now = now or datetime.now(timezone.utc)
    try:
        from zoneinfo import ZoneInfo
        return now.astimezone(ZoneInfo("Europe/Prague")).strftime("%Y-%m-%d")
    except Exception:  # noqa: BLE001 - no tz database: UTC day
        return now.strftime("%Y-%m-%d")


def _read(path: str) -> Dict[str, Any]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def used_today(path: str = COUNTER, now: Optional[datetime] = None) -> int:
    d = _read(path)
    return int(d.get("count", 0)) if d.get("day") == trading_day(now) else 0


def limit(state=None) -> int:
    if state is None:
        from execution.autopilot import AutopilotState
        state = AutopilotState.load()
    return max(0, int(getattr(state, "max_trades_per_day", 0) or 0))


def allow(n: int, state=None, path: str = COUNTER, now: Optional[datetime] = None) -> int:
    """How many of ``n`` new entries may still be sent today."""
    lim = limit(state)
    if lim <= 0:
        return n
    return max(0, min(n, lim - used_today(path, now)))


def record(k: int, path: str = COUNTER, now: Optional[datetime] = None) -> int:
    """Add ``k`` sent entries to today's count. Returns the new count."""
    if k <= 0:
        return used_today(path, now)
    with _LOCK:
        day = trading_day(now)
        d = _read(path)
        count = (int(d.get("count", 0)) if d.get("day") == day else 0) + k
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            json.dump({"day": day, "count": count, "updated_utc": datetime.now(timezone.utc).isoformat()}, f)
        os.replace(path + ".tmp", path)
        return count
