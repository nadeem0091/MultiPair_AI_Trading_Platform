"""Research data lake: Hive-partitioned Parquet queried by DuckDB (Phase 0-B).

Layout::

    database/lake/ohlc/symbol=EURUSD/timeframe=M15/year=2024/part.parquet
    database/lake/quarantine/symbol=.../timeframe=.../year=.../part.parquet

Partitioned by year, not month. Month partitions would create ~17,000 tiny H1
files; a year partition is still small for M1 (~370k rows).

Timestamps are **true UTC** (``ts_utc``) and only **closed** bars are stored.
The raw server epoch is kept in ``time_server`` so the conversion can be
re-derived. This store is research-only (OLAP); the live loop never queries it.
"""
from __future__ import annotations

import hashlib
import json
import os
from typing import Iterable, List, Optional

import duckdb
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

LAKE_ROOT = os.path.join("database", "lake")
OHLC_COLUMNS = ["time_server", "ts_utc", "open", "high", "low", "close",
                "tick_volume", "spread_points", "real_volume", "quality_flags"]


def _part_dir(root: str, kind: str, symbol: str, timeframe: str, year: int) -> str:
    return os.path.join(root, kind, f"symbol={symbol}", f"timeframe={timeframe}", f"year={year}")


def write_partitions(df: pd.DataFrame, symbol: str, timeframe: str, kind: str = "ohlc",
                     root: str = LAKE_ROOT) -> List[str]:
    """Write ``df`` (with ``ts_utc``) as one Parquet file per UTC year, replacing those years."""
    if df.empty:
        return []
    written = []
    years = df["ts_utc"].dt.year
    for year, part in df.groupby(years):
        d = _part_dir(root, kind, symbol, timeframe, int(year))
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, "part.parquet")
        tmp = path + ".tmp"
        pq.write_table(pa.Table.from_pandas(part.reset_index(drop=True), preserve_index=False), tmp,
                       compression="zstd")
        os.replace(tmp, path)
        written.append(path)
    return written


def read_ohlc(symbol: str, timeframe: str, start: Optional[str] = None, end: Optional[str] = None,
              columns: Optional[Iterable[str]] = None, root: str = LAKE_ROOT) -> pd.DataFrame:
    """Load closed UTC bars for one symbol/timeframe, ordered by time. ``end`` is exclusive."""
    pattern = os.path.join(root, "ohlc", f"symbol={symbol}", f"timeframe={timeframe}", "*", "*.parquet")
    pattern = pattern.replace("\\", "/")
    cols = ", ".join(columns) if columns else ", ".join(OHLC_COLUMNS)
    where = []
    params: list = []
    if start:
        where.append("ts_utc >= CAST(? AS TIMESTAMPTZ)")
        params.append(start)
    if end:
        where.append("ts_utc < CAST(? AS TIMESTAMPTZ)")
        params.append(end)
    sql = f"SELECT {cols} FROM read_parquet('{pattern}', hive_partitioning=false)"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY ts_utc"
    con = duckdb.connect()
    try:
        con.execute("SET TimeZone='UTC'")
        df = con.execute(sql, params).df()
    except duckdb.IOException:
        return pd.DataFrame(columns=list(columns) if columns else OHLC_COLUMNS)
    finally:
        con.close()
    if "ts_utc" in df.columns:
        df["ts_utc"] = pd.to_datetime(df["ts_utc"], utc=True)
    return df


def list_partitions(root: str = LAKE_ROOT, kind: str = "ohlc") -> List[dict]:
    out = []
    base = os.path.join(root, kind)
    for dirpath, _, files in os.walk(base):
        for f in files:
            if f.endswith(".parquet"):
                p = os.path.join(dirpath, f)
                rel = os.path.relpath(p, root).replace("\\", "/")
                out.append({"path": rel, "bytes": os.path.getsize(p),
                            "rows": pq.ParquetFile(p).metadata.num_rows})
    return sorted(out, key=lambda r: r["path"])


def snapshot_hash(root: str = LAKE_ROOT) -> str:
    """Hash of every partition's path, size and row count. Changes whenever the data changes."""
    listing = list_partitions(root, "ohlc")
    return hashlib.sha256(json.dumps(listing, sort_keys=True).encode()).hexdigest()[:16]
