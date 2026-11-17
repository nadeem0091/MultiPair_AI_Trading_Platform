"""Backfill multi-year MT5 history into the research lake (Phase 0-B).

Usage::

    python -m data_center.history_backfill --timeframes H1 M15 --start 2010-01-01
    python -m data_center.history_backfill --timeframes M1 --start 2016-01-01

Read-only against MT5 (``copy_rates_range``). Converts server time to UTC with the
broker's rule, keeps closed bars only, runs quality checks (bad bars go to
quarantine, never deleted), and writes Hive-partitioned Parquet.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import datetime, timedelta, timezone
from typing import Dict, List

import numpy as np
import pandas as pd

from data_center.lake import LAKE_ROOT, write_partitions
from data_center.quality import check_ohlc
from data_center.time_utils import bar_is_closed, rule_for_server, verify_weekly_open

TF_SECONDS = {"M1": 60, "M5": 300, "M15": 900, "M30": 1800, "H1": 3600, "H4": 14400, "D1": 86400}
FTMO_TERMINAL = r"C:\Program Files\FTMO Global Markets MT5 Terminal\terminal64.exe"

logger = logging.getLogger("AI_Trading_Platform.Backfill")


def eligible_symbols(report_path: str = "reports/phase2_broker_audit.json") -> List[str]:
    with open(report_path, "r", encoding="utf-8-sig") as f:
        rep = json.load(f)
    return [s["broker_symbol"] for s in rep.get("eligible_forex_symbols", [])]


def rates_to_frame(rates: np.ndarray, rule, tf_seconds: int, now_utc: int) -> pd.DataFrame:
    df = pd.DataFrame(rates)
    df = df.rename(columns={"time": "time_server", "spread": "spread_points"})
    utc = rule.server_to_utc(df["time_server"].to_numpy(dtype=np.int64))
    df["ts_utc"] = pd.to_datetime(utc, unit="s", utc=True)
    df = df.loc[bar_is_closed(utc, tf_seconds, now_utc)]
    for col in ("tick_volume", "real_volume", "spread_points"):
        df[col] = df[col].astype("int64")
    return df.reset_index(drop=True)


def backfill(symbols: List[str], timeframes: List[str], start: str, terminal: str = FTMO_TERMINAL,
             root: str = LAKE_ROOT) -> Dict[str, Dict]:
    import MetaTrader5 as mt5

    if not mt5.initialize(path=terminal):
        raise RuntimeError(f"MT5 initialize failed: {mt5.last_error()}")
    try:
        server = mt5.account_info().server
        rule = rule_for_server(server)
        tf_map = {k: getattr(mt5, f"TIMEFRAME_{k}") for k in timeframes}
        start_dt = datetime.fromisoformat(start).replace(tzinfo=timezone.utc)
        now = datetime.now(timezone.utc)
        summary: Dict[str, Dict] = {}
        for sym in symbols:
            mt5.symbol_select(sym, True)
            for tf in timeframes:
                key = f"{sym}_{tf}"
                frames = []
                for year in range(start_dt.year, now.year + 1):
                    a = max(start_dt, datetime(year, 1, 1, tzinfo=timezone.utc))
                    # MT5 compares date_to with the *server* clock, so ask one day past now;
                    # the closed-bar filter drops anything still forming.
                    b = min(now + timedelta(days=1), datetime(year + 1, 1, 1, tzinfo=timezone.utc))
                    r = mt5.copy_rates_range(sym, tf_map[tf], a, b)
                    if r is not None and len(r):
                        frames.append(rates_to_frame(r, rule, TF_SECONDS[tf], int(now.timestamp())))
                if not frames:
                    summary[key] = {"status": "NO_DATA"}
                    logger.warning("%s: no data", key)
                    continue
                raw = pd.concat(frames, ignore_index=True)
                clean, quarantine, counts = check_ohlc(raw)
                write_partitions(clean, sym, tf, "ohlc", root)
                write_partitions(quarantine, sym, tf, "quarantine", root)
                summary[key] = {
                    "status": "OK", "rows": int(len(clean)), "quarantined": int(len(quarantine)),
                    "first_utc": str(clean["ts_utc"].iloc[0]), "last_utc": str(clean["ts_utc"].iloc[-1]),
                    "weekly_open_consistency": round(verify_weekly_open(raw["time_server"].to_numpy(), rule), 4)
                    if tf in ("H1", "M15") else None,
                    "counts": counts,
                }
                logger.info("%s: %d rows, %d quarantined", key, len(clean), len(quarantine))
        return {"server": server, "rule": rule.__dict__, "generated_utc": now.isoformat(), "series": summary}
    finally:
        mt5.shutdown()


def main(argv: List[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--timeframes", nargs="+", default=["H1", "M15"])
    ap.add_argument("--start", default="2010-01-01")
    ap.add_argument("--symbols", nargs="*", default=None)
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(message)s",
                        handlers=[logging.StreamHandler(sys.stdout)])
    syms = args.symbols or eligible_symbols()
    res = backfill(syms, args.timeframes, args.start)
    os.makedirs("reports", exist_ok=True)
    out = os.path.join("reports", f"phase0b_backfill_{'_'.join(args.timeframes)}.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(res, f, indent=2)
    print("Backfill report:", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
