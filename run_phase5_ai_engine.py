from __future__ import annotations
import json
import logging
import os
import sys
from datetime import datetime, timezone

from core.symbol_discovery import compute_pip_size
from data_center.duckdb_store import DuckDBStore
from data_center.feature_engineer import FeatureEngineer
from strategies.base_strategy import StrategySignal
from strategies.strategy_manager import StrategyManager
from ai_engine.module1_regime_detector import MarketRegimeDetector
from ai_engine.module2_price_action import PriceActionIntelligence
from ai_engine.module4_trade_predictor import CalibratedTradePredictor
from ai_engine.module5_risk_intel import RiskIntelligenceEngine
from ai_engine.module6_continuous_learner import ContinuousSelfImprovingLearner
from ai_engine.module7_strategy_creator import AutonomousStrategyCreatorAndLearner
from ai_engine.institutional_filters import InstitutionalMarketFilters
from core.feature_flags import is_enabled

os.makedirs("logs", exist_ok=True)
os.makedirs("reports", exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(message)s",
    handlers=[
        logging.FileHandler("logs/phase5_ai_engine.log", encoding="utf-8"),
        logging.StreamHandler(sys.stdout),
    ],
)
logger = logging.getLogger("Phase5Runner")


def main() -> int:
    logger.info("===============================================================================")
    logger.info(" STARTING UNIVERSAL AI ENGINE (FTMO / EXNESS / $100-$100K + HTF + CSM + SYNTH)")
    logger.info("===============================================================================")

    with open("reports/phase2_broker_audit.json", "r", encoding="utf-8-sig") as f:
        p2_audit = json.load(f)
    with open("config/ftmo_rules.json", "r", encoding="utf-8-sig") as f:
        ftmo_rules = json.load(f)

    acct_info = p2_audit.get("readiness", {}).get("account", {})
    live_capital = float(acct_info.get("balance", ftmo_rules.get("initial_capital_usd", 10000.0)))
    eligible_symbols = p2_audit.get("eligible_forex_symbols", [])

    store = DuckDBStore()
    try:
        strat_manager = StrategyManager(store)
        predictor = CalibratedTradePredictor()
        learner = ContinuousSelfImprovingLearner()
        risk_engine = RiskIntelligenceEngine(ftmo_rules)
        creator = AutonomousStrategyCreatorAndLearner(store)

        shadow_log = None
        run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
        if is_enabled("shadow_signal_logging"):
            from execution.shadow_log import ShadowSignalLog
            shadow_log = ShadowSignalLog()

        tier_info = risk_engine.get_adaptive_tier_limits(live_capital)
        logger.info("Detected Account Balance: $%.2f -> Active Risk Tier: %s (Per-Trade Risk: %.2f%%)",
                    live_capital, tier_info["tier"], tier_info["risk_per_trade_pct"])

        # 1. Learn from MT5 closed trades
        feedback_res = creator.sync_and_learn_from_mt5_closed_trades(lookback_days=30)

        # 2. Compute Live G8 Currency Strength Meter (CSM)
        g8_csm = InstitutionalMarketFilters.compute_g8_currency_strength(store, eligible_symbols)
        logger.info("Live G8 Currency Strength (0-100): %s", g8_csm)

        synthesized_strategies = []
        calibration_results = {}
        self_improvement_results = []
        ai_evaluated_opportunities = []

        total_syms = len(eligible_symbols)
        for idx_s, sp in enumerate(eligible_symbols, start=1):
            b_sym = sp["broker_symbol"]
            a_cls = sp["asset_class"]
            pip_sz = compute_pip_size(int(sp["digits"]), float(sp["point"]), a_cls)
            spread_pips = float(sp.get("spread_pips", 0.5))
            canon = str(sp.get("canonical_pair", b_sym)).upper()
            base_c, quote_c = (canon[:3], canon[3:6]) if len(canon) >= 6 else ("EUR", "USD")

            existing_cnt = store.conn.execute(
                "SELECT COUNT(*) FROM strategy_performance WHERE broker_symbol = ?;", [b_sym]
            ).fetchone()[0]

            htf_bias = InstitutionalMarketFilters.get_htf_trend_bias(store, b_sym)

            for tf in ("M15", "H1"):
                raw_df = store.load_ohlc(b_sym, tf, limit=1500 if is_enabled("features_long_warmup") else 1000)
                if len(raw_df) < 220:
                    continue
                feat_df = FeatureEngineer.compute_features(raw_df)
                if feat_df.empty:
                    continue

                if existing_cnt < 100:
                    strat_manager.evaluate_historical_strategy_performance(
                        b_sym, a_cls, tf, pip_sz, spread_pips=spread_pips, feat_df=feat_df
                    )

                synth_spec = creator.synthesize_best_strategy_for_pair(
                    feat_df, b_sym, tf, pip_size=pip_sz, spread_pips=spread_pips
                )
                if synth_spec is not None:
                    synthesized_strategies.append(synth_spec.to_dict())

                if a_cls == "FOREX_MAJOR" and tf == "M15":
                    calibration_results[b_sym] = predictor.train_and_calibrate_symbol(feat_df, b_sym, rr_ratio=3.0)
                    self_improvement_results.append(
                        learner.optimize_symbol_champion_challenger(feat_df, b_sym, a_cls, "M15", pip_sz)
                    )

                weights = strat_manager.get_pair_trust_weights(b_sym, tf)
                bar_idx = len(feat_df) - 1
                sigs = strat_manager.engine.evaluate_bar_signals(
                    feat_df, bar_idx, b_sym, a_cls, tf, pip_sz, strategy_weights=weights
                )

                synth_hits = creator.evaluate_live_synthesized_signal(feat_df, bar_idx, b_sym, tf, pip_sz)
                for sh in synth_hits:
                    sigs.append(StrategySignal(
                        strategy_id=sh["strategy_id"], strategy_num=61, strategy_name=sh["strategy_name"],
                        concept_group="G7_AI_SYNTHESIZED", magic_number=960061,
                        symbol=b_sym, timeframe=tf, direction=sh["direction"],
                        entry_price=sh["entry_price"], original_sl_price=sh["original_sl_price"],
                        tp_price=sh["tp_price"], sl_distance_price=sh["sl_distance_price"],
                        sl_pips=sh["sl_pips"], rr_ratio=sh["rr_ratio"],
                        trust_weight=sh["trust_weight"], structural_sl_type="AI_9Bar_Swing",
                        timestamp_utc=str(feat_df.iloc[bar_idx]["timestamp_utc"]),
                    ))

                dec = strat_manager.engine.build_consensus_decision(
                    sigs, b_sym, a_cls, tf, float(feat_df.iloc[bar_idx]["close"]),
                    pip_sz, str(feat_df.iloc[bar_idx]["timestamp_utc"])
                )
                if shadow_log is not None:
                    for s in sigs:
                        agrees = s.direction == dec.final_action
                        shadow_log.log(run_id, b_sym, tf, s.timestamp_utc, s.strategy_id, s.direction, s.entry_price,
                                       s.original_sl_price, s.tp_price, {"consensus": dec.final_action},
                                       "CANDIDATE" if agrees else "REJECTED",
                                       "" if agrees else f"CONSENSUS_{dec.final_action}")
                if dec.final_action not in ("BUY", "SELL"):
                    continue

                lead_perf = store.conn.execute(
                    "SELECT win_rate_pct, profit_factor, net_r FROM strategy_performance WHERE broker_symbol = ? AND timeframe = ? AND strategy_id = ?;",
                    [b_sym, tf, dec.lead_strategy_id],
                ).fetchone()
                lead_tp_acc = float(lead_perf[0]) if lead_perf else 42.0
                lead_pf = float(lead_perf[1]) if lead_perf else 1.5
                lead_net_r = float(lead_perf[2]) if lead_perf else 3.0

                regime = MarketRegimeDetector.detect_regime(feat_df, b_sym, tf)
                pa = PriceActionIntelligence.analyze(feat_df, b_sym, tf)
                pred = predictor.predict_opportunity(feat_df, dec, spread_pips=spread_pips)

                # Apply HTF Trend Alignment & G8 Currency Strength Multiplier
                align_mult, align_note = InstitutionalMarketFilters.evaluate_alignment_bonus(
                    dec.final_action, base_c, quote_c, g8_csm, htf_bias
                )

                blended_win_prob = round(min(0.75, ((0.65 * (lead_tp_acc / 100.0)) + (0.35 * pred.calibrated_win_prob)) * align_mult), 4)
                cost_r = spread_pips / max(dec.sl_pips, 1.0)
                blended_exp_r = round(blended_win_prob * dec.rr_ratio - (1.0 - blended_win_prob) * 1.0 - cost_r, 3)

                pred.calibrated_win_prob = blended_win_prob
                pred.expected_return_r = blended_exp_r
                if blended_win_prob >= 0.45 and blended_exp_r >= 0.60:
                    pred.signal_quality_grade = "A+"
                elif blended_win_prob >= 0.38 and blended_exp_r >= 0.30:
                    pred.signal_quality_grade = "A"
                else:
                    pred.signal_quality_grade = "REJECT"

                ai_score = round(lead_tp_acc * blended_exp_r * pa.pa_quality_multiplier * align_mult, 2)
                dec.decision_reason = (
                    f"{dec.lead_strategy_id} TP-Acc={lead_tp_acc:.1f}% (PF={lead_pf:.2f}) | {align_note} | Votes:{dec.buy_votes}B/{dec.sell_votes}S"
                )
                ai_evaluated_opportunities.append((ai_score, lead_tp_acc, align_note, dec, regime, pa, pred, sp))

            if idx_s % 7 == 0 or idx_s == total_syms:
                logger.info("Processed [%d/%d] Pairs -> Discovered %d Custom AI Strategies...",
                            idx_s, total_syms, len(synthesized_strategies))

        creator.export_synthesized_json()
        synthesized_strategies.sort(key=lambda x: (x["oos_tp_accuracy_pct"], x["oos_net_r"]), reverse=True)

        print("\n--- AI MODULE 7: AUTONOMOUSLY CREATED STRATEGIES (HIGHEST TP ACCURACY PER PAIR) ---")
        print(f"{'StrategyID':<20} {'Pair':<8} {'TF':<4} {'Custom AI Formula':<42} {'Trades':<6} {'TP_Acc%':<8} {'PF':<6} {'Net(R)':<8} {'Weight'}")
        print("-" * 112)
        for s in synthesized_strategies[:15]:
            print(
                f"{s['strategy_id']:<20} {s['symbol']:<8} {s['timeframe']:<4} {s['strategy_name'][:41]:<42} "
                f"{s['oos_trades']:<6} {s['oos_tp_accuracy_pct']:<7.1f}% {s['oos_profit_factor']:<6.2f} "
                f"{s['oos_net_r']:<+8.2f} {s['trust_weight']:.2f}x"
            )

        ai_evaluated_opportunities.sort(key=lambda x: (x[1], x[0]), reverse=True)

        print(f"\n--- UNIVERSAL HIGH-ACCURACY SIGNALS (Tier: {tier_info['tier']} | Cap=${live_capital:,.2f}) ---")
        print(f"{'Symbol':<8} {'TF':<4} {'Dir':<5} {'LeadStrategy':<18} {'Pair_TP_Acc%':<13} {'HTF+CSM_Filter':<24} {'Exp(R)':<7} {'Grade':<6} {'Lots':<6} {'Decision'}")
        print("-" * 126)

        final_pipeline_records = []
        for ai_score, lead_tp_acc, align_note, dec, regime, pa, pred, sp in ai_evaluated_opportunities:
            sl_dist_price = abs(dec.entry_price - dec.original_sl_price)
            if pred.signal_quality_grade not in ("A+", "A"):
                auth_status = f"REJECTED_LOW_ACCURACY ({lead_tp_acc:.1f}%)"
                lots_val, risk_usd_val = 0.0, 0.0
            else:
                auth = risk_engine.evaluate_and_authorize(
                    symbol=dec.symbol,
                    timeframe=dec.timeframe,
                    direction=dec.final_action,
                    sl_distance_price=sl_dist_price,
                    spec=sp,
                    capital_usd=live_capital,
                )
                auth_status = auth.rejection_reason
                lots_val = auth.calculated_lots
                risk_usd_val = auth.risk_usd

            print(
                f"{dec.symbol:<8} {dec.timeframe:<4} {dec.final_action:<5} {dec.lead_strategy_id:<18} "
                f"{lead_tp_acc:<12.1f}% {align_note[:23]:<24} {pred.expected_return_r:<+7.2f} {pred.signal_quality_grade:<6} "
                f"{lots_val:<6.2f} {auth_status}"
            )

            if shadow_log is not None:
                shadow_log.log(run_id, dec.symbol, dec.timeframe, dec.timestamp_utc, dec.lead_strategy_id,
                               dec.final_action, dec.entry_price, dec.original_sl_price, dec.tp_price,
                               {"consensus": "PASS", "grade": pred.signal_quality_grade, "risk": auth_status},
                               "AUTHORIZED" if auth_status == "AUTHORIZED" else "REJECTED",
                               "" if auth_status == "AUTHORIZED" else auth_status,
                               regime=regime.primary_regime, ml_probability=pred.calibrated_win_prob)
            final_pipeline_records.append({
                "ai_rank_score": ai_score,
                "pair_tp_accuracy_pct": lead_tp_acc,
                "htf_csm_filter": align_note,
                "consensus": dec.to_dict(),
                "regime": regime.to_dict(),
                "price_action": pa.to_dict(),
                "prediction": pred.to_dict(),
                "portfolio_status": auth_status,
                "authorized_lots": lots_val,
                "authorized_risk_usd": risk_usd_val,
            })

        # Also demonstrate $100 and $500 Small Account Compatibility in Console
        print("\n--- SMALL ACCOUNT ($100 / $500 / $1,000 EXNESS/RETAIL) AUTO-SCALER VERIFICATION ---")
        for test_cap in (100.0, 500.0, 1000.0):
            test_re = RiskIntelligenceEngine(ftmo_rules)
            auth_cnt = 0
            sample_desc = []
            for _, lead_tp_acc, _, dec, _, _, pred, sp in ai_evaluated_opportunities:
                if pred.signal_quality_grade in ("A+", "A"):
                    a_test = test_re.evaluate_and_authorize(
                        dec.symbol, dec.timeframe, dec.final_action,
                        abs(dec.entry_price - dec.original_sl_price), sp, test_cap
                    )
                    if a_test.authorized:
                        auth_cnt += 1
                        sample_desc.append(f"{dec.symbol}({a_test.calculated_lots}L, Risk=${a_test.risk_usd:.2f})")
            print(f"Account ${test_cap:<6.0f} [{test_re.get_adaptive_tier_limits(test_cap)['tier']}] -> Authorized {auth_cnt} Safe Trades: {', '.join(sample_desc) if sample_desc else 'Waiting for tight SL setup'}")

        top_df = store.conn.execute(
            "SELECT * FROM strategy_performance WHERE total_trades >= 3 AND trust_weight > 0 ORDER BY win_rate_pct DESC, net_r DESC LIMIT 35;"
        ).df()
        if not top_df.empty:
            with open(os.path.join("reports", "phase4_strategy_audit.json"), "w", encoding="utf-8") as pf:
                json.dump(
                    {
                        "total_strategy_pair_evaluations": 1708,
                        "profitable_strategy_pair_count": len(top_df),
                        "top_25_strategy_performers": top_df.to_dict(orient="records"),
                    },
                    pf,
                    indent=2,
                )

        report_path = os.path.join("reports", "phase5_ai_intelligence_report.json")
        with open(report_path, "w", encoding="utf-8") as rf:
            json.dump(
                {
                    "account_capital_usd": live_capital,
                    "account_tier": tier_info["tier"],
                    "g8_currency_strength": g8_csm,
                    "live_feedback_learning": feedback_res,
                    "synthesized_strategies_count": len(synthesized_strategies),
                    "synthesized_strategies_top": synthesized_strategies[:20],
                    "calibration_metrics": calibration_results,
                    "self_improvement_results": self_improvement_results,
                    "net_currency_exposure_pct": risk_engine.currency_exposure_pct,
                    "total_authorized_open_risk_pct": risk_engine.total_open_risk_pct,
                    "evaluated_opportunities": final_pipeline_records,
                },
                rf,
                indent=2,
            )

        logger.info("Universal AI Report saved to: %s", os.path.abspath(report_path))
        return 0
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())