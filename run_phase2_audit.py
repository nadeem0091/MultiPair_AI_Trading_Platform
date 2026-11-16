from __future__ import annotations
import json
import logging
import os
import sys
from collections import Counter

from core.mt5_connector import MT5Connector
from core.symbol_discovery import SymbolDiscoveryEngine

os.makedirs("logs", exist_ok=True)
os.makedirs("reports", exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(message)s",
    handlers=[
        logging.FileHandler("logs/phase2_audit.log", encoding="utf-8-sig"),
        logging.StreamHandler(sys.stdout),
    ],
)
logger = logging.getLogger("Phase2Runner")


def main() -> int:
    with open("config/settings.json", "r", encoding="utf-8-sig") as f:
        settings = json.load(f)

    logger.info("==========================================================")
    logger.info(" STARTING PHASE 2: MT5 MULTI-PAIR CONNECTION & DISCOVERY")
    logger.info("==========================================================")

    connector = MT5Connector(
        terminal_path=settings["environment"].get("mt5_terminal_path", "AUTO_DETECT")
    )
    if not connector.connect():
        logger.error("Phase 2 halted: Please open MT5, log into your account, and re-run.")
        return 1

    try:
        readiness = connector.verify_ftmo_readiness(expected_currency="USD")
        acct = readiness.get("account", {})
        logger.info(
            "Account Verified -> Login: %s | Server: %s | Balance: $%.2f %s | Equity: $%.2f | Leverage: 1:%s | Demo: %s",
            acct.get("login"),
            acct.get("server"),
            acct.get("balance", 0.0),
            acct.get("currency"),
            acct.get("equity", 0.0),
            acct.get("leverage"),
            acct.get("is_demo"),
        )

        discovery = SymbolDiscoveryEngine(settings)
        all_specs = discovery.discover_all_symbols()

        class_counts = Counter(s.asset_class for s in all_specs)
        eligible_forex = [
            s for s in all_specs if s.eligible_for_scanner and s.asset_class.startswith("FOREX")
        ]

        logger.info("Total Broker Symbols Scanned: %d", len(all_specs))
        logger.info("Asset Class Breakdown: %s", dict(class_counts))
        logger.info("Eligible Forex Pairs Passing Spread & Mode Filters: %d", len(eligible_forex))

        print("\n--- TOP ELIGIBLE FOREX PAIRS DISCOVERED ---")
        print(
            f"{'BrokerSym':<12} {'Canonical':<8} {'Class':<13} {'Digits':<6} "
            f"{'Spread(Pips)':<13} {'TickSize':<10} {'TickVal($)':<10} {'MinLot':<6}"
        )
        print("-" * 86)
        for sp in eligible_forex[:28]:
            print(
                f"{sp.broker_symbol:<12} {sp.canonical_pair:<8} {sp.asset_class:<13} "
                f"{sp.digits:<6} {sp.spread_pips:<13.2f} {sp.tick_size:<10.5f} "
                f"{sp.tick_value:<10.2f} {sp.volume_min:<6.2f}"
            )

        tfs = settings.get("timeframes_to_verify", ["M1", "M3", "M5", "M15", "M30", "H1", "H4", "D1"])
        sample_pairs = [s.broker_symbol for s in eligible_forex[:7]]
        data_verification = {}

        print("\n--- HISTORICAL OHLC & LIVE TICK VERIFICATION ---")
        for b_sym in sample_pairs:
            res = discovery.verify_symbol_data(
                b_sym,
                timeframes=tfs,
                num_bars=int(settings.get("ohlc_test_bars", 500)),
                tick_minutes=int(settings.get("tick_test_minutes", 60)),
            )
            data_verification[b_sym] = res
            tf_summary = ", ".join(
                f"{tf}:{info.get('bars_retrieved', 0)}"
                for tf, info in res["timeframes"].items()
            )
            logger.info(
                "Symbol %-10s | Ticks(60m): %-6d | OHLC Bars -> %s",
                b_sym,
                res["recent_ticks_retrieved"],
                tf_summary,
            )

        report_path = os.path.join("reports", "phase2_broker_audit.json")
        with open(report_path, "w", encoding="utf-8-sig") as rf:
            json.dump(
                {
                    "readiness": readiness,
                    "asset_class_counts": dict(class_counts),
                    "eligible_forex_count": len(eligible_forex),
                    "eligible_forex_symbols": [s.to_dict() for s in eligible_forex],
                    "data_verification_sample": data_verification,
                },
                rf,
                indent=2,
            )
        logger.info("Full Phase 2 audit saved to: %s", os.path.abspath(report_path))
        logger.info("PHASE 2 COMPLETED SUCCESSFULLY (ZERO TRADES PLACED).")
        return 0
    finally:
        connector.disconnect()


if __name__ == "__main__":
    raise SystemExit(main())

