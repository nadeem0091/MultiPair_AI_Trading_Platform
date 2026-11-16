from __future__ import annotations
import json
import logging
import os
import sys

from data_center.duckdb_store import DuckDBStore
from backtester.walk_forward import WalkForwardValidator
from backtester.engine import MultiPairBacktestEngine
from risk_engine.ftmo_guard import FTMORiskGuard
from risk_engine.portfolio_exposure import PortfolioCorrelationAnalyzer

os.makedirs("logs", exist_ok=True)
os.makedirs("reports", exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(message)s",
    handlers=[
        logging.FileHandler("logs/phase6_7_backtest_risk.log", encoding="utf-8"),
        logging.StreamHandler(sys.stdout),
    ],
)
logger = logging.getLogger("Phase6_7_Runner")


def main() -> int:
    logger.info("=========================================================================")
    logger.info(" STARTING PHASE 6 & 7: WALK-FORWARD BACKTESTER & FTMO CE(S)T RISK ENGINE")
    logger.info("=========================================================================")

    with open("reports/phase2_broker_audit.json", "r", encoding="utf-8-sig") as f:
        p2_audit = json.load(f)
    with open("config/strategy_genomes.json", "r", encoding="utf-8-sig") as f:
        genome_cfg = json.load(f)
    with open("config/ftmo_rules.json", "r", encoding="utf-8-sig") as f:
        ftmo_rules = json.load(f)

    eligible_symbols = p2_audit.get("eligible_forex_symbols", [])
    majors = [s for s in eligible_symbols if s["asset_class"] == "FOREX_MAJOR"]

    store = DuckDBStore()
    try:
        # --- PHASE 6: CHRONOLOGICAL WALK-FORWARD OUT-OF-SAMPLE BACKTESTING ---
        wf = WalkForwardValidator(genome_cfg)
        all_oos_trades = []
        wf_summaries = []

        print("\n--- PHASE 6: WALK-FORWARD OUT-OF-SAMPLE BACKTEST (7 FOREX MAJORS | $10,000 BASELINE) ---")
        print(f"{'Symbol':<8} {'TF':<4} {'OOS_Trades':<10} {'Win%':<6} {'PF':<6} {'Net($)':<10} {'Net(R)':<8} {'MaxDD%':<7} {'Sharpe':<7} {'Sortino':<7} {'Costs($)'}")
        print("-" * 98)

        for sp in majors:
            b_sym = sp["broker_symbol"]
            for tf in ("M15", "H1"):
                raw_df = store.load_ohlc(b_sym, tf, limit=1000)
                res = wf.run_walk_forward(raw_df, sp, tf, initial_capital_usd=10000.0, risk_per_trade_pct=0.50)
                if "oos_metrics" not in res:
                    continue
                m = res["oos_metrics"]
                all_oos_trades.extend(res["oos_trades"])
                wf_summaries.append(res)
                print(
                    f"{b_sym:<8} {tf:<4} {m['total_trades']:<10} {m['win_rate_pct']:<6.1f} "
                    f"{m['profit_factor']:<6.2f} ${m['net_profit_usd']:<+9.2f} {m['net_profit_r']:<+8.2f} "
                    f"{m['max_drawdown_pct']:<7.2f} {m['sharpe_ratio']:<7.2f} {m['sortino_ratio']:<7.2f} ${m['total_trading_costs_usd']:.2f}"
                )

        # Combined Multi-Pair Portfolio Walk-Forward Metrics (Chronologically sorted across all pairs)
        all_oos_trades.sort(key=lambda x: x["entry_time_utc"])
        portfolio_oos_metrics = MultiPairBacktestEngine.compute_metrics_from_trades(
            "COMBINED_FOREX_MAJORS_PORTFOLIO", "M15+H1", 10000.0, all_oos_trades
        )

        print("-" * 98)
        print(
            f"PORTFOLIO OOS TOTAL -> Trades: {portfolio_oos_metrics.total_trades} | "
            f"Win Rate: {portfolio_oos_metrics.win_rate_pct:.1f}% | PF: {portfolio_oos_metrics.profit_factor:.2f} | "
            f"Net Profit: ${portfolio_oos_metrics.net_profit_usd:+.2f} ({portfolio_oos_metrics.net_profit_r:+.2f}R) | "
            f"Max DD: {portfolio_oos_metrics.max_drawdown_pct:.2f}% | Sharpe: {portfolio_oos_metrics.sharpe_ratio:.2f} | "
            f"Sortino: {portfolio_oos_metrics.sortino_ratio:.2f} | Total Costs: ${portfolio_oos_metrics.total_trading_costs_usd:.2f}"
        )

        # --- PHASE 7: FTMO CE(S)T DAILY RESET GUARD & EMPIRICAL CORRELATION MATRIX ---
        acct = p2_audit.get("readiness", {}).get("account", {})
        cur_bal = float(acct.get("balance", 10000.0))
        cur_eq = float(acct.get("equity", cur_bal))
        init_cap = 100000.0 if cur_bal > 50000.0 else 10000.0

        ftmo_guard = FTMORiskGuard(ftmo_rules)
        ftmo_status = ftmo_guard.evaluate_account_safety(
            initial_capital_usd=init_cap,
            day_start_balance_usd=cur_bal,
            current_balance_usd=cur_bal,
            current_equity_usd=cur_eq,
        )

        major_names = [s["broker_symbol"] for s in majors]
        corr_matrix = PortfolioCorrelationAnalyzer.build_return_correlation_matrix(
            store, major_names, timeframe="H1", lookback_bars=300
        )

        print("\n--- PHASE 7: EMPIRICAL H1 RETURN CORRELATION MATRIX (FTMO FOREX MAJORS) ---")
        if not corr_matrix.empty:
            print(corr_matrix.to_string())

        print("\n--- PHASE 7: LIVE FTMO CE(S)T RISK & DRAWDOWN STATUS ---")
        print(
            f"Prague CE(S)T Date: {ftmo_status.prague_trading_date} | "
            f"Ref Capital: ${ftmo_status.initial_capital_usd:,.2f} | "
            f"Balance: ${ftmo_status.current_balance_usd:,.2f} | Equity: ${ftmo_status.current_equity_usd:,.2f}\n"
            f"Daily Loss: ${ftmo_status.daily_loss_usd:,.2f} ({ftmo_status.daily_loss_pct:.2f}% / {ftmo_status.internal_daily_stop_pct:.2f}% Int Stop) | "
            f"Overall Loss: ${ftmo_status.overall_loss_usd:,.2f} ({ftmo_status.overall_loss_pct:.2f}% / {ftmo_status.internal_max_stop_pct:.2f}% Int Stop)\n"
            f"Trading Allowed: {ftmo_status.trading_allowed} | Status: {ftmo_status.status_reason}"
        )

        report_path = os.path.join("reports", "phase6_7_backtest_and_risk_report.json")
        with open(report_path, "w", encoding="utf-8") as rf:
            json.dump(
                {
                    "portfolio_walk_forward_oos": portfolio_oos_metrics.to_dict(),
                    "per_pair_walk_forward": wf_summaries,
                    "ftmo_cest_status": ftmo_status.to_dict(),
                    "h1_correlation_matrix": corr_matrix.to_dict() if not corr_matrix.empty else {},
                },
                rf,
                indent=2,
            )

        logger.info("Phase 6 & 7 report saved to: %s", os.path.abspath(report_path))
        logger.info("PHASE 6 & PHASE 7 COMPLETED SUCCESSFULLY.")
        return 0
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())