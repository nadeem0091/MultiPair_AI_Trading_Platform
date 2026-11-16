import json
import unittest
from strategies.base_strategy import StrategySignal
from strategies.engine_60 import StrategyEngine60, STRATEGY_CATALOG


class TestStrategyEngine60(unittest.TestCase):
    def setUp(self) -> None:
        with open("config/strategy_genomes.json", "r", encoding="utf-8-sig") as f:
            self.cfg = json.load(f)
        self.engine = StrategyEngine60(self.cfg)

    def test_all_60_strategies_cataloged(self) -> None:
        self.assertEqual(len(STRATEGY_CATALOG), 60)
        gann_strats = [v for v in STRATEGY_CATALOG.values() if v[2] == "G2_GANN_TIMECYCLE_9"]
        self.assertEqual(len(gann_strats), 9)

    def test_majority_vote_sell_beats_buy_with_original_sl(self) -> None:
        sigs = [
            StrategySignal("S01", 1, "Strat1", "G1", 960001, "EURUSD", "M15", "BUY",
                           1.1000, 1.0980, 1.1060, 0.0020, 20.0, 3.0, 1.0, "3Bar_FVG", "2026-11-16T11:30:00Z"),
            StrategySignal("S04", 4, "Strat4", "G1", 960004, "EURUSD", "M15", "SELL",
                           1.1000, 1.1018, 1.0946, 0.0018, 18.0, 3.0, 1.2, "2Bar_Eng", "2026-11-16T11:30:00Z"),
            StrategySignal("S21_G01", 21, "Gann1", "G2", 960021, "EURUSD", "M15", "SELL",
                           1.1000, 1.1025, 1.0925, 0.0025, 25.0, 3.0, 1.5, "Gann_9Bar", "2026-11-16T11:30:00Z"),
            StrategySignal("S50_I01", 50, "ICT_OTE", "G5", 960050, "EURUSD", "M15", "SELL",
                           1.1000, 1.1022, 1.0934, 0.0022, 22.0, 3.0, 1.1, "ICT_OTE", "2026-11-16T11:30:00Z"),
        ]
        dec = self.engine.build_consensus_decision(
            sigs, "EURUSD", "FOREX_MAJOR", "M15", 1.1000, 0.0001, "2026-11-16T11:30:00Z"
        )
        self.assertEqual(dec.final_action, "SELL")
        self.assertTrue(dec.conflict_detected)
        self.assertEqual(dec.sell_votes, 3)
        self.assertEqual(dec.buy_votes, 1)
        # Safest structural Sell SL must be the highest swing high among the 3 SELL voters (1.1025)
        self.assertAlmostEqual(dec.original_sl_price, 1.1025, places=5)
        self.assertAlmostEqual(dec.tp_price, 1.1000 - 0.0025 * 3.0, places=5)

    def test_tie_conflict_is_skipped(self) -> None:
        sigs = [
            StrategySignal("S01", 1, "Strat1", "G1", 960001, "GBPUSD", "H1", "BUY",
                           1.3000, 1.2970, 1.3090, 0.0030, 30.0, 3.0, 1.0, "FVG", "2026-11-16T11:00:00Z"),
            StrategySignal("S04", 4, "Strat4", "G1", 960004, "GBPUSD", "H1", "SELL",
                           1.3000, 1.3030, 1.2910, 0.0030, 30.0, 3.0, 1.0, "Eng", "2026-11-16T11:00:00Z"),
        ]
        dec = self.engine.build_consensus_decision(
            sigs, "GBPUSD", "FOREX_MAJOR", "H1", 1.3000, 0.0001, "2026-11-16T11:00:00Z"
        )
        self.assertEqual(dec.final_action, "HOLD_CONFLICT")
        self.assertTrue(dec.conflict_detected)


if __name__ == "__main__":
    unittest.main()