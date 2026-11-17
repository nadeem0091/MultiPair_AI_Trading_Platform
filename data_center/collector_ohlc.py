from __future__ import annotations
import logging
from typing import List, Dict, Any, Optional
import pandas as pd

try:
    import MetaTrader5 as mt5
except ImportError:
    mt5 = None

from core.symbol_discovery import SymbolSpecification
from data_center.data_validator import validate_ohlc_dataframe
from data_center.duckdb_store import DuckDBStore
from core.feature_flags import is_enabled

LONG_WARMUP_BARS = 2000

logger = logging.getLogger("AI_Trading_Platform.OHLCCollector")


class MultiPairOHLCCollector:
    """
    Downloads, validates, and stores multi-timeframe OHLC data for all
    enabled symbols into DuckDB and Parquet.
    """

    def __init__(self, store: DuckDBStore) -> None:
        self.store = store
        self.tf_map = {
            "M1": mt5.TIMEFRAME_M1,
            "M3": mt5.TIMEFRAME_M3,
            "M5": mt5.TIMEFRAME_M5,
            "M15": mt5.TIMEFRAME_M15,
            "M30": mt5.TIMEFRAME_M30,
            "H1": mt5.TIMEFRAME_H1,
            "H4": mt5.TIMEFRAME_H4,
            "D1": mt5.TIMEFRAME_D1,
        } if mt5 is not None else {}

    def collect_symbol_timeframe(
        self,
        spec: SymbolSpecification,
        timeframe: str,
        num_bars: int = 1000,
        closed_only: Optional[bool] = None,
    ) -> Dict[str, Any]:
        tf_const = self.tf_map.get(timeframe.upper())
        if tf_const is None:
            return {"status": "UNSUPPORTED_TF", "stored_bars": 0}

        mt5.symbol_select(spec.broker_symbol, True)
        # Flag data_closed_bars_only: start at position 1 so the still-forming bar 0 is never stored (audit L-2)
        # closed_only=None follows the flag; the autopilot passes True explicitly.
        if closed_only is None:
            closed_only = is_enabled("data_closed_bars_only")
        start_pos = 1 if closed_only else 0
        if is_enabled("features_long_warmup"):
            num_bars = max(num_bars, LONG_WARMUP_BARS)
        rates = mt5.copy_rates_from_pos(spec.broker_symbol, tf_const, start_pos, num_bars)
        if rates is None or len(rates) == 0:
            return {"status": "NO_DATA", "stored_bars": 0}

        raw_df = pd.DataFrame(rates)
        raw_df["timestamp_utc"] = pd.to_datetime(raw_df["time"], unit="s", utc=True)

        val_res = validate_ohlc_dataframe(raw_df, timeframe)
        clean_df = val_res["df"]
        if clean_df.empty:
            return {"status": "ALL_INVALID", "stored_bars": 0}

        spread_price = clean_df["spread"].astype(float) * float(spec.point)
        clean_df["broker_symbol"] = spec.broker_symbol
        clean_df["canonical_pair"] = spec.canonical_pair
        clean_df["instrument_type"] = spec.asset_class
        clean_df["timeframe"] = timeframe.upper()
        clean_df["bid"] = clean_df["close"].astype(float)
        clean_df["ask"] = (clean_df["close"] + spread_price).astype(float)
        clean_df["spread"] = clean_df["spread"].astype(float)
        clean_df["data_source"] = "MT5_FTMO_OHLC"

        stored_cnt = self.store.upsert_ohlc_bars(
            clean_df,
            dropped_rows=val_res["dropped_rows"],
            gaps_detected=val_res["gaps_detected"],
            export_parquet=True,
        )

        return {
            "status": "OK",
            "broker_symbol": spec.broker_symbol,
            "timeframe": timeframe,
            "stored_bars": stored_cnt,
            "dropped_bars": val_res["dropped_rows"],
            "gaps_detected": val_res["gaps_detected"],
        }

    def collect_batch(
        self,
        specs: List[SymbolSpecification],
        timeframes: List[str],
        num_bars: int = 1000,
        closed_only: Optional[bool] = None,
    ) -> List[Dict[str, Any]]:
        results: List[Dict[str, Any]] = []
        for sp in specs:
            for tf in timeframes:
                res = self.collect_symbol_timeframe(sp, tf, num_bars=num_bars, closed_only=closed_only)
                results.append(res)
        return results