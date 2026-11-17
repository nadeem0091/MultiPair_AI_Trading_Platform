"""Ingest data-quality checks with quarantine instead of deletion (Phase 0-B).

Hard errors move a bar to quarantine. Warnings keep the bar but record a flag
so research code can decide, e.g. a zero spread is replaced by the cost model.
"""
from __future__ import annotations

from typing import Dict, Tuple

import numpy as np
import pandas as pd

from data_center.time_utils import to_epoch_seconds

HARD_FLAGS = ("DUPLICATE_TIME", "NONPOSITIVE_PRICE", "OHLC_INCONSISTENT", "NEGATIVE_SPREAD",
              "PRICE_SPIKE", "WEEKEND_BAR", "STALE_FLAT_RUN")
WARN_FLAGS = ("ZERO_SPREAD", "LOW_TICK_VOLUME")


def _rolling_median_range(high: np.ndarray, low: np.ndarray, window: int = 100) -> np.ndarray:
    rng = pd.Series(high - low)
    med = rng.rolling(window, min_periods=20).median().shift(1)  # past bars only
    return med.bfill().to_numpy()


def check_ohlc(df: pd.DataFrame, spike_mult: float = 25.0, stale_run: int = 5) -> Tuple[pd.DataFrame, pd.DataFrame, Dict[str, int]]:
    """Split ``df`` into (clean, quarantine, counts).

    ``df`` needs: ``ts_utc`` (tz-aware UTC), open, high, low, close, tick_volume, spread_points.
    The clean frame gets a ``quality_flags`` column ("" or comma-joined warnings);
    the quarantine frame gets ``quarantine_reason``.
    """
    d = df.sort_values("ts_utc", kind="mergesort").reset_index(drop=True)
    n = len(d)
    reasons = np.full(n, "", dtype=object)

    def mark(mask: np.ndarray, flag: str) -> None:
        idx = np.where(mask & (reasons == ""))[0]
        reasons[idx] = flag

    o, h, lo, c = (d[k].to_numpy(dtype=float) for k in ("open", "high", "low", "close"))
    mark(d["ts_utc"].duplicated(keep="first").to_numpy(), "DUPLICATE_TIME")
    mark((o <= 0) | (h <= 0) | (lo <= 0) | (c <= 0), "NONPOSITIVE_PRICE")
    mark((h < lo - 1e-12) | (h < np.maximum(o, c) - 1e-12) | (lo > np.minimum(o, c) + 1e-12), "OHLC_INCONSISTENT")
    mark(d["spread_points"].to_numpy() < 0, "NEGATIVE_SPREAD")

    # Bad-tick spike: a huge wick whose close is back near the previous close, or a
    # price jump between consecutive bars with no session gap. Genuine news bars move
    # the close as well and weekend gaps follow a time gap, so neither is quarantined.
    med_rng = _rolling_median_range(h, lo)
    prev_c = np.concatenate([[c[0]], c[:-1]])
    ts = d["ts_utc"]
    secs = to_epoch_seconds(ts)
    dt = np.concatenate([[0], np.diff(secs)])
    bar_sec = int(np.median(dt[dt > 0])) if np.any(dt > 0) else 60
    contiguous = (dt > 0) & (dt <= 2 * bar_sec)
    with np.errstate(invalid="ignore", divide="ignore"):
        wick_spike = ((h - lo) > spike_mult * med_rng) & (np.abs(c - prev_c) < 3.0 * med_rng)
        jump_spike = contiguous & (np.abs(o - prev_c) > spike_mult * med_rng)
    spike = np.nan_to_num(wick_spike | jump_spike, nan=False).astype(bool)
    mark(spike, "PRICE_SPIKE")

    wd, hr = ts.dt.weekday.to_numpy(), ts.dt.hour.to_numpy()
    # FX trades Sun 21:00/22:00 UTC -> Fri 21:00/22:00 UTC. Saturday bars, or Sunday before 20:00 UTC, are invalid.
    mark((wd == 5) | ((wd == 6) & (hr < 20)), "WEEKEND_BAR")

    flat = (o == h) & (h == lo) & (lo == c)
    run_id = np.cumsum(~flat)
    run_len = pd.Series(flat.astype(int)).groupby(run_id).transform("sum").to_numpy()
    mark(flat & (run_len >= stale_run), "STALE_FLAT_RUN")

    q_mask = reasons != ""
    quarantine = d.loc[q_mask].copy()
    quarantine["quarantine_reason"] = reasons[q_mask]

    clean = d.loc[~q_mask].copy()
    warn = np.full(len(clean), "", dtype=object)
    zs = clean["spread_points"].to_numpy() == 0
    lv = clean["tick_volume"].to_numpy() <= 1
    warn = np.where(zs, "ZERO_SPREAD", warn)
    warn = np.where(lv, np.where(warn == "", "LOW_TICK_VOLUME", warn + ",LOW_TICK_VOLUME"), warn)
    clean["quality_flags"] = warn

    counts = {f: int(np.sum(reasons == f)) for f in HARD_FLAGS}
    counts["ZERO_SPREAD"] = int(np.sum(zs))
    counts["LOW_TICK_VOLUME"] = int(np.sum(lv))
    counts["clean_rows"] = int(len(clean))
    return clean.reset_index(drop=True), quarantine.reset_index(drop=True), counts
