"""Memory-bounded access to the candidate ledger (25 M+ rows for 28 pairs x 2 TFs on an 8 GB machine).

The ledger is read one (symbol, timeframe) series at a time. Only the requested columns are read,
strings become categoricals with one fixed category set (so concatenation stays categorical), and
feature columns are float32. ``non_overlapping`` runs per series, so a full pass never holds more
than one series of raw candidates in memory.
"""
from __future__ import annotations

import glob
import os
from typing import Dict, Iterator, List, Optional, Sequence, Tuple

import duckdb
import numpy as np
import pandas as pd

from data_center.lake import LAKE_ROOT

CATEGORICAL = ("symbol", "timeframe", "strategy_id", "concept_group", "direction", "period")


def _series_dirs(root: str = LAKE_ROOT) -> List[Tuple[str, str, str]]:
    out = []
    for d in sorted(glob.glob(os.path.join(root, "ledger", "symbol=*", "timeframe=*"))):
        sym = os.path.basename(os.path.dirname(d)).split("=", 1)[1]
        tf = os.path.basename(d).split("=", 1)[1]
        out.append((sym, tf, d))
    return out


def _pattern(path: str) -> str:
    return os.path.join(path, "*", "*.parquet").replace("\\", "/")


def categories(root: str = LAKE_ROOT) -> Dict[str, List[str]]:
    """Fixed category sets for the string columns, from the whole ledger (DuckDB, streaming)."""
    pat = os.path.join(root, "ledger", "*", "*", "*", "*.parquet").replace("\\", "/")
    con = duckdb.connect()
    try:
        cats = {}
        for c in CATEGORICAL:
            rows = con.execute(f"SELECT DISTINCT {c} FROM read_parquet('{pat}', hive_partitioning=false)").fetchall()
            cats[c] = sorted(str(r[0]) for r in rows if r[0] is not None)
        return cats
    finally:
        con.close()


def non_overlapping_codes(group_codes: np.ndarray, entry: np.ndarray, exit_: np.ndarray) -> np.ndarray:
    """Boolean keep-mask: one position at a time per group. Input must be sorted by (group, entry)."""
    keep = [False] * len(entry)
    gl, el, xl = np.asarray(group_codes).tolist(), np.asarray(entry).tolist(), np.asarray(exit_).tolist()
    last_g, last_exit = -1, -1
    for i in range(len(el)):
        if gl[i] != last_g:
            last_g, last_exit = gl[i], -1
        if el[i] >= last_exit:
            keep[i] = True
            last_exit = xl[i]
    return np.asarray(keep, dtype=bool)


def _to_frame(df: pd.DataFrame, cats: Dict[str, List[str]]) -> pd.DataFrame:
    for c in df.columns:
        if c in cats:
            df[c] = pd.Categorical(df[c].astype(str), categories=cats[c])
        elif c.startswith("f_") or c in ("sl_atr",):
            df[c] = df[c].astype(np.float32)
    return df


def iter_series(columns: Sequence[str], exit_col: str, period: str = "dev", root: str = LAKE_ROOT,
                cats: Optional[Dict[str, List[str]]] = None) -> Iterator[Tuple[str, str, pd.DataFrame]]:
    """Yield (symbol, timeframe, non-overlapping trades) per series, sorted by entry time."""
    cats = cats or categories(root)
    need = list(dict.fromkeys(list(columns) + ["strategy_id", "entry_ts", exit_col]))
    con = duckdb.connect()
    try:
        for sym, tf, d in _series_dirs(root):
            df = con.execute(f"SELECT {', '.join(need)} FROM read_parquet('{_pattern(d)}', hive_partitioning=false) "
                             "WHERE period = ? ORDER BY strategy_id, entry_ts", [period]).df()
            if df.empty:
                continue
            codes = pd.factorize(df["strategy_id"], sort=True)[0]
            keep = non_overlapping_codes(codes, df["entry_ts"].to_numpy(np.int64), df[exit_col].to_numpy(np.int64))
            df = df[keep]
            yield sym, tf, _to_frame(df.sort_values("entry_ts", kind="mergesort").reset_index(drop=True), cats)
    finally:
        con.close()


def load_trades(columns: Sequence[str], exit_col: str, period: str = "dev", root: str = LAKE_ROOT,
                sample_rate: Optional[float] = None, seed: int = 0,
                min_entry_ts: Optional[int] = None, per_series_cap: Optional[int] = None,
                cats: Optional[Dict[str, List[str]]] = None) -> pd.DataFrame:
    """Non-overlapping trades (one position at a time per strategy x symbol x TF), concatenated.

    ``sample_rate`` keeps a seeded random share of each series (for model fitting), ``min_entry_ts``
    keeps only later trades, ``per_series_cap`` caps rows per series after that filter.
    """
    cats = cats or categories(root)
    parts = []
    for k, (_sym, _tf, df) in enumerate(iter_series(columns, exit_col, period, root, cats)):
        if min_entry_ts is not None:
            df = df[df["entry_ts"] >= min_entry_ts]
        rng = np.random.default_rng(seed + k)
        if sample_rate is not None and sample_rate < 1.0:
            df = df[rng.random(len(df)) < sample_rate]
        if per_series_cap is not None and len(df) > per_series_cap:
            df = df.iloc[np.sort(rng.permutation(len(df))[:per_series_cap])]
        parts.append(df)
    if not parts:
        return pd.DataFrame(columns=list(columns))
    return pd.concat(parts, ignore_index=True)


def count_trades(exit_col: str = "ea_exit_ts", period: str = "dev", root: str = LAKE_ROOT,
                 cats: Optional[Dict[str, List[str]]] = None) -> int:
    return sum(len(df) for _, _, df in iter_series(["entry_ts"], exit_col, period, root, cats))
