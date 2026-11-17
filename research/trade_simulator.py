"""Execution-realistic outcome simulation for candidate trades (Phase 0-C / 1.2).

For each candidate (signal on closed bar ``i``) the trade fills at the open of bar
``i+1``; SL/TP keep the signal's distance from the fill. Two exit policies:

* ``fixed``: original SL and TP (RR), time exit at the close of the last bar.
* ``ea``: the live EA's management. Break-even (fill + 5 points) after +1R,
  50% partial close at +1.5R, the rest to TP, BE or time exit.

Conservative rules (never assume the favourable path):
* A bar that opens beyond the stop fills at the open (gap/weekend slippage).
* SL and TP in the same bar: resolved with M1 bars inside that bar when available;
  same M1 bar, or no M1 -> stop first.
* EA policy: in the bar that reaches +1R the original stop stays active; a bar
  touching BE and a profit level counts as BE first.
Prices are bid OHLC; spread, slippage, commission and swap are charged through
``backtester.cost_model`` as Cost_R.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import numpy as np
import pandas as pd

from data_center.time_utils import to_epoch_seconds

NONE = 10**9


@dataclass
class Bars:
    ts: np.ndarray       # bar open, UTC epoch seconds
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    tf_seconds: int

    @classmethod
    def from_frame(cls, df: pd.DataFrame, tf_seconds: int, ts_col: str = "ts_utc") -> "Bars":
        return cls(to_epoch_seconds(df[ts_col]),
                   df["open"].to_numpy(float), df["high"].to_numpy(float), df["low"].to_numpy(float),
                   df["close"].to_numpy(float), tf_seconds)


def _first(mask: np.ndarray) -> np.ndarray:
    """Index of the first True per row, NONE if none."""
    any_ = mask.any(axis=1)
    return np.where(any_, mask.argmax(axis=1), NONE)


def _m1_first_touch(m1: Optional[Bars], start: int, end: int, is_buy: bool, sl: float, tp: float) -> str:
    """Which level M1 bars inside [start, end) touch first: 'SL', 'TP' (ties and missing data -> 'SL')."""
    if m1 is None:
        return "SL"
    a, b = np.searchsorted(m1.ts, start), np.searchsorted(m1.ts, end)
    for k in range(a, b):
        hit_sl = m1.low[k] <= sl if is_buy else m1.high[k] >= sl
        hit_tp = m1.high[k] >= tp if is_buy else m1.low[k] <= tp
        if hit_sl:
            return "SL"
        if hit_tp:
            return "TP"
    return "SL"


def simulate(bars: Bars, bar_idx: np.ndarray, direction: np.ndarray, sl_dist: np.ndarray, rr: np.ndarray,
             point: float, max_hold: int = 32, m1: Optional[Bars] = None, chunk: int = 40000) -> pd.DataFrame:
    """Outcomes for every candidate. Candidates without ``max_hold`` future bars are marked incomplete."""
    n = len(bars.ts)
    out = []
    for s in range(0, len(bar_idx), chunk):
        out.append(_simulate_chunk(bars, n, bar_idx[s:s + chunk], direction[s:s + chunk], sl_dist[s:s + chunk],
                                   rr[s:s + chunk], point, max_hold, m1))
    if not out:
        return pd.DataFrame()
    return pd.concat(out, ignore_index=True)


def _simulate_chunk(bars, n, bi, direction, sl_dist, rr, point, H, m1) -> pd.DataFrame:
    bi = np.asarray(bi, dtype=np.int64)
    sign = np.where(np.asarray(direction) == "BUY", 1.0, -1.0)
    D = np.asarray(sl_dist, float)
    RR = np.asarray(rr, float)
    complete = bi + H < n
    entry_bar = np.minimum(bi + 1, n - 1)
    fill = bars.open[entry_bar]
    cols = np.minimum(entry_bar[:, None] + np.arange(H)[None, :], n - 1)
    hi, lo, op, cl = bars.high[cols], bars.low[cols], bars.open[cols], bars.close[cols]
    # Favourable / adverse extreme of each bar, expressed in R from the fill
    fav = np.where(sign[:, None] > 0, hi - fill[:, None], fill[:, None] - lo) / D[:, None]
    adv = np.where(sign[:, None] > 0, fill[:, None] - lo, hi - fill[:, None]) / D[:, None]
    open_r = sign[:, None] * (op - fill[:, None]) / D[:, None]
    close_r = sign[:, None] * (cl - fill[:, None]) / D[:, None]

    t_sl = _first(adv >= 1.0)
    t_tp = _first(fav >= RR[:, None])
    rows = np.arange(len(bi))

    def gap_r(t: np.ndarray, level_r: np.ndarray, stop: bool) -> np.ndarray:
        """Fill at the bar open when the bar opens beyond the level (t > 0 only; t=0 is the fill bar)."""
        tt = np.minimum(t, H - 1)
        o = open_r[rows, tt]
        if stop:
            return np.where((t > 0) & (o < level_r), o, level_r)
        return np.where((t > 0) & (o > level_r), o, level_r)

    # ---------------- fixed policy ----------------
    tie = (t_sl == t_tp) & (t_sl < NONE)
    tp_wins_tie = np.zeros(len(bi), dtype=bool)
    for k in np.nonzero(tie)[0]:
        j = entry_bar[k] + t_sl[k]
        is_buy = sign[k] > 0
        sl_p = fill[k] - sign[k] * D[k]
        tp_p = fill[k] + sign[k] * D[k] * RR[k]
        tp_wins_tie[k] = _m1_first_touch(m1, int(bars.ts[j]), int(bars.ts[j]) + bars.tf_seconds, is_buy, sl_p, tp_p) == "TP"
    sl_first = (t_sl < t_tp) | (tie & ~tp_wins_tie)
    tp_first = (t_tp < t_sl) | (tie & tp_wins_tie)
    fixed_r = np.where(sl_first, gap_r(t_sl, -np.ones_like(D), True),
                       np.where(tp_first, gap_r(t_tp, RR, False), close_r[:, H - 1]))
    fixed_exit = np.where(sl_first, "SL", np.where(tp_first, "TP", "TIME"))
    fixed_bars = np.where(sl_first, t_sl, np.where(tp_first, t_tp, H - 1))

    # ---------------- EA policy ----------------
    be_r = 5.0 * point / D
    t_trig = _first(fav >= 1.0)
    t_part = _first(fav >= 1.5)
    jidx = np.arange(H)[None, :]
    after_trig = jidx > np.where(t_trig < NONE, t_trig, H)[:, None]
    t_be = _first(after_trig & (adv >= -be_r[:, None]))            # price back to fill + 5 points
    stopped = (t_sl < NONE) & (t_sl <= t_trig)                       # same bar as trigger -> stop (conservative)
    took_partial = ~stopped & (t_part < NONE) & (t_part < t_be)
    rem_frac = np.where(took_partial, 0.5, 1.0)
    rem_tp_first = ~stopped & (t_tp < t_be)                          # tie with BE -> BE
    rem_r = np.where(rem_tp_first, gap_r(t_tp, RR, False),
                     np.where(t_be < NONE, be_r, close_r[:, H - 1]))
    ea_r = np.where(stopped, gap_r(t_sl, -np.ones_like(D), True), np.where(took_partial, 0.75, 0.0) + rem_frac * rem_r)
    ea_exit = np.where(stopped, "SL", np.where(rem_tp_first, "TP", np.where(t_be < NONE, "BE", "TIME")))
    ea_bars = np.where(stopped, t_sl, np.where(rem_tp_first, t_tp, np.where(t_be < NONE, t_be, H - 1)))

    # Excursions over the fixed-policy life of the trade (for exit research)
    life = jidx <= fixed_bars[:, None]
    mfe = np.where(life, fav, -np.inf).max(axis=1)
    mae = np.where(life, adv, -np.inf).max(axis=1)

    exit_bar = np.minimum(entry_bar + fixed_bars, n - 1)
    ea_exit_bar = np.minimum(entry_bar + ea_bars, n - 1)
    return pd.DataFrame({
        "complete": complete, "entry_ts": bars.ts[entry_bar], "fill_price": fill,
        "fixed_gross_r": fixed_r, "fixed_exit": fixed_exit, "fixed_exit_ts": bars.ts[exit_bar] + bars.tf_seconds,
        "fixed_bars_held": fixed_bars + 1, "same_bar_tie": tie, "tie_resolved_tp": tp_wins_tie,
        "ea_gross_r": ea_r, "ea_exit": ea_exit, "ea_exit_ts": bars.ts[ea_exit_bar] + bars.tf_seconds,
        "ea_partial": took_partial, "mfe_r": mfe, "mae_r": mae,
    })
