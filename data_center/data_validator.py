from __future__ import annotations
from typing import Dict, Any
import numpy as np
import pandas as pd


TIMEFRAME_SECONDS: Dict[str, int] = {
    "M1": 60,
    "M3": 180,
    "M5": 300,
    "M15": 900,
    "M30": 1800,
    "H1": 3600,
    "H4": 14400,
    "D1": 86400,
}


def validate_ohlc_dataframe(df: pd.DataFrame, timeframe: str) -> Dict[str, Any]:
    """
    Validates OHLC records, removes duplicates or corrupt bars,
    and detects non-weekend missing candle gaps.
    """
    if df is None or df.empty:
        return {
            "df": pd.DataFrame(),
            "valid_rows": 0,
            "dropped_rows": 0,
            "gaps_detected": 0,
        }

    initial_len = len(df)
    df = df.drop_duplicates(subset=["timestamp_utc"]).sort_values("timestamp_utc").reset_index(drop=True)

    max_oc = np.maximum(df["open"].to_numpy(), df["close"].to_numpy())
    min_oc = np.minimum(df["open"].to_numpy(), df["close"].to_numpy())

    valid_mask = (
        (df["open"] > 0)
        & (df["high"] > 0)
        & (df["low"] > 0)
        & (df["close"] > 0)
        & (df["high"] >= df["low"] - 1e-9)
        & (df["high"] >= max_oc - 1e-9)
        & (df["low"] <= min_oc + 1e-9)
        & (df["tick_volume"] >= 0)
    )

    clean_df = df.loc[valid_mask].copy().reset_index(drop=True)
    dropped = int(initial_len - len(clean_df))

    tf_sec = TIMEFRAME_SECONDS.get(timeframe.upper(), 900)
    if len(clean_df) > 1:
        diffs = clean_df["timestamp_utc"].diff().dt.total_seconds()
        prev_day = clean_df["timestamp_utc"].shift(1).dt.weekday
        is_weekend_close = (prev_day == 4) & (diffs >= 36 * 3600) & (diffs <= 76 * 3600)
        gaps = int(((diffs > tf_sec * 1.6) & (~is_weekend_close)).sum())
    else:
        gaps = 0

    return {
        "df": clean_df,
        "valid_rows": int(len(clean_df)),
        "dropped_rows": dropped,
        "gaps_detected": gaps,
    }


def validate_tick_dataframe(df: pd.DataFrame) -> Dict[str, Any]:
    """Validates tick records (Bid > 0, Ask >= Bid, chronological order)."""
    if df is None or df.empty:
        return {"df": pd.DataFrame(), "valid_rows": 0, "dropped_rows": 0}

    initial_len = len(df)
    df = df.drop_duplicates(subset=["timestamp_msc", "bid", "ask"]).sort_values("timestamp_msc").reset_index(drop=True)
    valid_mask = (df["bid"] > 0) & (df["ask"] > 0) & (df["ask"] >= df["bid"] - 1e-9)
    clean_df = df.loc[valid_mask].copy().reset_index(drop=True)

    return {
        "df": clean_df,
        "valid_rows": int(len(clean_df)),
        "dropped_rows": int(initial_len - len(clean_df)),
    }