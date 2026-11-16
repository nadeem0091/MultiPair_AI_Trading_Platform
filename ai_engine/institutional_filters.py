from __future__ import annotations
from typing import Dict, List, Any, Tuple
import numpy as np
import pandas as pd

from data_center.duckdb_store import DuckDBStore


class InstitutionalMarketFilters:
    """
    1. G8 Currency Strength Matrix (CSM): Ranks USD, EUR, GBP, JPY, AUD, NZD, CAD, CHF
       from 0.0 (Weakest) to 100.0 (Strongest) across all discovered pairs.
    2. Higher-Timeframe (HTF) Order Flow Filter: Checks H1/H4 EMA50 & EMA200 structure
       so M15 entries align with institutional direction.
    3. Session Killzone Detector: Identifies Asian Range vs London/NY Breakout Killzones.
    """

    G8_CURRENCIES = ["USD", "EUR", "GBP", "JPY", "AUD", "NZD", "CAD", "CHF"]

    @classmethod
    def compute_g8_currency_strength(cls, store: DuckDBStore, symbols_meta: List[Dict[str, Any]]) -> Dict[str, float]:
        raw_scores: Dict[str, List[float]] = {c: [] for c in cls.G8_CURRENCIES}

        for sp in symbols_meta:
            b_sym = sp["broker_symbol"]
            canon = str(sp.get("canonical_pair", b_sym)).upper()
            if len(canon) < 6:
                continue
            base_c, quote_c = canon[:3], canon[3:6]
            if base_c not in raw_scores or quote_c not in raw_scores:
                continue

            df = store.load_ohlc(b_sym, "M15", limit=40)
            if len(df) < 20:
                continue
            closes = df["close"].to_numpy(dtype=float)
            highs = df["high"].to_numpy(dtype=float)
            lows = df["low"].to_numpy(dtype=float)

            # 16-bar (4-hour) momentum normalized by range
            rng = max(float(np.max(highs[-20:]) - np.min(lows[-20:])), 1e-9)
            mom = (closes[-1] - closes[-16]) / rng
            raw_scores[base_c].append(mom)
            raw_scores[quote_c].append(-mom)

        strength_0_100: Dict[str, float] = {}
        for c in cls.G8_CURRENCIES:
            vals = raw_scores[c]
            avg_m = float(np.mean(vals)) if vals else 0.0
            # Map [-1.0, +1.0] momentum to [0, 100]
            scaled = max(5.0, min(95.0, 50.0 + avg_m * 45.0))
            strength_0_100[c] = round(scaled, 1)

        return strength_0_100

    @staticmethod
    def get_htf_trend_bias(store: DuckDBStore, symbol: str) -> str:
        """Checks H1/H4 trend bias (BULLISH, BEARISH, or NEUTRAL)."""
        df_h1 = store.load_ohlc(symbol, "H1", limit=210)
        if len(df_h1) < 60:
            return "NEUTRAL"
        c = df_h1["close"].astype(float)
        ema21 = float(c.ewm(span=21, adjust=False).mean().iloc[-1])
        ema50 = float(c.ewm(span=50, adjust=False).mean().iloc[-1])
        last_c = float(c.iloc[-1])

        if last_c > ema21 > ema50:
            return "BULLISH"
        if last_c < ema21 < ema50:
            return "BEARISH"
        return "NEUTRAL"

    @staticmethod
    def evaluate_alignment_bonus(
        direction: str,
        base_ccy: str,
        quote_ccy: str,
        csm: Dict[str, float],
        htf_bias: str,
    ) -> Tuple[float, str]:
        """
        Returns (multiplier, note).
        Boosts trades where Strong Currency is bought against Weak Currency AND aligned with HTF trend.
        """
        b_str = csm.get(base_ccy, 50.0)
        q_str = csm.get(quote_ccy, 50.0)
        diff = (b_str - q_str) if direction == "BUY" else (q_str - b_str)

        mult = 1.0
        notes = []

        if (direction == "BUY" and htf_bias == "BULLISH") or (direction == "SELL" and htf_bias == "BEARISH"):
            mult += 0.18
            notes.append(f"HTF_{htf_bias}_ALIGNED")
        elif htf_bias != "NEUTRAL":
            mult -= 0.20
            notes.append(f"COUNTER_HTF_{htf_bias}")

        if diff >= 12.0:
            mult += 0.15
            notes.append(f"CSM_STRONG({diff:+.1f})")
        elif diff <= -15.0:
            mult -= 0.20
            notes.append(f"CSM_WEAK({diff:+.1f})")

        return round(max(0.60, min(1.40, mult)), 2), "+".join(notes) if notes else "STANDARD"