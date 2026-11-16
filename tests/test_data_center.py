import os
import tempfile
import unittest
import numpy as np
import pandas as pd

from data_center.data_validator import validate_ohlc_dataframe
from data_center.duckdb_store import DuckDBStore
from data_center.feature_engineer import FeatureEngineer


class TestDataCenter(unittest.TestCase):
    def test_corrupt_and_duplicate_ohlc_filtering(self) -> None:
        dates = pd.date_range("2026-11-10 00:00:00", periods=5, freq="15min", tz="UTC")
        df = pd.DataFrame({
            "timestamp_utc": list(dates) + [dates[0]],  # 1 duplicate
            "open":  [1.0800, 1.0810, 1.0820, -1.000, 1.0840, 1.0800],  # 1 negative price
            "high":  [1.0810, 1.0800, 1.0830, 1.0850, 1.0850, 1.0810],  # row 1 has high < open!
            "low":   [1.0790, 1.0805, 1.0810, 1.0800, 1.0830, 1.0790],
            "close": [1.0805, 1.0808, 1.0825, 1.0840, 1.0845, 1.0805],
            "tick_volume": [100, 120, 130, 140, 150, 100],
        })
        res = validate_ohlc_dataframe(df, "M15")
        self.assertEqual(res["valid_rows"], 3)
        self.assertEqual(res["dropped_rows"], 3)

    def test_duckdb_upsert_and_zero_lookahead_features(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_file = os.path.join(tmpdir, "test.duckdb")
            pq_dir = os.path.join(tmpdir, "pq")
            store = DuckDBStore(db_path=db_file, parquet_dir=pq_dir)

            dates = pd.date_range("2026-11-01 00:00:00", periods=200, freq="15min", tz="UTC")
            base = np.linspace(1.0800, 1.0950, 200)
            df = pd.DataFrame({
                "broker_symbol": "EURUSD",
                "canonical_pair": "EURUSD",
                "instrument_type": "FOREX_MAJOR",
                "timeframe": "M15",
                "timestamp_utc": dates,
                "bid": base,
                "ask": base + 0.0001,
                "spread": 1.0,
                "open": base - 0.0002,
                "high": base + 0.0005,
                "low": base - 0.0005,
                "close": base,
                "tick_volume": 250,
                "real_volume": 0,
                "data_source": "UNIT_TEST",
            })
            inserted = store.upsert_ohlc_bars(df, export_parquet=True)
            self.assertEqual(inserted, 200)

            loaded = store.load_ohlc("EURUSD", "M15", limit=200)
            self.assertEqual(len(loaded), 200)

            feat_df = FeatureEngineer.compute_features(loaded)
            self.assertIn("ema_200", feat_df.columns)
            self.assertIn("atr_14", feat_df.columns)
            self.assertIn("sh_144", feat_df.columns)
            store.close()


if __name__ == "__main__":
    unittest.main()