import json
import unittest
import numpy as np
import pandas as pd

from data_center.feature_engineer import FeatureEngineer
from ai_engine.module1_regime_detector import MarketRegimeDetector
from ai_engine.module2_price_action import PriceActionIntelligence
from ai_engine.module4_trade_predictor import CalibratedTradePredictor
from ai_engine.module5_risk_intel import RiskIntelligenceEngine
from strategies.base_strategy import ConsensusDecision


class TestAIEngine6Modules(unittest.TestCase):
    def setUp(self) -> None:
        np.random.seed(42)
        dates = pd.date_range("2026-10-01 00:00:00", periods=360, freq="15min", tz="UTC")
        t = np.arange(360)
        wave = 1.0800 + 0.0080 * np.sin(t / 6.0) + np.random.normal(0, 0.0005, 360)
        raw_df = pd.DataFrame({
            "timestamp_utc": dates,
            "open": wave - 0.0002,
            "high": wave + 0.0006,
            "low": wave - 0.0006,
            "close": wave,
            "tick_volume": np.random.randint(150, 700, 360),
        })
        self.feat_df = FeatureEngineer.compute_features(raw_df)

    def test_module1_and_module2_regime_and_price_action(self) -> None:
        reg = MarketRegimeDetector.detect_regime(self.feat_df, "EURUSD", "M15")
        self.assertIn(reg.primary_regime, {
            "TRENDING_BULL", "TRENDING_BEAR", "BREAKOUT_EXPANSION",
            "CONSOLIDATION_SQUEEZE", "RANGING_CHOP", "REVERSAL_EXHAUSTION"
        })
        pa = PriceActionIntelligence.analyze(self.feat_df, "EURUSD", "M15")
        self.assertGreaterEqual(pa.pa_quality_multiplier, 0.5)

    def test_module4_calibrated_probabilities(self) -> None:
        predictor = CalibratedTradePredictor()
        metrics = predictor.train_and_calibrate_symbol(self.feat_df, "EURUSD")
        self.assertIn("brier_oos", metrics)

        dummy_dec = ConsensusDecision(
            symbol="EURUSD", asset_class="FOREX_MAJOR", timeframe="M15",
            final_action="BUY", buy_votes=5, sell_votes=0,
            weighted_buy_score=6.5, weighted_sell_score=0.0,
            conflict_detected=False, lead_strategy_id="S01",
            lead_strategy_name="SMC FVG", lead_magic_number=960001,
            entry_price=1.1000, original_sl_price=1.0980, tp_price=1.1060,
            sl_pips=20.0, rr_ratio=3.0, opportunity_rank_score=70.0,
            voting_strategies=["S01"], decision_reason="Test", timestamp_utc="2026-11-16T12:00:00Z"
        )
        pred = predictor.predict_opportunity(self.feat_df, dummy_dec, spread_pips=0.2)
        self.assertGreaterEqual(pred.calibrated_win_prob, 0.15)
        self.assertLessEqual(pred.calibrated_win_prob, 0.72)

    def test_module5_correlated_usd_exposure_blocking(self) -> None:
        with open("config/ftmo_rules.json", "r", encoding="utf-8-sig") as f:
            rules = json.load(f)
        risk_eng = RiskIntelligenceEngine(rules)

        spec_eu = {"base_currency": "EUR", "quote_currency": "USD", "tick_size": 0.00001, "tick_value": 1.0, "volume_min": 0.01, "volume_max": 100.0, "volume_step": 0.01}
        spec_gu = {"base_currency": "GBP", "quote_currency": "USD", "tick_size": 0.00001, "tick_value": 1.0, "volume_min": 0.01, "volume_max": 100.0, "volume_step": 0.01}
        spec_au = {"base_currency": "AUD", "quote_currency": "USD", "tick_size": 0.00001, "tick_value": 1.0, "volume_min": 0.01, "volume_max": 100.0, "volume_step": 0.01}
        spec_nu = {"base_currency": "NZD", "quote_currency": "USD", "tick_size": 0.00001, "tick_value": 1.0, "volume_min": 0.01, "volume_max": 100.0, "volume_step": 0.01}

        a1 = risk_eng.evaluate_and_authorize("EURUSD", "M15", "SELL", 0.0020, spec_eu, 10000.0)
        a2 = risk_eng.evaluate_and_authorize("GBPUSD", "M15", "SELL", 0.0020, spec_gu, 10000.0)
        a3 = risk_eng.evaluate_and_authorize("AUDUSD", "M15", "SELL", 0.0020, spec_au, 10000.0)
        a4 = risk_eng.evaluate_and_authorize("NZDUSD", "M15", "SELL", 0.0020, spec_nu, 10000.0)

        self.assertTrue(a1.authorized)
        self.assertTrue(a2.authorized)
        self.assertTrue(a3.authorized)
        self.assertFalse(a4.authorized)
        self.assertIn("CORRELATED_USD_EXPOSURE_CAP", a4.rejection_reason)


if __name__ == "__main__":
    unittest.main()