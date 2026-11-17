"""Phase 0-B: quality checks quarantine bad bars only; lake round-trip."""
from __future__ import annotations

import numpy as np
import pandas as pd

from data_center.lake import read_ohlc, snapshot_hash, write_partitions
from data_center.quality import check_ohlc


def _bars(n: int = 400, start: str = "2024-01-08 00:00") -> pd.DataFrame:
    rng = np.random.default_rng(7)
    ts = pd.date_range(start, periods=n * 3, freq="15min", tz="UTC")
    ts = ts[(ts.weekday < 5)][:n]
    c = 1.10 + np.cumsum(rng.normal(0, 0.0002, len(ts)))
    o = np.concatenate([[c[0]], c[:-1]])
    h = np.maximum(o, c) + 0.0001
    lo = np.minimum(o, c) - 0.0001
    return pd.DataFrame({"time_server": ts.astype("int64") // 10**9, "ts_utc": ts, "open": o, "high": h,
                         "low": lo, "close": c, "tick_volume": 50, "spread_points": 8, "real_volume": 0})


def test_clean_data_passes_untouched() -> None:
    clean, q, counts = check_ohlc(_bars())
    assert len(q) == 0 and counts["clean_rows"] == len(clean)


def test_bad_tick_quarantined_but_news_bar_kept() -> None:
    d = _bars()
    d.loc[200, "high"] = d.loc[200, "close"] + 0.05            # bad tick: 500-pip wick, close unchanged
    d.loc[300, "close"] = d.loc[300, "open"] + 0.0060          # news bar: big move, close moves too
    d.loc[300, "high"] = d.loc[300, "close"] + 0.0005
    d.loc[301:, ["open", "high", "low", "close"]] += 0.0060
    clean, q, _ = check_ohlc(d)
    assert list(q["quarantine_reason"]) == ["PRICE_SPIKE"]
    assert q["ts_utc"].iloc[0] == d.loc[200, "ts_utc"]
    assert d.loc[300, "ts_utc"] in set(clean["ts_utc"])


def test_weekend_gap_not_a_spike_and_weekend_bars_quarantined() -> None:
    a = _bars(100, "2024-01-12 18:00")                         # Friday evening
    gap = _bars(50, "2024-01-15 00:00")                        # Monday
    gap[["open", "high", "low", "close"]] += 0.0100            # 100-pip weekend gap
    sat = a.iloc[[0]].copy()
    sat["ts_utc"] = pd.Timestamp("2024-01-13 10:00", tz="UTC")
    d = pd.concat([a.iloc[:20], sat, gap], ignore_index=True)
    clean, q, _ = check_ohlc(d)
    assert list(q["quarantine_reason"]) == ["WEEKEND_BAR"]


def test_duplicates_invalid_and_zero_spread_flags() -> None:
    d = _bars(100)
    d = pd.concat([d, d.iloc[[10]]], ignore_index=True)
    d.loc[20, "low"] = d.loc[20, "high"] + 0.001
    d.loc[30, "spread_points"] = 0
    clean, q, counts = check_ohlc(d)
    assert counts["DUPLICATE_TIME"] == 1 and counts["OHLC_INCONSISTENT"] == 1
    assert clean.loc[clean["ts_utc"] == d.loc[30, "ts_utc"], "quality_flags"].iloc[0] == "ZERO_SPREAD"


def test_lake_roundtrip_and_hash(tmp_path) -> None:
    clean, _, _ = check_ohlc(_bars(300, "2023-12-28 00:00"))
    files = write_partitions(clean, "EURUSD", "M15", root=str(tmp_path))
    assert len(files) == 2                                      # 2023 and 2024
    h1 = snapshot_hash(str(tmp_path))
    back = read_ohlc("EURUSD", "M15", root=str(tmp_path))
    assert len(back) == len(clean) and back["ts_utc"].is_monotonic_increasing
    part = read_ohlc("EURUSD", "M15", start="2024-01-01", root=str(tmp_path))
    assert part["ts_utc"].min() >= pd.Timestamp("2024-01-01", tz="UTC")
    write_partitions(clean.iloc[:-5], "EURUSD", "M15", root=str(tmp_path))
    assert snapshot_hash(str(tmp_path)) != h1
