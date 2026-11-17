"""Per-broker trading cost model expressed in R (Phase 0-B).

``Cost_R = (spread + slippage) / SL_distance + commission / risk_per_lot - swap / risk_per_lot``

* spread: the historical bar spread at entry (``spread_points``); bars with a zero
  spread use the profile fallback for the asset class; widened by
  ``rollover_spread_mult`` inside the rollover window.
* slippage: market slippage on entry, plus stop slippage when the exit is a stop.
* commission: round-turn USD per lot, converted with the quote->USD rate at entry.
* swap: per night held (17:00 New York rollovers), x3 on the broker's triple-swap
  day. A positive swap is a credit and lowers the cost.

News-window widening needs an economic calendar (Phase 3.3) and is not applied yet.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Dict, Optional

import numpy as np
import pandas as pd

from core.symbol_registry import SymbolSpec
from data_center.time_utils import ServerTimeRule

COST_PROFILES_PATH = os.path.join("config", "cost_profiles.yaml")
_NY = ServerTimeRule("NY_CLOSE", -5, -4)   # New York offset from UTC (-5 standard, -4 DST)


@dataclass(frozen=True)
class CostProfile:
    name: str
    commission_per_lot_rt_usd: float
    slippage_pips_market: float
    slippage_pips_stop: float
    rollover_start_hour_utc: int
    rollover_end_hour_utc: int
    rollover_spread_mult: float
    news_spread_mult: float
    fallback_spread_pips: Dict[str, float]


def load_cost_profile(name: str, path: str = COST_PROFILES_PATH) -> CostProfile:
    import yaml

    with open(path, "r", encoding="utf-8-sig") as f:
        raw = yaml.safe_load(f)[name]
    lo, hi = raw["rollover_window_utc"]
    return CostProfile(
        name=name, commission_per_lot_rt_usd=float(raw["commission_per_lot_rt_usd"]),
        slippage_pips_market=float(raw["slippage_pips_market"]), slippage_pips_stop=float(raw["slippage_pips_stop"]),
        rollover_start_hour_utc=int(lo), rollover_end_hour_utc=int(hi),
        rollover_spread_mult=float(raw["rollover_spread_mult"]), news_spread_mult=float(raw["news_spread_mult"]),
        fallback_spread_pips={k: float(v) for k, v in raw["fallback_spread_pips"].items()},
    )


def rollover_counts(entry_utc: np.ndarray, exit_utc: np.ndarray, triple_weekday_mt5: int = 3) -> np.ndarray:
    """Swap nights between entry and exit (epoch seconds), counting the triple-swap rollover as 3.

    A rollover happens at 17:00 New York each day. ``triple_weekday_mt5`` uses MT5's
    numbering (0 = Sunday ... 3 = Wednesday).
    """
    e = np.asarray(entry_utc, dtype=np.int64)
    x = np.asarray(exit_utc, dtype=np.int64)
    # NY-day index whose boundary is 17:00 NY: rollover k sits at the end of NY trading day k
    k_e = (e + _NY.offset_seconds_at_utc(e) - 17 * 3600) // 86400
    k_x = (x + _NY.offset_seconds_at_utc(x) - 17 * 3600) // 86400
    nights = np.maximum(k_x - k_e, 0)
    # Crossing the 17:00-NY rollover on NY date D moves the index from D-1 to D, so rollover k is on epoch-day k.
    py_triple = (triple_weekday_mt5 - 1) % 7          # MT5 Wed(3) -> Python Wed(2)
    # weekday (Mon=0) of epoch-day d is (d + 3) % 7 because 1970-01-01 was a Thursday

    def count_upto(n: np.ndarray) -> np.ndarray:      # days d in [0, n] with weekday == py_triple
        first = (py_triple - 3) % 7
        return np.where(n >= first, (n - first) // 7 + 1, 0)

    triples = count_upto(k_x) - count_upto(k_e)        # rollovers k in (k_e, k_x], on epoch-day k
    return nights + 2 * triples


def trade_cost_r(
    spec: SymbolSpec,
    profile: CostProfile,
    entry_utc: np.ndarray,
    exit_utc: np.ndarray,
    direction: np.ndarray,
    sl_dist_price: np.ndarray,
    spread_points: np.ndarray,
    exit_is_stop: np.ndarray,
    quote_to_usd: np.ndarray,
) -> pd.DataFrame:
    """Vectorised cost of each trade, in R. Returns the components and ``cost_r``."""
    sl = np.asarray(sl_dist_price, dtype=float)
    e = np.asarray(entry_utc, dtype=np.int64)
    hour = (e % 86400) // 3600
    in_roll = (hour >= profile.rollover_start_hour_utc) & (hour < profile.rollover_end_hour_utc)

    fallback = profile.fallback_spread_pips.get(spec.asset_class, 2.0) * spec.pip_size
    spread = np.asarray(spread_points, dtype=float) * spec.point
    spread = np.where(spread > 0, spread, fallback)
    spread = np.where(in_roll, spread * profile.rollover_spread_mult, spread)

    slip = (profile.slippage_pips_market + np.where(np.asarray(exit_is_stop, bool), profile.slippage_pips_stop, 0.0)) * spec.pip_size

    risk_per_lot_quote = sl * spec.contract_size
    q2u = np.asarray(quote_to_usd, dtype=float)
    commission_r = profile.commission_per_lot_rt_usd / np.maximum(risk_per_lot_quote * q2u, 1e-12)

    nights = rollover_counts(e, exit_utc, spec.swap_rollover3days)
    is_buy = np.asarray(direction) == "BUY"
    if spec.swap_mode == 1:
        swap_pts = np.where(is_buy, spec.swap_long, spec.swap_short)
        swap_quote = swap_pts * spec.point * spec.contract_size * nights
    else:
        swap_quote = np.zeros_like(sl)
    swap_r = swap_quote / np.maximum(risk_per_lot_quote, 1e-12)   # credit if > 0

    spread_r = spread / sl
    slip_r = slip / sl
    return pd.DataFrame({
        "spread_r": spread_r, "slippage_r": slip_r, "commission_r": commission_r,
        "swap_r": swap_r, "nights": nights,
        "cost_r": spread_r + slip_r + commission_r - swap_r,
    })


def quote_to_usd_rate(quote_ccy: str, ts_utc: pd.Series, h1_close: Optional[Dict[str, pd.Series]] = None) -> np.ndarray:
    """Quote-currency -> USD rate at each timestamp, from H1 closes of the USD pair (as-of, past only).

    ``h1_close`` maps symbol -> close Series indexed by UTC bar open; the bar used is
    the last one that *closed* at or before ``ts`` (no look-ahead).
    """
    if quote_ccy == "USD":
        return np.ones(len(ts_utc))
    if h1_close is None:
        raise ValueError("h1_close required for non-USD quote currencies")
    direct, inverse = f"{quote_ccy}USD", f"USD{quote_ccy}"
    if direct in h1_close:
        s, inv = h1_close[direct], False
    elif inverse in h1_close:
        s, inv = h1_close[inverse], True
    else:
        raise KeyError(f"No USD pair for {quote_ccy}")
    closes = pd.DataFrame({"close_time": (pd.DatetimeIndex(s.index) + pd.Timedelta(hours=1)).as_unit("ns"),
                           "rate": s.to_numpy()}).sort_values("close_time")
    q = pd.DataFrame({"ts": pd.DatetimeIndex(pd.to_datetime(ts_utc, utc=True)).as_unit("ns")}).reset_index()
    m = pd.merge_asof(q.sort_values("ts"), closes, left_on="ts", right_on="close_time", direction="backward")
    m = m.sort_values("index")
    rate = m["rate"].bfill().to_numpy(dtype=float)
    return 1.0 / rate if inv else rate
