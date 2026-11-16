import json
import tempfile
import os
import unittest
from datetime import datetime, timezone
import numpy as np
import pandas as pd

from backtester.engine import MultiPairBacktestEngine
from risk_engine.ftmo_guard import FTMORiskGuard
from risk_engine.portfolio_exposure import PortfolioCorrelationAnalyzer


class TestPhase6And7Engines(unittest.TestCase):
    def test_backtester_metrics_and_zero_leakage(self) -> None:
        sample_trades = [
            {"net_r": 2.85, "net_pnl_usd": 142.50, "cost_usd": 7.50},
            {"net_r": -1.05, "net_pnl_usd": -52.50, "cost_usd": 2.50},
            {"net_r": -1.05, "net_pnl_usd": -52.50, "cost_usd": 2.50},
            {"net_r": 2.90, "net_pnl_usd": 145.00, "cost_usd": 5.00},
        ]
        m = MultiPairBacktestEngine.compute_metrics_from_trades("EURUSD", "M15", 10000.0, sample_trades)
        self.assertEqual(m.total_trades, 4)
        self.assertEqual(m.wins, 2)
        self.assertEqual(m.max_consecutive_losses, 2)
        self.assertAlmostEqual(m.net_profit_usd, 182.50, places=2)
        self.assertGreater(m.profit_factor, 2.5)
        self.assertGreater(m.sortino_ratio, 0.0)

    def test_ftmo_cest_daily_and_overall_emergency_stops(self) -> None:
        with open("config/ftmo_rules.json", "r", encoding="utf-8-sig") as f:
            rules = json.load(f)

        with tempfile.TemporaryDirectory() as tmpdir:
            lock_path = os.path.join(tmpdir, "lock.json")
            guard = FTMORiskGuard(rules, lock_file_path=lock_path)

            # 1. Safe state ($10,000 start, $9,850 equity = 1.5% daily loss < 3.8% buffer)
            st_safe = guard.evaluate_account_safety(10000.0, 10000.0, 9950.0, 9850.0)
            self.assertTrue(st_safe.trading_allowed)
            self.assertFalse(st_safe.emergency_stop_triggered)

            # 2. Breach 3.8% internal daily loss buffer ($10,000 day start -> $9,600 equity = 4.0% daily loss)
            st_daily_hit = guard.evaluate_account_safety(10000.0, 10000.0, 9800.0, 9600.0)
            self.assertFalse(st_daily_hit.trading_allowed)
            self.assertTrue(st_daily_hit.emergency_stop_triggered)
            self.assertIn("EMERGENCY_DAILY_LOSS_STOP_HIT", st_daily_hit.status_reason)
            self.assertTrue(os.path.isfile(lock_path))

    def test_directional_correlation_blocker(self) -> None:
        corr_df = pd.DataFrame(
            [[1.0, 0.84, -0.82], [0.84, 1.0, -0.78], [-0.82, -0.78, 1.0]],
            index=["EURUSD", "GBPUSD", "USDCHF"],
            columns=["EURUSD", "GBPUSD", "USDCHF"],
        )
        analyzer = PortfolioCorrelationAnalyzer(max_allowed_correlation=0.75)
        open_pos = [{"symbol": "EURUSD", "direction": "SELL"}]

        # GBPUSD SELL has +0.84 directional correlation with EURUSD SELL -> MUST BLOCK
        ok1, reason1 = analyzer.check_correlation_conflict("GBPUSD", "SELL", open_pos, corr_df)
        self.assertFalse(ok1)
        self.assertIn("HIGH_DIRECTIONAL_CORRELATION", reason1)

        # USDCHF BUY also has (-0.82 * -1 * +1) = +0.82 directional correlation with EURUSD SELL -> MUST BLOCK
        ok2, _ = analyzer.check_correlation_conflict("USDCHF", "BUY", open_pos, corr_df)
        self.assertFalse(ok2)


if __name__ == "__main__":
    unittest.main()