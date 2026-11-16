from __future__ import annotations
from dataclasses import dataclass, asdict
from typing import Dict, Any
import numpy as np
import pandas as pd


@dataclass
class MarketRegimeState:
    symbol: str
    timeframe: str
    primary_regime: str
    volatility_state: str
    trend_direction: str
    adx_value: float
    atr_ratio: float
    bb_width_atr: float
    regime_confidence: float
    timestamp_utc: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class MarketRegimeDetector:
    """
    AI MODULE 1: MARKET REGIME DETECTION
    Identifies Trending, Ranging, Breakout, Consolidation Squeeze,
    High/Low Volatility, and Reversal Exhaustion conditions.
    """

    @staticmethod
    def detect_regime(df: pd.DataFrame, symbol: str, timeframe: str, idx: int = -1) -> MarketRegimeState:
        if df is None or len(df) < 60:
            return MarketRegimeState(
                symbol=symbol, timeframe=timeframe, primary_regime="UNKNOWN",
                volatility_state="NORMAL", trend_direction="NEUTRAL",
                adx_value=0.0, atr_ratio=1.0, bb_width_atr=1.0,
                regime_confidence=0.0, timestamp_utc="",
            )

        if idx < 0:
            idx = len(df) + idx
        row = df.iloc[idx]
        prev = df.iloc[max(0, idx - 1)]

        c0 = float(row["close"])
        ema50 = float(row["ema_50"])
        ema200 = float(row["ema_200"])
        adx0 = float(row["adx_14"])
        atr0 = float(row["atr_14"])
        bb_width = float(row["bb_width_atr"])
        sh20 = float(row["sh_20"])
        sl20 = float(row["sl_20"])

        # Compare current ATR against 50-bar rolling median ATR
        window_start = max(0, idx - 50)
        median_atr = float(df["atr_14"].iloc[window_start : idx + 1].median())
        atr_ratio = round(atr0 / max(median_atr, 1e-9), 3)

        if atr_ratio >= 1.35:
            vol_state = "HIGH_VOLATILITY"
        elif atr_ratio <= 0.75:
            vol_state = "LOW_VOLATILITY"
        else:
            vol_state = "NORMAL_VOLATILITY"

        if c0 > ema50 > ema200:
            trend_dir = "BULLISH"
        elif c0 < ema50 < ema200:
            trend_dir = "BEARISH"
        else:
            trend_dir = "NEUTRAL"

        # Detect primary market regime
        dist_from_ema50_atr = abs(c0 - ema50) / max(atr0, 1e-9)
        is_breakout = (c0 > sh20 and float(prev["close"]) <= float(prev["sh_20"])) or (
            c0 < sl20 and float(prev["close"]) >= float(prev["sl_20"])
        )

        if dist_from_ema50_atr > 4.2 and atr_ratio > 1.3:
            primary = "REVERSAL_EXHAUSTION"
            conf = min(0.95, round(0.60 + (dist_from_ema50_atr - 4.0) * 0.1, 2))
        elif is_breakout and atr_ratio >= 1.05:
            primary = "BREAKOUT_EXPANSION"
            conf = min(0.95, round(0.65 + (atr_ratio - 1.0) * 0.25, 2))
        elif bb_width < 2.2 and adx0 < 20.0:
            primary = "CONSOLIDATION_SQUEEZE"
            conf = min(0.92, round(0.60 + (20.0 - adx0) * 0.02, 2))
        elif adx0 >= 25.0 and trend_dir == "BULLISH":
            primary = "TRENDING_BULL"
            conf = min(0.95, round(0.55 + (adx0 - 25.0) * 0.015, 2))
        elif adx0 >= 25.0 and trend_dir == "BEARISH":
            primary = "TRENDING_BEAR"
            conf = min(0.95, round(0.55 + (adx0 - 25.0) * 0.015, 2))
        else:
            primary = "RANGING_CHOP"
            conf = 0.65

        return MarketRegimeState(
            symbol=symbol,
            timeframe=timeframe,
            primary_regime=primary,
            volatility_state=vol_state,
            trend_direction=trend_dir,
            adx_value=round(adx0, 2),
            atr_ratio=atr_ratio,
            bb_width_atr=round(bb_width, 2),
            regime_confidence=conf,
            timestamp_utc=str(row["timestamp_utc"]),
        )