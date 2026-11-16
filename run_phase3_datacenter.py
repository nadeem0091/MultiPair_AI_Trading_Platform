from __future__ import annotations
import json
import logging
import os
import sys

from core.mt5_connector import MT5Connector
from core.symbol_discovery import SymbolDiscoveryEngine
from data_center.duckdb_store import DuckDBStore
from data_center.collector_ohlc import MultiPairOHLCCollector
from data_center.collector_ticks import MultiPairTickCollector
from data_center.feature_engineer import FeatureEngineer

os.makedirs("logs", exist_ok=True)
os.makedirs("reports", exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(message)s",
    handlers=[
        logging.FileHandler("logs/phase3_datacenter.log", encoding="utf-8"),
        logging.StreamHandler(sys.stdout),
    ],
)
logger = logging.getLogger("Phase3Runner")


def main() -> int:
    with open("config/settings.json", "r", encoding="utf-8-sig") as f:
        settings = json.load(f)

    logger.info("==========================================================")
    logger.info(" STARTING PHASE 3: MULTI-PAIR DUCKDB + PARQUET DATA CENTER")
    logger.info("==========================================================")

    connector = MT5Connector(
        terminal_path=settings["environment"].get("mt5_terminal_path", "AUTO_DETECT")
    )
    if not connector.connect():
        logger.error("Phase 3 halted: Could not connect to MT5.")
        return 1

    store = DuckDBStore()
    try:
        discovery = SymbolDiscoveryEngine(settings)
        all_specs = discovery.discover_all_symbols()
        eligible_forex = [
            s for s in all_specs if s.eligible_for_scanner and s.asset_class.startswith("FOREX")
        ]

        logger.info("Collecting M15 & H1 Historical Bars (1,000 bars/TF) across all %d Eligible Forex Pairs...", len(eligible_forex))
        ohlc_collector = MultiPairOHLCCollector(store)
        core_tfs = ["M15", "H1"]
        batch_res = ohlc_collector.collect_batch(eligible_forex, timeframes=core_tfs, num_bars=1000)

        # Also collect all 8 timeframes (M1, M3, M5, M15, M30, H1, H4, D1) on the 7 Forex Majors
        majors = [s for s in eligible_forex if s.asset_class == "FOREX_MAJOR"]
        all_tfs = ["M1", "M3", "M5", "M15", "M30", "H1", "H4", "D1"]
        logger.info("Collecting all 8 Timeframes (%s) across %d Forex Majors...", ",".join(all_tfs), len(majors))
        major_res = ohlc_collector.collect_batch(majors, timeframes=all_tfs, num_bars=1000)

        # Collect recent live ticks for all 7 Forex Majors
        tick_collector = MultiPairTickCollector(store)
        tick_results = []
        for sp in majors:
            t_res = tick_collector.collect_recent_ticks(sp, lookback_minutes=30, max_ticks=1000)
            tick_results.append(t_res)

        # Test Feature Engineering on EURUSD M15 and H1 from DuckDB
        sample_sym = majors[0].broker_symbol if majors else "EURUSD"
        df_m15 = store.load_ohlc(sample_sym, "M15", limit=500)
        feat_m15 = FeatureEngineer.compute_features(df_m15)
        last_row = feat_m15.iloc[-1] if not feat_m15.empty else {}

        coverage = store.get_coverage_summary()
        total_bars_stored = sum(int(r["valid_bars"]) for r in coverage)
        total_ticks_stored = sum(int(r["ticks_stored"]) for r in tick_results)

        print("\n--- PHASE 3 DUCKDB + PARQUET COVERAGE SUMMARY (TOP 16 TABLES) ---")
        print(f"{'Symbol':<10} {'Class':<13} {'TF':<5} {'ValidBars':<10} {'Dropped':<8} {'Gaps':<6} {'NewestBar(UTC)':<20}")
        print("-" * 80)
        for row in coverage[:16]:
            print(
                f"{row['broker_symbol']:<10} {row['instrument_type']:<13} {row['timeframe']:<5} "
                f"{row['valid_bars']:<10} {row['dropped_bars']:<8} {row['gaps_detected']:<6} "
                f"{row['newest_bar_utc'][:19]:<20}"
            )

        logger.info("Total Validated OHLC Bars Stored in DuckDB & Parquet: %d", total_bars_stored)
        logger.info("Total Validated Tick Records Stored in DuckDB: %d", total_ticks_stored)
        if not feat_m15.empty:
            logger.info(
                "Feature Engine Verified on %s M15 -> Close: %.5f | EMA50: %.5f | EMA200: %.5f | ATR14: %.5f | ADX14: %.2f",
                sample_sym,
                float(last_row["close"]),
                float(last_row["ema_50"]),
                float(last_row["ema_200"]),
                float(last_row["atr_14"]),
                float(last_row["adx_14"]),
            )

        report_path = os.path.join("reports", "phase3_datacenter_report.json")
        with open(report_path, "w", encoding="utf-8") as rf:
            json.dump(
                {
                    "total_ohlc_bars_stored": total_bars_stored,
                    "total_ticks_stored": total_ticks_stored,
                    "tick_collection_summary": tick_results,
                    "coverage_tables_count": len(coverage),
                    "coverage_sample": coverage[:30],
                },
                rf,
                indent=2,
            )
        logger.info("Phase 3 report saved to: %s", os.path.abspath(report_path))
        logger.info("PHASE 3 COMPLETED SUCCESSFULLY.")
        return 0
    finally:
        store.close()
        connector.disconnect()


if __name__ == "__main__":
    raise SystemExit(main())