"""Broker server time -> UTC conversion (Phase 0-B, audit L-1).

MT5 bar/tick/deal timestamps are *server-clock* epochs, not UTC. Each broker
uses a server timezone rule:

* ``NY_CLOSE``: UTC+2 while the US is on standard time, UTC+3 during US DST,
  so that 17:00 New York = 00:00 server and every trading week opens Monday
  00:00. Verified empirically for FTMO-Demo on 2026-11-17: 52 of 53 weeks where
  US and EU DST disagree opened at Monday 00:00 server time.
* ``EET``: UTC+2 / UTC+3 following EU DST dates.
* ``FIXED``: a constant offset (``fixed_offset_hours``).

US DST: second Sunday of March 02:00 local (07:00 UTC) to the first Sunday of
November 02:00 local (06:00 UTC). EU DST: last Sunday of March 01:00 UTC to the
last Sunday of October 01:00 UTC.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import Tuple

import numpy as np

HOUR = 3600


def _nth_sunday(year: int, month: int, n: int) -> datetime:
    d = datetime(year, month, 1, tzinfo=timezone.utc)
    d += timedelta(days=(6 - d.weekday()) % 7)  # first Sunday
    return d + timedelta(weeks=n - 1)


def _last_sunday(year: int, month: int) -> datetime:
    nxt = datetime(year + (month == 12), month % 12 + 1, 1, tzinfo=timezone.utc)
    d = nxt - timedelta(days=1)
    return d - timedelta(days=(d.weekday() + 1) % 7)


@lru_cache(maxsize=256)
def us_dst_window_utc(year: int) -> Tuple[int, int]:
    """(start, end) UTC epochs of US daylight saving time in ``year``."""
    start = _nth_sunday(year, 3, 2) + timedelta(hours=7)
    end = _nth_sunday(year, 11, 1) + timedelta(hours=6)
    return int(start.timestamp()), int(end.timestamp())


@lru_cache(maxsize=256)
def eu_dst_window_utc(year: int) -> Tuple[int, int]:
    """(start, end) UTC epochs of EU summer time in ``year``."""
    start = _last_sunday(year, 3) + timedelta(hours=1)
    end = _last_sunday(year, 10) + timedelta(hours=1)
    return int(start.timestamp()), int(end.timestamp())


@dataclass(frozen=True)
class ServerTimeRule:
    """Timezone rule of one broker's trade server."""

    mode: str = "NY_CLOSE"           # NY_CLOSE | EET | FIXED
    winter_offset_hours: int = 2
    summer_offset_hours: int = 3
    fixed_offset_hours: int = 0

    def offset_seconds_at_utc(self, utc_epoch: np.ndarray) -> np.ndarray:
        """Server offset (seconds) for each UTC epoch."""
        utc_epoch = np.asarray(utc_epoch, dtype=np.int64)
        if self.mode == "FIXED":
            return np.full(utc_epoch.shape, self.fixed_offset_hours * HOUR, dtype=np.int64)
        if self.mode not in ("NY_CLOSE", "EET"):
            raise ValueError(f"Unknown server time mode: {self.mode}")
        window = us_dst_window_utc if self.mode == "NY_CLOSE" else eu_dst_window_utc
        years = (utc_epoch // (365.2425 * 86400) + 1970).astype(np.int64)
        summer = np.zeros(utc_epoch.shape, dtype=bool)
        for y in np.unique(np.concatenate([years - 1, years, years + 1])):
            s, e = window(int(y))
            summer |= (utc_epoch >= s) & (utc_epoch < e)
        off = np.where(summer, self.summer_offset_hours, self.winter_offset_hours) * HOUR
        return off.astype(np.int64)

    def server_to_utc(self, server_epoch: np.ndarray) -> np.ndarray:
        """Convert server-clock epochs to true UTC epochs.

        The DST state is evaluated at ``server - winter_offset``. DST switches
        happen on Sunday mornings when FX is closed, so the guess never sits on
        the wrong side of a switch for a real bar.
        """
        server_epoch = np.asarray(server_epoch, dtype=np.int64)
        guess = server_epoch - self.winter_offset_hours * HOUR
        return server_epoch - self.offset_seconds_at_utc(guess)

    def utc_to_server(self, utc_epoch: np.ndarray) -> np.ndarray:
        utc_epoch = np.asarray(utc_epoch, dtype=np.int64)
        return utc_epoch + self.offset_seconds_at_utc(utc_epoch)


# Known broker rules. Unknown servers must be measured (see verify_weekly_open)
# rather than guessed.
BROKER_RULES = {
    "FTMO-Demo": ServerTimeRule("NY_CLOSE", 2, 3),
    "FTMO-Server": ServerTimeRule("NY_CLOSE", 2, 3),
}


def rule_for_server(server_name: str) -> ServerTimeRule:
    for prefix, rule in BROKER_RULES.items():
        if server_name.startswith(prefix):
            return rule
    raise KeyError(
        f"No server-time rule for '{server_name}'. Measure it with verify_weekly_open() "
        "and add it to data_center.time_utils.BROKER_RULES."
    )


def verify_weekly_open(server_epochs: np.ndarray, rule: ServerTimeRule) -> float:
    """Share of trading weeks whose first bar is 22:00/21:00 UTC Sunday (FX week open in NY time).

    Returns the fraction of weeks consistent with ``rule``. NY_CLOSE brokers should score ~1.0.
    """
    srv = np.sort(np.asarray(server_epochs, dtype=np.int64))
    gaps = np.diff(srv) > 24 * HOUR
    first = srv[1:][gaps]
    if len(first) == 0:
        return float("nan")
    utc = rule.server_to_utc(first)
    # Week open = 17:00 New York = 22:00 UTC (US standard) / 21:00 UTC (US DST)
    us_off = ServerTimeRule("NY_CLOSE", 5, 4).offset_seconds_at_utc(utc)  # NY is UTC-5/-4
    ny_hour = ((utc - us_off) % 86400) // HOUR
    return float(np.mean(ny_hour == 17))


def to_epoch_seconds(ts) -> np.ndarray:
    """UTC epoch seconds for datetimes of ANY resolution (ns, us, ms, s).

    ``astype("int64") // 10**9`` is only correct for nanosecond data; pandas 3 and DuckDB
    return microsecond timestamps, which made that pattern 1000x too small.
    """
    import pandas as pd

    idx = pd.DatetimeIndex(pd.to_datetime(ts, utc=True))
    return idx.as_unit("s").asi8.astype(np.int64)


def bar_is_closed(bar_open_utc_epoch: np.ndarray, timeframe_seconds: int, now_utc_epoch: int) -> np.ndarray:
    """True where the bar [open, open+tf) has fully closed at ``now``."""
    return np.asarray(bar_open_utc_epoch, dtype=np.int64) + int(timeframe_seconds) <= int(now_utc_epoch)
