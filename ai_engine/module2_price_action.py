from __future__ import annotations
from dataclasses import dataclass, asdict
from typing import Dict, Any
import pandas as pd


@dataclass
class PriceActionContext:
    symbol: str
    timeframe: str
    swing_structure: str  # "HH_HL_BULL", "LH_LL_BEAR", "CONSOLIDATING"
    bos_detected: str     # "BULL_BOS", "BEAR_BOS", "NONE"
    liquidity_sweep: str  # "BULL_SWEEP", "BEAR_SWEEP", "NONE"
    false_breakout: bool
    displacement_score: float
    sr_proximity_atr: float
    pa_quality_multiplier: float

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class PriceActionIntelligence:
    """
    AI MODULE 2: PRICE ACTION INTELLIGENCE
    Analyzes swing highs/lows, HH/LL structure, BOS, liquidity sweeps,
    false breakouts, S/R proximity, and momentum displacement.
    """

    @staticmethod
    def analyze(df: pd.DataFrame, symbol: str, timeframe: str, idx: int = -1) -> PriceActionContext:
        if df is None or len(df) < 60:
            return PriceActionContext(
                symbol=symbol, timeframe=timeframe, swing_structure="UNKNOWN",
                bos_detected="NONE", liquidity_sweep="NONE", false_breakout=False,
                displacement_score=0.0, sr_proximity_atr=0.0, pa_quality_multiplier=1.0,
            )

        if idx < 0:
            idx = len(df) + idx
        r0 = df.iloc[idx]
        r1 = df.iloc[idx - 1]

        c0, o0, h0, l0 = float(r0["close"]), float(r0["open"]), float(r0["high"]), float(r0["low"])
        c1, h1, l1 = float(r1["close"]), float(r1["high"]), float(r1["low"])
        atr0 = max(float(r0["atr_14"]), 1e-9)

        sh10_0, sl10_0 = float(r0["sh_10"]), float(r0["sl_10"])
        sh20_0, sl20_0 = float(r0["sh_20"]), float(r0["sl_20"])
        sh45_0, sl45_0 = float(r0["sh_45"]), float(r0["sl_45"])

        # 1. Higher-High / Higher-Low vs Lower-High / Lower-Low structure
        if sh10_0 >= sh20_0 and sl10_0 > sl20_0:
            structure = "HH_HL_BULL"
        elif sh10_0 < sh20_0 and sl10_0 <= sl20_0:
            structure = "LH_LL_BEAR"
        else:
            structure = "CONSOLIDATING"

        # 2. Market Structure Break (BOS)
        if c0 > sh20_0 and c1 <= float(r1["sh_20"]):
            bos = "BULL_BOS"
        elif c0 < sl20_0 and c1 >= float(r1["sl_20"]):
            bos = "BEAR_BOS"
        else:
            bos = "NONE"

        # 3. Liquidity Sweep & False Breakout Detection
        if l0 < sl10_0 and c0 > sl10_0 and c0 > o0:
            sweep = "BULL_SWEEP"
        elif h0 > sh10_0 and c0 < sh10_0 and c0 < o0:
            sweep = "BEAR_SWEEP"
        else:
            sweep = "NONE"

        false_bo = (h1 > float(r1["sh_20"]) and c1 < float(r1["sh_20"]) and c0 < o0) or (
            l1 < float(r1["sl_20"]) and c1 > float(r1["sl_20"]) and c0 > o0
        )

        # 4. Momentum & Displacement Score
        body_atr = abs(c0 - o0) / atr0
        vol_ratio = float(r0.get("vol_ratio_20", 1.0))
        disp_score = round(min(3.0, body_atr * 0.7 + vol_ratio * 0.3), 2)

        # 5. Support & Resistance (45-bar S/R) proximity in ATR units
        dist_res_atr = abs(sh45_0 - c0) / atr0
        dist_sup_atr = abs(c0 - sl45_0) / atr0
        sr_prox = round(min(dist_res_atr, dist_sup_atr), 2)

        # Price action quality multiplier for aligning signals
        pa_mult = 1.0
        if bos != "NONE" or sweep != "NONE":
            pa_mult += 0.15
        if disp_score >= 1.2:
            pa_mult += 0.10
        if false_bo:
            pa_mult -= 0.15

        return PriceActionContext(
            symbol=symbol,
            timeframe=timeframe,
            swing_structure=structure,
            bos_detected=bos,
            liquidity_sweep=sweep,
            false_breakout=bool(false_bo),
            displacement_score=disp_score,
            sr_proximity_atr=sr_prox,
            pa_quality_multiplier=round(max(0.5, min(1.5, pa_mult)), 2),
        )