import tempfile
import unittest
from core.bridge_server import AtomicMQL5Bridge


class TestBridgeProtocol(unittest.TestCase):
    def test_atomic_signal_publish_and_duplicate_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            bridge = AtomicMQL5Bridge(bridge_dir=tmpdir)
            hb = bridge.send_heartbeat("UNIT_TEST")
            self.assertIn("python_heartbeat_epoch", hb)

            # 1. Unauthorized portfolio risk must be rejected
            r_unauth = bridge.publish_validated_signal(
                symbol="EURUSD", direction="SELL", strategy_id="S02", magic_number=960002,
                entry_price=1.1000, stop_loss=1.1025, take_profit=1.0925,
                lots=0.50, risk_percent=0.50, max_spread_pips=2.0,
                model_version="v5.0", portfolio_risk_authorized=False,
                decision_reason="Test Unauth", custom_signal_id="SIG_TEST_001"
            )
            self.assertFalse(r_unauth["published"])

            # 2. Authorized signal publishes atomically
            r_ok = bridge.publish_validated_signal(
                symbol="EURUSD", direction="SELL", strategy_id="S02", magic_number=960002,
                entry_price=1.1000, stop_loss=1.1025, take_profit=1.0925,
                lots=0.50, risk_percent=0.50, max_spread_pips=2.0,
                model_version="v5.0", portfolio_risk_authorized=True,
                decision_reason="Test Auth", custom_signal_id="SIG_TEST_001"
            )
            self.assertTrue(r_ok["published"])

            # 3. Duplicate signal ID must be blocked
            r_dup = bridge.publish_validated_signal(
                symbol="EURUSD", direction="SELL", strategy_id="S02", magic_number=960002,
                entry_price=1.1000, stop_loss=1.1025, take_profit=1.0925,
                lots=0.50, risk_percent=0.50, max_spread_pips=2.0,
                model_version="v5.0", portfolio_risk_authorized=True,
                decision_reason="Test Dup", custom_signal_id="SIG_TEST_001"
            )
            self.assertFalse(r_dup["published"])
            self.assertIn("DUPLICATE_SIGNAL_ID", r_dup["reason"])


if __name__ == "__main__":
    unittest.main()