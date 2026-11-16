from __future__ import annotations
import logging
from datetime import datetime, timedelta, timezone
from typing import List, Dict, Any
import pandas as pd

try:
    import MetaTrader5 as mt5
except ImportError:
    mt5 = None

from core.symbol_discovery import SymbolSpecification
from data_center.data_validator import validate_tick_dataframe
from data_center.duckdb_store import DuckDBStore

logger = logging.getLogger("AI_Trading_Platform.TickCollector")


class MultiPairTickCollector:
    """
    Collects historical and live Bid/Ask/Spread ticks across enabled symbols
    and stores them in DuckDB.
    """

    def __init__(self, store: DuckDBStore) -> None:
        self.store = store

    def collect_recent_ticks(
        self,
        spec: SymbolSpecification,
        lookback_minutes: int = 30,
        max_ticks: int = 1000,
    ) -> Dict[str, Any]:
        mt5.symbol_select(spec.broker_symbol, True)
        utc_from = datetime.now(timezone.utc) - timedelta(minutes=lookback_minutes)
        ticks = mt5.copy_ticks_from(spec.broker_symbol, utc_from, max_ticks, mt5.COPY_TICKS_ALL)
        if ticks is None or len(ticks) == 0:
            return {"broker_symbol": spec.broker_symbol, "ticks_stored": 0}

        raw_df = pd.DataFrame(ticks)
        raw_df["timestamp_utc"] = pd.to_datetime(raw_df["time_msc"], unit="ms", utc=True)
        raw_df["timestamp_msc"] = raw_df["time_msc"].astype("int64")

        val = validate_tick_dataframe(raw_df)
        clean_df = val["df"]
        if clean_df.empty:
            return {"broker_symbol": spec.broker_symbol, "ticks_stored": 0}

        mid_price = (clean_df["bid"] + clean_df["ask"]) / 2.0
        spread_pips = (clean_df["ask"] - clean_df["bid"]) / float(spec.pip_size if spec.pip_size > 0 else spec.point)

        clean_df["broker_symbol"] = spec.broker_symbol
        clean_df["instrument_type"] = spec.asset_class
        clean_df["timeframe"] = "TICK"
        clean_df["spread"] = spread_pips.round(2)
        clean_df["open"] = mid_price
        clean_df["high"] = clean_df["ask"]
        clean_df["low"] = clean_df["bid"]
        clean_df["close"] = mid_price
        clean_df["volume"] = clean_df.get("volume_real", clean_df.get("volume", 0.0)).astype(float)
        clean_df["data_source"] = "MT5_FTMO_TICKS"

        stored = self.store.insert_ticks(clean_df)
        return {
            "broker_symbol": spec.broker_symbol,
            "ticks_stored": stored,
            "dropped_ticks": val["dropped_rows"],
        }