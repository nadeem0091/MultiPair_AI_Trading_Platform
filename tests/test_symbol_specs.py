import unittest
from core.symbol_discovery import classify_symbol_name, compute_pip_size


class TestSymbolDiscoveryMath(unittest.TestCase):
    def test_forex_major_and_suffix_detection(self) -> None:
        canon, a_cls, base_c, quote_c, pre, suf = classify_symbol_name("EURUSD.pro")
        self.assertEqual(canon, "EURUSD")
        self.assertEqual(a_cls, "FOREX_MAJOR")
        self.assertEqual(base_c, "EUR")
        self.assertEqual(quote_c, "USD")
        self.assertEqual(pre, "")
        self.assertEqual(suf, ".pro")

    def test_exness_m_suffix_and_cross_detection(self) -> None:
        canon, a_cls, base_c, quote_c, pre, suf = classify_symbol_name("GBPJPYm")
        self.assertEqual(canon, "GBPJPY")
        self.assertEqual(a_cls, "FOREX_CROSS")
        self.assertEqual(base_c, "GBP")
        self.assertEqual(quote_c, "JPY")
        self.assertEqual(suf, "m")

    def test_exotic_pair_classification(self) -> None:
        canon, a_cls, base_c, quote_c, _, _ = classify_symbol_name("USDTRY")
        self.assertEqual(canon, "USDTRY")
        self.assertEqual(a_cls, "FOREX_EXOTIC")
        self.assertEqual(base_c, "USD")
        self.assertEqual(quote_c, "TRY")

    def test_gold_is_never_classified_as_forex(self) -> None:
        _, a_cls, _, _, _, _ = classify_symbol_name("XAUUSDm", r"Metals\XAUUSDm")
        self.assertEqual(a_cls, "METAL")

    def test_pip_size_calculations(self) -> None:
        self.assertAlmostEqual(compute_pip_size(5, 0.00001, "FOREX_MAJOR"), 0.0001)
        self.assertAlmostEqual(compute_pip_size(3, 0.001, "FOREX_CROSS"), 0.01)
        self.assertAlmostEqual(compute_pip_size(2, 0.01, "METAL"), 0.1)


if __name__ == "__main__":
    unittest.main()
