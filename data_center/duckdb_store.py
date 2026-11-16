from __future__ import annotations
import logging
import os
from datetime import datetime, timezone
from typing import Optional, List, Dict, Any
import duckdb
import pandas as pd

logger = logging.getLogger("AI_Trading_Platform.DuckDBStore")


class DuckDBStore:
    """
    High-speed local analytical store using DuckDB + Parquet partitions.
    Every record stores broker_symbol, instrument_type, timeframe, timestamp,
    bid, ask, spread, OHLC, volume, and data_source.
    """

    def __init__(
        self,
        db_path: str = "database/market_data.duckdb",
        parquet_dir: str = "database/parquet",
    ) -> None:
        self.db_path = db_path
        self.parquet_dir = parquet_dir
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        os.makedirs(self.parquet_dir, exist_ok=True)
        self.conn = duckdb.connect(self.db_path)
        self._init_schema()

    def _init_schema(self) -> None:
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS ohlc_bars (
                broker_symbol VARCHAR,
                canonical_pair VARCHAR,
                instrument_type VARCHAR,
                timeframe VARCHAR,
                timestamp_utc TIMESTAMP,
                bid DOUBLE,
                ask DOUBLE,
                spread DOUBLE,
                open DOUBLE,
                high DOUBLE,
                low DOUBLE,
                close DOUBLE,
                tick_volume BIGINT,
                real_volume BIGINT,
                data_source VARCHAR,
                PRIMARY KEY (broker_symbol, timeframe, timestamp_utc)
            );
            """
        )
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS tick_data (
                broker_symbol VARCHAR,
                instrument_type VARCHAR,
                timeframe VARCHAR,
                timestamp_utc TIMESTAMP,
                timestamp_msc BIGINT,
                bid DOUBLE,
                ask DOUBLE,
                spread DOUBLE,
                open DOUBLE,
                high DOUBLE,
                low DOUBLE,
                close DOUBLE,
                volume DOUBLE,
                data_source VARCHAR
            );
            """
        )
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS data_coverage_log (
                broker_symbol VARCHAR,
                instrument_type VARCHAR,
                timeframe VARCHAR,
                valid_bars BIGINT,
                dropped_bars BIGINT,
                gaps_detected BIGINT,
                oldest_bar_utc TIMESTAMP,
                newest_bar_utc TIMESTAMP,
                updated_at_utc TIMESTAMP,
                PRIMARY KEY (broker_symbol, timeframe)
            );
            """
        )

    def upsert_ohlc_bars(
        self,
        df: pd.DataFrame,
        dropped_rows: int = 0,
        gaps_detected: int = 0,
        export_parquet: bool = True,
    ) -> int:
        if df is None or df.empty:
            return 0

        cols = [
            "broker_symbol", "canonical_pair", "instrument_type", "timeframe",
            "timestamp_utc", "bid", "ask", "spread", "open", "high", "low",
            "close", "tick_volume", "real_volume", "data_source"
        ]
        upload_df = df[cols].copy()
        upload_df["timestamp_utc"] = pd.to_datetime(upload_df["timestamp_utc"], utc=True).dt.tz_localize(None)

        self.conn.register("tmp_ohlc_df", upload_df)
        self.conn.execute(
            """
            INSERT OR REPLACE INTO ohlc_bars
            SELECT * FROM tmp_ohlc_df;
            """
        )
        self.conn.unregister("tmp_ohlc_df")

        b_sym = str(upload_df["broker_symbol"].iloc[0])
        i_type = str(upload_df["instrument_type"].iloc[0])
        tf = str(upload_df["timeframe"].iloc[0])
        oldest_ts = upload_df["timestamp_utc"].min()
        newest_ts = upload_df["timestamp_utc"].max()
        now_utc = datetime.now(timezone.utc).replace(tzinfo=None)

        total_in_db = self.conn.execute(
            "SELECT COUNT(*) FROM ohlc_bars WHERE broker_symbol = ? AND timeframe = ?",
            [b_sym, tf],
        ).fetchone()[0]

        self.conn.execute(
            """
            INSERT OR REPLACE INTO data_coverage_log
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            [b_sym, i_type, tf, int(total_in_db), int(dropped_rows), int(gaps_detected), oldest_ts, newest_ts, now_utc],
        )

        if export_parquet:
            pq_file = os.path.join(self.parquet_dir, f"{b_sym}_{tf}.parquet")
            self.conn.execute(
                f"COPY (SELECT * FROM ohlc_bars WHERE broker_symbol = '{b_sym}' AND timeframe = '{tf}' ORDER BY timestamp_utc) TO '{pq_file}' (FORMAT PARQUET);"
            )

        return len(upload_df)

    def insert_ticks(self, df: pd.DataFrame) -> int:
        if df is None or df.empty:
            return 0

        cols = [
            "broker_symbol", "instrument_type", "timeframe", "timestamp_utc",
            "timestamp_msc", "bid", "ask", "spread", "open", "high", "low",
            "close", "volume", "data_source"
        ]
        upload_df = df[cols].copy()
        upload_df["timestamp_utc"] = pd.to_datetime(upload_df["timestamp_utc"], utc=True).dt.tz_localize(None)

        self.conn.register("tmp_tick_df", upload_df)
        self.conn.execute("INSERT INTO tick_data SELECT * FROM tmp_tick_df;")
        self.conn.unregister("tmp_tick_df")
        return len(upload_df)

    def load_ohlc(self, broker_symbol: str, timeframe: str, limit: int = 1000) -> pd.DataFrame:
        query = """
            SELECT * FROM (
                SELECT * FROM ohlc_bars
                WHERE broker_symbol = ? AND timeframe = ?
                ORDER BY timestamp_utc DESC
                LIMIT ?
            ) sub
            ORDER BY timestamp_utc ASC;
        """
        return self.conn.execute(query, [broker_symbol, timeframe, limit]).df()

    def get_coverage_summary(self) -> List[Dict[str, Any]]:
        df = self.conn.execute(
            "SELECT * FROM data_coverage_log ORDER BY broker_symbol, timeframe;"
        ).df()
        if df.empty:
            return []
        for col in ["oldest_bar_utc", "newest_bar_utc", "updated_at_utc"]:
            df[col] = df[col].astype(str)
        return df.to_dict(orient="records")

    def close(self) -> None:
        self.conn.close()