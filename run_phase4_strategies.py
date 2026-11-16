from __future__ import annotations
import json
import logging
import os
import sys

from core.symbol_discovery import compute_pip_size
from data_center.duckdb_store import DuckDBStore
from strategies.strategy_manager import StrategyManager

os.makedirs("logs", exist_ok=True)
os.makedirs("reports", exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(message)s",
    handlers=[
        logging.FileHandler("logs/phase4_strategies.log", encoding="utf-8"),
        logging.StreamHandler(sys.stdout),
    ],
)
logger = logging.getLogger("Phase4Runner")


def main() -> int:
    logger.info("=================================================================")
    logger.info(" STARTING PHASE 4: 60-STRATEGY ENGINE & MAJORITY CONSENSUS AUDIT")
    logger.info("=================================================================")

    with open("reports/phase2_broker_audit.json", "r", encoding="utf-8-sig") as f:
        p2_audit = json.load(f)

    eligible_symbols = p2_audit.get("eligible_forex_symbols", [])
    if not eligible_symbols:
        logger.error("No eligible Forex symbols found in phase2_broker_audit.json.")
        return 1

    store = DuckDBStore()
    try:
        manager = StrategyManager(store)

        # 1. Calibrate per-pair, per-strategy performance & self-improving trust weights on 7 Forex Majors
        majors = [s for s in eligible_symbols if s["asset_class"] == "FOREX_MAJOR"]
        logger.info("Evaluating all 60 Strategies independently across %d Forex Majors (M15 & H1)...", len(majors))

        all_perf_records = []
        for sp in majors:
            b_sym = sp["broker_symbol"]
            a_cls = sp["asset_class"]
            pip_sz = compute_pip_size(int(sp["digits"]), float(sp["point"]), a_cls)
            spread_pips = float(sp.get("spread_pips", 0.5))

            for tf in ("M15", "H1"):
                recs = manager.evaluate_historical_strategy_performance(
                    b_sym, a_cls, tf, pip_sz, spread_pips=spread_pips
                )
                all_perf_records.extend(recs)

        profitable_recs = [r for r in all_perf_records if r["total_trades"] >= 3 and r["net_r"] > 0]
        profitable_recs.sort(key=lambda x: x["net_r"], reverse=True)

        print("\n--- TOP 15 PERFORMING STRATEGY-PAIR COMBINATIONS (WITH ADAPTIVE TRUST WEIGHTS) ---")
        print(f"{'Symbol':<8} {'TF':<4} {'StratID':<9} {'StrategyName':<32} {'Trades':<6} {'Win%':<6} {'PF':<5} {'Net(R)':<8} {'TrustW':<6}")
        print("-" * 92)
        for r in profitable_recs[:15]:
            print(
                f"{r['broker_symbol']:<8} {r['timeframe']:<4} {r['strategy_id']:<9} "
                f"{r['strategy_name'][:31]:<32} {r['total_trades']:<6} {r['win_rate_pct']:<6.1f} "
                f"{r['profit_factor']:<5.2f} {r['net_r']:<+8.2f} {r['trust_weight']:<6.2f}"
            )

        # 2. Scan all 28 Forex Pairs on latest closed M15 and H1 bars for Majority Vote signals
        logger.info("Scanning latest closed M15 & H1 bars across all %d Forex Pairs...", len(eligible_symbols))
        decisions = manager.scan_latest_opportunities(eligible_symbols, timeframes=["M15", "H1"])
        active_Setups = [d for d in decisions if d.final_action in ("BUY", "SELL", "HOLD_CONFLICT")]

        print("\n--- LIVE MULTI-PAIR MAJORITY VOTE SCANNER (LATEST CLOSED BAR) ---")
        print(f"{'Symbol':<8} {'TF':<4} {'Action':<14} {'Votes(B/S)':<11} {'Entry':<10} {'OrigSL':<10} {'TP(1:3)':<10} {'SLPips':<7} {'LeadStrategy'}")
        print("-" * 102)
        for d in active_Setups[:20]:
            votes_str = f"{d.buy_votes}B / {d.sell_votes}S"
            print(
                f"{d.symbol:<8} {d.timeframe:<4} {d.final_action:<14} {votes_str:<11} "
                f"{d.entry_price:<10.5f} {d.original_sl_price:<10.5f} {d.tp_price:<10.5f} "
                f"{d.sl_pips:<7.1f} {d.lead_strategy_id} ({d.lead_strategy_name[:22]})"
            )

        report_path = os.path.join("reports", "phase4_strategy_audit.json")
        with open(report_path, "w", encoding="utf-8") as rf:
            json.dump(
                {
                    "total_strategy_pair_evaluations": len(all_perf_records),
                    "profitable_strategy_pair_count": len(profitable_recs),
                    "top_25_strategy_performers": profitable_recs[:25],
                    "latest_scanner_decisions": [d.to_dict() for d in active_Setups],
                },
                rf,
                indent=2,
            )

        logger.info("Phase 4 report saved to: %s", os.path.abspath(report_path))
        logger.info("PHASE 4 COMPLETED SUCCESSFULLY.")
        return 0
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())