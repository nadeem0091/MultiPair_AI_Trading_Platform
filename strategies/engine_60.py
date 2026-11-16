from __future__ import annotations
import math
from typing import Dict, List, Any, Tuple
import pandas as pd

from strategies.base_strategy import StrategySignal, ConsensusDecision

MAGIC_BASE_60 = 960000

STRATEGY_CATALOG: Dict[int, Tuple[str, str, str]] = {
    1:  ("S01", "EMA50 + SMC BOS/FVG", "G1_MEGAMATRIX_20"),
    2:  ("S02", "NoFilter + SMC BOS/FVG", "G1_MEGAMATRIX_20"),
    3:  ("S03", "EMA200 + SMC BOS/FVG", "G1_MEGAMATRIX_20"),
    4:  ("S04", "EMA50>200 + Engulfing", "G1_MEGAMATRIX_20"),
    5:  ("S05", "EMA50>200 + MACD Cross", "G1_MEGAMATRIX_20"),
    6:  ("S06", "EMA200 + Supertrend Flip", "G1_MEGAMATRIX_20"),
    7:  ("S07", "EMA50>200 + SMC BOS/FVG", "G1_MEGAMATRIX_20"),
    8:  ("S08", "EMA50 + Engulfing", "G1_MEGAMATRIX_20"),
    9:  ("S09", "EMA50 + MACD Cross", "G1_MEGAMATRIX_20"),
    10: ("S10", "NoFilter + MACD ZeroBounce", "G1_MEGAMATRIX_20"),
    11: ("S11", "EMA50 + Supertrend Flip", "G1_MEGAMATRIX_20"),
    12: ("S12", "NoFilter + Supertrend Flip", "G1_MEGAMATRIX_20"),
    13: ("S13", "EMA50 + MACD ZeroBounce", "G1_MEGAMATRIX_20"),
    14: ("S14", "EMA200 + EMA 9x21 Cross", "G1_MEGAMATRIX_20"),
    15: ("S15", "EMA200 + Engulfing", "G1_MEGAMATRIX_20"),
    16: ("S16", "ADX>25 + EMA100 + Supertrend", "G1_MEGAMATRIX_20"),
    17: ("S17", "EMA50>200 + Donchian 20 BO", "G1_MEGAMATRIX_20"),
    18: ("S18", "ADX>25 + EMA100 + Engulfing", "G1_MEGAMATRIX_20"),
    19: ("S19", "EMA50>200 + Donchian 50 BO", "G1_MEGAMATRIX_20"),
    20: ("S20", "EMA50>200 + EMA 9x21 Cross", "G1_MEGAMATRIX_20"),
    21: ("S21_G01", "Gann Triple Cycle (9+45+90 BO)", "G2_GANN_TIMECYCLE_9"),
    22: ("S22_G02", "Gann 144 Master + 1x1 Angle", "G2_GANN_TIMECYCLE_9"),
    23: ("S23_G03", "Gann Law of Seven (49-Bar BO)", "G2_GANN_TIMECYCLE_9"),
    24: ("S24_G04", "Gann Square of 9 + 45-Cycle", "G2_GANN_TIMECYCLE_9"),
    25: ("S25_G05", "Gann Time-Velocity 2x1", "G2_GANN_TIMECYCLE_9"),
    26: ("S26_G06", "Gann 45x45 Equi-Square BO", "G2_GANN_TIMECYCLE_9"),
    27: ("S27_G07", "Gann Solar 45d + 21-Bar BO", "G2_GANN_TIMECYCLE_9"),
    28: ("S28_G08", "Gann 45-Cycle + 3-Bar Pullback", "G2_GANN_TIMECYCLE_9"),
    29: ("S29_G09", "Gann 360-Deg Time Wheel + SQ9", "G2_GANN_TIMECYCLE_9"),
    30: ("S30_V01", "Wyckoff Jump Across Creek (JAC)", "G3_VSA_WYCKOFF_10"),
    31: ("S31_V02", "VSA No Supply / No Demand Test", "G3_VSA_WYCKOFF_10"),
    32: ("S32_V03", "VSA Stopping Volume Absorption", "G3_VSA_WYCKOFF_10"),
    33: ("S33_V04", "Wyckoff Spring & Upthrust Trap", "G3_VSA_WYCKOFF_10"),
    34: ("S34_V05", "VSA Effort vs Result Breakout", "G3_VSA_WYCKOFF_10"),
    35: ("S35_V06", "VSA Shakeout + Confirmation", "G3_VSA_WYCKOFF_10"),
    36: ("S36_V07", "VSA Climax Exhaustion Reversal", "G3_VSA_WYCKOFF_10"),
    37: ("S37_V08", "VSA 2-Bar High-Volume Reversal", "G3_VSA_WYCKOFF_10"),
    38: ("S38_V09", "VSA Dry-Up Low Volume Pullback", "G3_VSA_WYCKOFF_10"),
    39: ("S39_V10", "Wyckoff SOS / SOW Wide Thrust", "G3_VSA_WYCKOFF_10"),
    40: ("S40_C08", "Harami Inside-Bar Mother BO", "G4_CANDLESTICK_10"),
    41: ("S41_C02", "Marubozu Momentum Impulse", "G4_CANDLESTICK_10"),
    42: ("S42_C06", "Price-Action Engulfing Trend", "G4_CANDLESTICK_10"),
    43: ("S43_C04", "Spinning Top Compression BO", "G4_CANDLESTICK_10"),
    44: ("S44_C17", "3-Bar Williams Fractal BO", "G4_CANDLESTICK_10"),
    45: ("S45_C15", "Three Outside Up / Down", "G4_CANDLESTICK_10"),
    46: ("S46_C01", "Pinbar Hammer / Shooting Star", "G4_CANDLESTICK_10"),
    47: ("S47_C07", "Piercing Line / Dark Cloud", "G4_CANDLESTICK_10"),
    48: ("S48_C10", "Kicker Momentum Flip", "G4_CANDLESTICK_10"),
    49: ("S49_C19", "Three-Line Strike Breakout", "G4_CANDLESTICK_10"),
    50: ("S50_I01", "ICT OTE 62%-79% Fib Retrace", "G5_ICT_SMC_8"),
    51: ("S51_I02", "SMC Mitigation Block BOS", "G5_ICT_SMC_8"),
    52: ("S52_I03", "SMC Order Block Retest", "G5_ICT_SMC_8"),
    53: ("S53_I04", "ICT Turtle Soup Liquidity Sweep", "G5_ICT_SMC_8"),
    54: ("S54_I05", "SMC Breaker Block Flip", "G5_ICT_SMC_8"),
    55: ("S55_I06", "ICT FVG + Market Structure Shift", "G5_ICT_SMC_8"),
    56: ("S56_I07", "ICT Power of 3 Manipulation BO", "G5_ICT_SMC_8"),
    57: ("S57_I08", "SMC Displacement High-Vol Impulse", "G5_ICT_SMC_8"),
    58: ("S58_B01", "Classic Donchian 20 Trend BO", "G6_CORE_BREAKOUT_3"),
    59: ("S59_B02", "Bollinger Volatility Squeeze BO", "G6_CORE_BREAKOUT_3"),
    60: ("S60_B03", "Triple EMA 9x21x50 Crossover", "G6_CORE_BREAKOUT_3"),
}


def universal_sq9_scale(price: float) -> float:
    if price <= 0:
        return 1.0
    scale = 1.0
    while price * scale < 1000.0:
        scale *= 10.0
    while price * scale > 99999.0:
        scale /= 10.0
    return scale


class StrategyEngine60:
    """
    Evaluates all 60 strategies on an engineered DataFrame at any bar index `idx`
    using instrument-aware parameters and True Original Structural Stop Losses.
    """

    def __init__(self, genome_config: Dict[str, Any]) -> None:
        self.genome_config = genome_config

    def get_symbol_params(self, symbol: str, asset_class: str) -> Dict[str, Any]:
        defaults = self.genome_config.get("asset_class_defaults", {})
        base_params = dict(defaults.get(asset_class, defaults.get("FOREX_MAJOR", {
            "sl_buffer_atr": 0.15,
            "min_sl_pips": 3.0,
            "max_sl_pips": 75.0,
            "rr_ratio": 3.0,
            "vol_Ratio_threshold": 1.05,
            "adx_trend_threshold": 23.0,
            "equi_square_min": 0.12,
            "equi_square_max": 0.30,
        })))
        overrides = self.genome_config.get("per_symbol_overrides", {}).get(symbol, {})
        base_params.update(overrides)
        return base_params

    def evaluate_bar_signals(
        self,
        df: pd.DataFrame,
        idx: int,
        symbol: str,
        asset_class: str,
        timeframe: str,
        pip_size: float,
        strategy_weights: Dict[str, float] | None = None,
    ) -> List[StrategySignal]:
        if idx < 150 or idx >= len(df):
            return []

        params = self.get_symbol_params(symbol, asset_class)
        enabled_groups = self.genome_config.get("enabled_groups", {})
        disabled_strats = set(self.genome_config.get("disabled_strategies", []))

        row0 = df.iloc[idx]
        row1 = df.iloc[idx - 1]
        row2 = df.iloc[idx - 2]
        row3 = df.iloc[idx - 3]

        c0, o0, h0, l0, v0 = float(row0["close"]), float(row0["open"]), float(row0["high"]), float(row0["low"]), float(row0["tick_volume"])
        c1, o1, h1, l1, v1 = float(row1["close"]), float(row1["open"]), float(row1["high"]), float(row1["low"]), float(row1["tick_volume"])
        c2, o2, h2, l2, v2 = float(row2["close"]), float(row2["open"]), float(row2["high"]), float(row2["low"]), float(row2["tick_volume"])
        c3, o3, h3, l3, v3 = float(row3["close"]), float(row3["open"]), float(row3["high"]), float(row3["low"]), float(row3["tick_volume"])

        atr0 = float(row0["atr_14"])
        atr1 = float(row1["atr_14"])
        atr2 = float(row2["atr_14"])
        if atr0 <= 0 or math.isnan(atr0):
            return []

        ema9_0, ema9_1 = float(row0["ema_9"]), float(row1["ema_9"])
        ema21_0, ema21_1 = float(row0["ema_21"]), float(row1["ema_21"])
        ema45_0 = float(row0["ema_45"])
        ema50_0 = float(row0["ema_50"])
        ema90_0 = float(row0["ema_90"])
        ema100_0 = float(row0["ema_100"])
        ema144_0 = float(row0["ema_144"])
        ema200_0 = float(row0["ema_200"])

        macdM0 = float(row0["macd_main"])
        hist0, hist1 = float(row0["macd_hist"]), float(row1["macd_hist"])
        adx0 = float(row0["adx_14"])

        sh9_0, sl9_0 = float(row0["sh_9"]), float(row0["sl_9"])
        sh10_0, sl10_0 = float(row0["sh_10"]), float(row0["sl_10"])
        sh10_1, sl10_1 = float(row1["sh_10"]), float(row1["sl_10"])
        donH20_0, donL20_0 = float(row0["sh_20"]), float(row0["sl_20"])
        donH20_1, donL20_1 = float(row1["sh_20"]), float(row1["sl_20"])
        sh21_0, sl21_0 = float(row0["sh_21"]), float(row0["sl_21"])
        sh21_1, sl21_1 = float(row1["sh_21"]), float(row1["sl_21"])
        sh45_0, sl45_0 = float(row0["sh_45"]), float(row0["sl_45"])
        sh45_1, sl45_1 = float(row1["sh_45"]), float(row1["sl_45"])
        sh49_0, sl49_0 = float(row0["sh_49"]), float(row0["sl_49"])
        sh49_1, sl49_1 = float(row1["sh_49"]), float(row1["sl_49"])
        donH50_0, donL50_0 = float(row0["sh_50"]), float(row0["sl_50"])
        donH50_1, donL50_1 = float(row1["sh_50"]), float(row1["sl_50"])
        sh90_0, sl90_0 = float(row0["sh_90"]), float(row0["sl_90"])
        sh90_1, sl90_1 = float(row1["sh_90"]), float(row1["sl_90"])
        sh144_0, sl144_0 = float(row0["sh_144"]), float(row0["sl_144"])
        sh144_1, sl144_1 = float(row1["sh_144"]), float(row1["sl_144"])

        rng0 = max(h0 - l0, 1e-9)
        rng1 = max(h1 - l1, 1e-9)
        body0 = abs(c0 - o0)
        body1 = abs(c1 - o1)
        cPos0 = (c0 - l0) / rng0
        cPos1 = (c1 - l1) / rng1
        uWick0 = h0 - max(c0, o0)
        lWick0 = min(c0, o0) - l0
        uWick1 = h1 - max(c1, o1)
        lWick1 = min(c1, o1) - l1

        avgRng0 = float(row0["avg_range_20"])
        avgVol0 = float(row0["avg_vol_20"])
        avgRng1 = float(row1["avg_range_20"])
        avgVol1 = float(row1["avg_vol_20"])
        vol_mult = float(params.get("vol_Ratio_threshold", 1.05))
        highVol = v0 > (avgVol0 * vol_mult)

        # Original Structural Stop Loss Anchor Prices (with pair-specific ATR buffer)
        buf = float(params.get("sl_buffer_atr", 0.15)) * atr0
        low1Bar, hi1Bar = l0 - buf, h0 + buf
        low2Bar, hi2Bar = min(l0, l1) - buf, max(h0, h1) + buf
        low3Bar, hi3Bar = min(l0, l1, l2) - buf, max(h0, h1, h2) + buf
        low4Bar, hi4Bar = min(l0, l1, l2, l3) - buf, max(h0, h1, h2, h3) + buf

        swLow9, swHi9 = min(l0, sl9_0) - buf, max(h0, sh9_0) + buf
        swLow20, swHi20 = min(l0, donL20_0) - buf, max(h0, donH20_0) + buf
        swLow21, swHi21 = min(l0, sl21_0) - buf, max(h0, sh21_0) + buf
        swLow45, swHi45 = min(l0, sl45_0) - buf, max(h0, sh45_0) + buf
        swLow49, swHi49 = min(l0, sl49_0) - buf, max(h0, sh49_0) + buf
        swLow50, swHi50 = min(l0, donL50_0) - buf, max(h0, donH50_0) + buf

        adx_thresh = float(params.get("adx_trend_threshold", 23.0))
        t1_b, t1_s = True, True
        t2_b, t2_s = (c0 > ema50_0), (c0 < ema50_0)
        t3_b, t3_s = (c0 > ema200_0), (c0 < ema200_0)
        t4_b, t4_s = (c0 > ema50_0 and ema50_0 > ema200_0), (c0 < ema50_0 and ema50_0 < ema200_0)
        t5_b, t5_s = (c0 > ema100_0 and adx0 > adx_thresh), (c0 < ema100_0 and adx0 > adx_thresh)

        e1_b, e1_s = (ema9_1 <= ema21_1 and ema9_0 > ema21_0), (ema9_1 >= ema21_1 and ema9_0 < ema21_0)
        e2_b, e2_s = (c0 > donH20_0 and c1 <= donH20_1), (c0 < donL20_0 and c1 >= donL20_1)
        e3_b, e3_s = (c0 > donH50_0 and c1 <= donH50_1), (c0 < donL50_0 and c1 >= donL50_1)
        e6_b, e6_s = (hist1 < 0 and hist0 > 0), (hist1 > 0 and hist0 < 0)
        nearZero1 = abs(hist1) < (atr1 * 0.10)
        e7_b, e7_s = (nearZero1 and hist0 > hist1 and macdM0 > 0), (nearZero1 and hist0 < hist1 and macdM0 < 0)
        e8_b, e8_s = (c1 < o1 and c0 > o0 and c0 > o1 and o0 <= c1), (c1 > o1 and c0 < o0 and c0 < o1 and o0 >= c1)
        e9_b, e9_s = (l0 > h2 and c1 > o1 and c0 > donH20_1), (h0 < l2 and c1 < o1 and c0 < donL20_1)

        stUp1, stDn1 = (h1 + l1) / 2.0 + 3.0 * atr1, (h1 + l1) / 2.0 - 3.0 * atr1
        stUp2, stDn2 = (h2 + l2) / 2.0 + 3.0 * atr2, (h2 + l2) / 2.0 - 3.0 * atr2
        e10_b, e10_s = (c0 > stUp1 and c1 <= stUp2), (c0 < stDn1 and c1 >= stDn2)

        stBuySL, stSellSL = min(l0, stDn1) - buf, max(h0, stUp1) + buf
        emaBuySL, emaSellSL = min(ema21_0 - buf, swLow9), max(ema21_0 + buf, swHi9)

        signals: List[StrategySignal] = []
        rr_ratio = float(params.get("rr_ratio", 3.0))
        min_sl_dist = float(params.get("min_sl_pips", 3.0)) * pip_size
        max_sl_dist = float(params.get("max_sl_pips", 85.0)) * pip_size
        ts_str = str(row0["timestamp_utc"])

        def register(s_num: int, b_cond: bool, s_cond: bool, b_sl: float, s_sl: float, sl_label: str) -> None:
            s_id, s_name, grp = STRATEGY_CATALOG[s_num]
            if not enabled_groups.get(grp, True) or s_id in disabled_strats:
                return
            if b_cond and not s_cond:
                sl_dist = max(c0 - b_sl, min_sl_dist)
                sl_dist = min(sl_dist, max_sl_dist)
                final_sl = round(c0 - sl_dist, 6)
                final_tp = round(c0 + sl_dist * rr_ratio, 6)
                w = float(strategy_weights.get(s_id, 1.0)) if strategy_weights else 1.0
                if w <= 0.0:
                    return
                signals.append(StrategySignal(
                    strategy_id=s_id, strategy_num=s_num, strategy_name=s_name,
                    concept_group=grp, magic_number=MAGIC_BASE_60 + s_num,
                    symbol=symbol, timeframe=timeframe, direction="BUY",
                    entry_price=c0, original_sl_price=final_sl, tp_price=final_tp,
                    sl_distance_price=sl_dist, sl_pips=round(sl_dist / pip_size, 2),
                    rr_ratio=rr_ratio, trust_weight=w, structural_sl_type=sl_label,
                    timestamp_utc=ts_str,
                ))
            elif s_cond and not b_cond:
                sl_dist = max(s_sl - c0, min_sl_dist)
                sl_dist = min(sl_dist, max_sl_dist)
                final_sl = round(c0 + sl_dist, 6)
                final_tp = round(c0 - sl_dist * rr_ratio, 6)
                w = float(strategy_weights.get(s_id, 1.0)) if strategy_weights else 1.0
                if w <= 0.0:
                    return
                signals.append(StrategySignal(
                    strategy_id=s_id, strategy_num=s_num, strategy_name=s_name,
                    concept_group=grp, magic_number=MAGIC_BASE_60 + s_num,
                    symbol=symbol, timeframe=timeframe, direction="SELL",
                    entry_price=c0, original_sl_price=final_sl, tp_price=final_tp,
                    sl_distance_price=sl_dist, sl_pips=round(sl_dist / pip_size, 2),
                    rr_ratio=rr_ratio, trust_weight=w, structural_sl_type=sl_label,
                    timestamp_utc=ts_str,
                ))

        # --- GROUP 1: S01..S20 (MegaMatrix) ---
        register(1,  t2_b and e9_b,  t2_s and e9_s,  low3Bar, hi3Bar, "3Bar_FVG_Swing")
        register(2,  t1_b and e9_b,  t1_s and e9_s,  low3Bar, hi3Bar, "3Bar_FVG_Swing")
        register(3,  t3_b and e9_b,  t3_s and e9_s,  low3Bar, hi3Bar, "3Bar_FVG_Swing")
        register(4,  t4_b and e8_b,  t4_s and e8_s,  low2Bar, hi2Bar, "2Bar_Engulfing")
        register(5,  t4_b and e6_b,  t4_s and e6_s,  swLow9,  swHi9,  "9Bar_Structural_Swing")
        register(6,  t3_b and e10_b, t3_s and e10_s, stBuySL, stSellSL, "Supertrend_Line")
        register(7,  t4_b and e9_b,  t4_s and e9_s,  low3Bar, hi3Bar, "3Bar_FVG_Swing")
        register(8,  t2_b and e8_b,  t2_s and e8_s,  low2Bar, hi2Bar, "2Bar_Engulfing")
        register(9,  t2_b and e6_b,  t2_s and e6_s,  swLow9,  swHi9,  "9Bar_Structural_Swing")
        register(10, t1_b and e7_b,  t1_s and e7_s,  swLow9,  swHi9,  "9Bar_Structural_Swing")
        register(11, t2_b and e10_b, t2_s and e10_s, stBuySL, stSellSL, "Supertrend_Line")
        register(12, t1_b and e10_b, t1_s and e10_s, stBuySL, stSellSL, "Supertrend_Line")
        register(13, t2_b and e7_b,  t2_s and e7_s,  swLow9,  swHi9,  "9Bar_Structural_Swing")
        register(14, t3_b and e1_b,  t3_s and e1_s,  emaBuySL, emaSellSL, "EMA21_9Bar_Swing")
        register(15, t3_b and e8_b,  t3_s and e8_s,  low2Bar, hi2Bar, "2Bar_Engulfing")
        register(16, t5_b and e10_b, t5_s and e10_s, stBuySL, stSellSL, "Supertrend_Line")
        register(17, t4_b and e2_b,  t4_s and e2_s,  swLow20, swHi20, "Donchian20_Band")
        register(18, t5_b and e8_b,  t5_s and e8_s,  low2Bar, hi2Bar, "2Bar_Engulfing")
        register(19, t4_b and e3_b,  t4_s and e3_s,  swLow50, swHi50, "Donchian50_Band")
        register(20, t4_b and e1_b,  t4_s and e1_s,  emaBuySL, emaSellSL, "EMA21_9Bar_Swing")

        # --- GROUP 2: S21..S29 (G01..G09 W.D. Gann + Time Cycle) ---
        upGann = (c0 > ema45_0) and (ema45_0 > ema144_0)
        dnGann = (c0 < ema45_0) and (ema45_0 < ema144_0)
        sq_scale = universal_sq9_scale(c0)
        sqP0 = math.sqrt(c0 * sq_scale)
        sqP1 = math.sqrt(c1 * sq_scale)
        sqGrid0 = math.floor(sqP0 * 2.0) / 2.0
        sqPrevSup = ((sqGrid0 - 0.5) ** 2) / sq_scale - buf
        sqNextRes = ((sqGrid0 + 1.0) ** 2) / sq_scale + buf

        register(21, c0 > ema144_0 and c0 > sh90_0 and c1 <= sh90_1,
                     c0 < ema144_0 and c0 < sl90_0 and c1 >= sl90_1, swLow9, swHi9, "Gann_9Bar_Pivot")
        gann1x1Up = sl45_0 + 22.5 * (0.12 * atr0)
        gann1x1Dn = sh45_0 - 22.5 * (0.12 * atr0)
        register(22, c0 > ema144_0 and c0 > sh144_0 and c1 <= sh144_1 and c0 > gann1x1Up and highVol,
                     c0 < ema144_0 and c0 < sl144_0 and c1 >= sl144_1 and c0 < gann1x1Dn and highVol,
                     min(swLow21, gann1x1Up - buf), max(swHi21, gann1x1Dn + buf), "Gann_1x1_Angle")
        register(23, upGann and c0 > sh49_0 and c1 <= sh49_1 and highVol,
                     dnGann and c0 < sl49_0 and c1 >= sl49_1 and highVol, swLow49, swHi49, "Gann_49Bar_Pivot")
        # Fixed G04 SQ9 fresh harmonic cross check
        register(24, upGann and c0 > sh45_0 and c1 <= sh45_1 and sqP0 > sqGrid0 and sqP1 <= sqGrid0 and highVol,
                     dnGann and c0 < sl45_0 and c1 >= sl45_1 and sqP0 < (sqGrid0 + 0.5) and sqP1 >= (sqGrid0 + 0.5) and highVol,
                     min(swLow9, sqPrevSup), max(swHi9, sqNextRes), "Gann_SQ9_Harmonic")
        vel18 = (c0 - float(df.iloc[idx - 18]["close"])) / 18.0
        vel36 = (c0 - float(df.iloc[idx - 36]["close"])) / 36.0
        register(25, upGann and vel18 > 1.5 * vel36 and vel36 > 0 and c0 > sh21_0 and c1 <= sh21_1 and highVol,
                     dnGann and vel18 < 1.5 * vel36 and vel36 < 0 and c0 < sl21_0 and c1 >= sl21_1 and highVol,
                     swLow21, swHi21, "Gann_21Bar_Velocity")
        tpRatio45_1 = (sh45_1 - sl45_1) / (45.0 * atr1 + 1e-9)
        equi45_1 = float(params.get("equi_square_min", 0.12)) <= tpRatio45_1 <= float(params.get("equi_square_max", 0.30))
        register(26, upGann and equi45_1 and c0 > sh45_0 and c1 <= sh45_1,
                     dnGann and equi45_1 and c0 < sl45_0 and c1 >= sl45_1, swLow45, swHi45, "Gann_45x45_Box")
        ts_dt = pd.to_datetime(row0["timestamp_utc"])
        solar_mod = int(ts_dt.dayofyear) % 45
        in_solar = (solar_mod <= 4 or solar_mod >= 41)
        register(27, in_solar and upGann and c0 > sh21_0 and c1 <= sh21_1 and highVol,
                     in_solar and dnGann and c0 < sl21_0 and c1 >= sl21_1 and highVol, swLow21, swHi21, "Gann_Solar_21Bar")
        threeDn = (c1 < o1) and (c2 < o2) and (c3 < o3)
        threeUp = (c1 > o1) and (c2 > o2) and (c3 > o3)
        register(28, c0 > ema45_0 and ema45_0 > ema90_0 and threeDn and c0 > h1,
                     c0 < ema45_0 and ema45_0 < ema90_0 and threeUp and c0 < l1, low4Bar, hi4Bar, "Gann_3Bar_Pullback")
        cardHr = (int(ts_dt.hour) % 3 == 0)
        register(29, cardHr and upGann and sqP0 > sqGrid0 and sqP1 <= sqGrid0 and c0 > o0 and highVol,
                     cardHr and dnGann and sqP0 < (sqGrid0 + 0.5) and sqP1 >= (sqGrid0 + 0.5) and c0 < o0 and highVol,
                     low2Bar, hi2Bar, "Gann_360_Wheel")

        # --- GROUP 3: S30..S39 (VSA & Wyckoff) ---
        register(30, t4_b and c0 > donH50_0 and c1 <= donH50_1 and rng0 > 1.25 * avgRng0 and v0 > 1.35 * avgVol0 and cPos0 > 0.70,
                     t4_s and c0 < donL50_0 and c1 >= donL50_1 and rng0 > 1.25 * avgRng0 and v0 > 1.35 * avgVol0 and cPos0 < 0.30,
                     low2Bar, hi2Bar, "Wyckoff_JAC_Bar")
        noSup1 = (c1 < o1) and (rng1 < 0.85 * avgRng1) and (v1 < v2) and (v1 < v3)
        noDem1 = (c1 > o1) and (rng1 < 0.85 * avgRng1) and (v1 < v2) and (v1 < v3)
        register(31, t4_b and noSup1 and c0 > h1, t4_s and noDem1 and c0 < l1, low2Bar, hi2Bar, "VSA_NoSupply_Test")
        register(32, c1 < o1 and v1 > 1.5 * avgVol1 and cPos1 > 0.45 and c0 > h1 and t2_b,
                     c1 > o1 and v1 > 1.5 * avgVol1 and cPos1 < 0.55 and c0 < l1 and t2_s, low2Bar, hi2Bar, "VSA_StoppingVol")
        register(33, t3_b and l0 < donL20_0 and c0 > donL20_0 and c0 > o0 and cPos0 > 0.65 and highVol,
                     t3_s and h0 > donH20_0 and c0 < donH20_0 and c0 < o0 and cPos0 < 0.35 and highVol, low1Bar, hi1Bar, "Wyckoff_Spring_Tail")
        register(34, t2_b and c0 > sh10_0 and c1 <= sh10_1 and v0 > 1.3 * avgVol0 and rng0 > 1.2 * avgRng0,
                     t2_s and c0 < sl10_0 and c1 >= sl10_1 and v0 > 1.3 * avgVol0 and rng0 > 1.2 * avgRng0, low2Bar, hi2Bar, "VSA_Effort_Bar")
        register(35, t2_b and l1 < l2 and lWick1 > 0.55 * rng1 and v1 > avgVol1 and c0 > h1,
                     t2_s and h1 > h2 and uWick1 > 0.55 * rng1 and v1 > avgVol1 and c0 < l1, low2Bar, hi2Bar, "VSA_Shakeout_Tail")
        register(36, c1 < o1 and rng1 > 1.6 * avgRng1 and v1 > 1.6 * avgVol1 and c0 > o0 and c0 > h1,
                     c1 > o1 and rng1 > 1.6 * avgRng1 and v1 > 1.6 * avgVol1 and c0 < o0 and c0 < l1, low2Bar, hi2Bar, "VSA_Climax_Extreme")
        register(37, t2_b and c1 < o1 and c0 > o0 and c0 > h1 and v0 > avgVol0 and v1 > avgVol1,
                     t2_s and c1 > o1 and c0 < o0 and c0 < l1 and v0 > avgVol0 and v1 > avgVol1, low2Bar, hi2Bar, "VSA_2Bar_Reversal")
        register(38, t4_b and c1 < o1 and v1 < 0.75 * avgVol1 and c0 > h1 and highVol,
                     t4_s and c1 > o1 and v1 < 0.75 * avgVol1 and c0 < l1 and highVol, low2Bar, hi2Bar, "VSA_DryUp_Bar")
        register(39, t4_b and rng0 > 1.4 * avgRng0 and cPos0 > 0.78 and v0 > 1.25 * avgVol0 and c0 > sh9_0,
                     t4_s and rng0 > 1.4 * avgRng0 and cPos0 < 0.22 and v0 > 1.25 * avgVol0 and c0 < sl9_0, low1Bar, hi1Bar, "Wyckoff_SOS_Bar")

        # --- GROUP 4: S40..S49 (Candlestick Price Action) ---
        inside1 = (h1 < h2) and (l1 > l2)
        register(40, t4_b and inside1 and c0 > h2 and c1 <= h2,
                     t4_s and inside1 and c0 < l2 and c1 >= l2, low3Bar, hi3Bar, "MotherBar_Extreme")
        register(41, t2_b and c0 > o0 and body0 > 0.80 * rng0 and rng0 > 1.15 * avgRng0 and c0 > sh9_0,
                     t2_s and c0 < o0 and body0 > 0.80 * rng0 and rng0 > 1.15 * avgRng0 and c0 < sl9_0, low1Bar, hi1Bar, "Marubozu_Base")
        register(42, t2_b and e8_b and body0 > 0.6 * avgRng0,
                     t2_s and e8_s and body0 > 0.6 * avgRng0, low2Bar, hi2Bar, "Engulfing_2Bar")
        spin1 = (body1 < 0.25 * rng1) and (uWick1 > 0.25 * rng1) and (lWick1 > 0.25 * rng1)
        register(43, t4_b and spin1 and c0 > h1 and body0 > 0.5 * rng0,
                     t4_s and spin1 and c0 < l1 and body0 > 0.5 * rng0, low2Bar, hi2Bar, "SpinningTop_LowHigh")
        register(44, t2_b and h2 > h3 and h2 > h1 and c0 > h2 and c1 <= h2,
                     t2_s and l2 < l3 and l2 < l1 and c0 < l2 and c1 >= l2, low3Bar, hi3Bar, "Fractal_3Bar_Swing")
        eng1_b = (c2 < o2) and (c1 > o1) and (c1 > o2) and (o1 <= c2)
        eng1_s = (c2 > o2) and (c1 < o1) and (c1 < o2) and (o1 >= c2)
        register(45, t2_b and eng1_b and c0 > h1, t2_s and eng1_s and c0 < l1, low3Bar, hi3Bar, "ThreeOutside_3Bar")
        register(46, t4_b and lWick0 > 0.60 * rng0 and uWick0 < 0.20 * rng0 and l0 < l1,
                     t4_s and uWick0 > 0.60 * rng0 and lWick0 < 0.20 * rng0 and h0 > h1, low1Bar, hi1Bar, "Pinbar_Wick_Tip")
        mid1 = (o1 + c1) / 2.0
        register(47, t2_b and c1 < o1 and body1 > 0.6 * avgRng1 and c0 > o0 and o0 <= l1 and c0 > mid1 and c0 < o1,
                     t2_s and c1 > o1 and body1 > 0.6 * avgRng1 and c0 < o0 and o0 >= h1 and c0 < mid1 and c0 > o1, low2Bar, hi2Bar, "Piercing_DarkCloud")
        register(48, t2_b and c1 < o1 and body1 > 0.5 * avgRng1 and c0 > o0 and body0 > 1.2 * body1 and c0 > h1,
                     t2_s and c1 > o1 and body1 > 0.5 * avgRng1 and c0 < o0 and body0 > 1.2 * body1 and c0 < l1, low2Bar, hi2Bar, "Kicker_2Bar")
        strike3Dn = (c3 < o3) and (c2 < o2) and (c1 < o1) and (c1 < c2) and (c2 < c3)
        strike3Up = (c3 > o3) and (c2 > o2) and (c1 > o1) and (c1 > c2) and (c2 > c3)
        register(49, t2_b and strike3Dn and c0 > o3 and c0 > o0,
                     t2_s and strike3Up and c0 < o3 and c0 < o0, low4Bar, hi4Bar, "3LineStrike_4Bar")

        # --- GROUP 5: S50..S57 (ICT & Smart Money Concepts) ---
        rng20 = max(donH20_0 - donL20_0, 1e-9)
        fibBuy = (l0 - donL20_0) / rng20
        fibSell = (donH20_0 - h0) / rng20
        register(50, t4_b and 0.21 <= fibBuy <= 0.38 and c0 > o0 and highVol,
                     t4_s and 0.21 <= fibSell <= 0.38 and c0 < o0 and highVol, swLow20, swHi20, "ICT_OTE_DealingRange")
        bullDisp = (c0 > o0) and (body0 > 1.2 * atr0)
        bearDisp = (c0 < o0) and (body0 > 1.2 * atr0)
        register(51, l1 > sl10_1 and c0 > sh10_0 and c1 <= sh10_1 and bullDisp and t2_b,
                     h1 < sh10_1 and c0 < sl10_0 and c1 >= sl10_1 and bearDisp and t2_s, low2Bar, hi2Bar, "SMC_Mitigation_Block")
        register(52, t4_b and c3 < o3 and c2 > o2 and (h2 - l2) > 1.3 * avgRng0 and l0 <= h3 and c0 > h3 and c0 > o0,
                     t4_s and c3 > o3 and c2 < o2 and (h2 - l2) > 1.3 * avgRng0 and h0 >= l3 and c0 < l3 and c0 < o0,
                     low4Bar, hi4Bar, "SMC_OrderBlock_Origin")
        register(53, t2_b and l0 < sl10_0 and c0 > sl10_0 and c0 > o0 and lWick0 > 0.45 * rng0,
                     t2_s and h0 > sh10_0 and c0 < sh10_0 and c0 < o0 and uWick0 > 0.45 * rng0, low1Bar, hi1Bar, "ICT_LiquiditySweep_Wick")
        register(54, t4_b and c1 > sh10_1 and l0 <= sh10_1 and c0 > sh10_1 and c0 > o0,
                     t4_s and c1 < sl10_1 and h0 >= sl10_1 and c0 < sl10_1 and c0 < o0, low2Bar, hi2Bar, "SMC_Breaker_Retest")
        register(55, l0 > h2 and c1 > o1 and c0 > sh10_0 and c1 <= sh10_1,
                     h0 < l2 and c1 < o1 and c0 < sl10_0 and c1 >= sl10_1, low3Bar, hi3Bar, "ICT_FVG_MSS_Origin")
        register(56, t2_b and l1 < l2 and c1 > l2 and c0 > h1 and body0 > 0.65 * rng0,
                     t2_s and h1 > h2 and c1 < h2 and c0 < l1 and body0 > 0.65 * rng0, low2Bar, hi2Bar, "ICT_PO3_Manipulation")
        register(57, t4_b and bullDisp and cPos0 > 0.80 and v0 > 1.25 * avgVol0 and c0 > sh9_0,
                     t4_s and bearDisp and cPos0 < 0.20 and v0 > 1.25 * avgVol0 and c0 < sl9_0, low1Bar, hi1Bar, "SMC_Displacement_Base")

        # --- GROUP 6: S58..S60 (Classic Core Breakout & Squeeze) ---
        register(58, t2_b and e2_b and highVol, t2_s and e2_s and highVol, swLow20, swHi20, "Donchian20_Channel")
        bb_up0, bb_dn0 = float(row0["bb_upper"]), float(row0["bb_lower"])
        bb_up1, bb_dn1 = float(row1["bb_upper"]), float(row1["bb_lower"])
        bb_mid0 = (bb_up0 + bb_dn0) / 2.0
        bb_w0, bb_w1 = float(row0["bb_width_atr"]), float(row1["bb_width_atr"])
        register(59, t2_b and c0 > bb_up0 and c1 <= bb_up1 and bb_w0 > bb_w1,
                     t2_s and c0 < bb_dn0 and c1 >= bb_dn1 and bb_w0 > bb_w1,
                     min(low1Bar, bb_mid0 - buf), max(hi1Bar, bb_mid0 + buf), "Bollinger_MidBand")
        register(60, t2_b and e1_b, t2_s and e1_s, min(swLow9, ema50_0 - buf), max(swHi9, ema50_0 + buf), "EMA50_9Bar_Swing")

        return signals

    def build_consensus_decision(
        self,
        signals: List[StrategySignal],
        symbol: str,
        asset_class: str,
        timeframe: str,
        current_price: float,
        pip_size: float,
        timestamp_utc: str,
    ) -> ConsensusDecision:
        rules = self.genome_config.get("majority_consensus_rules", {})
        min_votes = int(rules.get("min_winning_votes", 1))
        min_margin = int(rules.get("min_vote_margin", 1))
        sl_mode = str(rules.get("original_sl_selection", "SAFEST_STRUCTURAL_SWING"))

        buy_sigs = [s for s in signals if s.direction == "BUY"]
        sell_sigs = [s for s in signals if s.direction == "SELL"]
        buy_votes = len(buy_sigs)
        sell_votes = len(sell_sigs)
        w_buy = round(sum(s.trust_weight for s in buy_sigs), 3)
        w_sell = round(sum(s.trust_weight for s in sell_sigs), 3)
        conflict = (buy_votes > 0 and sell_votes > 0)

        if buy_votes == 0 and sell_votes == 0:
            return ConsensusDecision(
                symbol=symbol, asset_class=asset_class, timeframe=timeframe,
                final_action="NO_SIGNAL", buy_votes=0, sell_votes=0,
                weighted_buy_score=0.0, weighted_sell_score=0.0,
                conflict_detected=False, lead_strategy_id="NONE",
                lead_strategy_name="None", lead_magic_number=0,
                entry_price=current_price, original_sl_price=0.0, tp_price=0.0,
                sl_pips=0.0, rr_ratio=0.0, opportunity_rank_score=0.0,
                voting_strategies=[], decision_reason="No active signals on closed bar",
                timestamp_utc=timestamp_utc,
            )

        if buy_votes == sell_votes or abs(w_buy - w_sell) < 1e-6:
            all_ids = [f"{s.strategy_id}({s.direction})" for s in signals]
            return ConsensusDecision(
                symbol=symbol, asset_class=asset_class, timeframe=timeframe,
                final_action="HOLD_CONFLICT", buy_votes=buy_votes, sell_votes=sell_votes,
                weighted_buy_score=w_buy, weighted_sell_score=w_sell,
                conflict_detected=True, lead_strategy_id="TIE",
                lead_strategy_name="Conflicting Tie", lead_magic_number=0,
                entry_price=current_price, original_sl_price=0.0, tp_price=0.0,
                sl_pips=0.0, rr_ratio=0.0, opportunity_rank_score=0.0,
                voting_strategies=all_ids,
                decision_reason=f"Tie/Conflict Skipped: {buy_votes} BUY vs {sell_votes} SELL",
                timestamp_utc=timestamp_utc,
            )

        if w_buy > w_sell and buy_votes >= min_votes and (buy_votes - sell_votes) >= min_margin:
            lead = max(buy_sigs, key=lambda x: x.trust_weight)
            chosen_sl = min(s.original_sl_price for s in buy_sigs) if sl_mode == "SAFEST_STRUCTURAL_SWING" else lead.original_sl_price
            sl_dist = max(lead.entry_price - chosen_sl, pip_size)
            tp = round(lead.entry_price + sl_dist * lead.rr_ratio, 6)
            rank_score = round((w_buy - w_sell) * 10.0 + buy_votes * 2.5, 2)
            return ConsensusDecision(
                symbol=symbol, asset_class=asset_class, timeframe=timeframe,
                final_action="BUY", buy_votes=buy_votes, sell_votes=sell_votes,
                weighted_buy_score=w_buy, weighted_sell_score=w_sell,
                conflict_detected=conflict, lead_strategy_id=lead.strategy_id,
                lead_strategy_name=lead.strategy_name, lead_magic_number=lead.magic_number,
                entry_price=lead.entry_price, original_sl_price=round(chosen_sl, 6),
                tp_price=tp, sl_pips=round(sl_dist / pip_size, 2), rr_ratio=lead.rr_ratio,
                opportunity_rank_score=rank_score,
                voting_strategies=[s.strategy_id for s in buy_sigs],
                decision_reason=f"MAJORITY BUY ({buy_votes} Buy vs {sell_votes} Sell | Lead: {lead.strategy_id} [{lead.structural_sl_type}])",
                timestamp_utc=timestamp_utc,
            )

        if w_sell > w_buy and sell_votes >= min_votes and (sell_votes - buy_votes) >= min_margin:
            lead = max(sell_sigs, key=lambda x: x.trust_weight)
            chosen_sl = max(s.original_sl_price for s in sell_sigs) if sl_mode == "SAFEST_STRUCTURAL_SWING" else lead.original_sl_price
            sl_dist = max(chosen_sl - lead.entry_price, pip_size)
            tp = round(lead.entry_price - sl_dist * lead.rr_ratio, 6)
            rank_score = round((w_sell - w_buy) * 10.0 + sell_votes * 2.5, 2)
            return ConsensusDecision(
                symbol=symbol, asset_class=asset_class, timeframe=timeframe,
                final_action="SELL", buy_votes=buy_votes, sell_votes=sell_votes,
                weighted_buy_score=w_buy, weighted_sell_score=w_sell,
                conflict_detected=conflict, lead_strategy_id=lead.strategy_id,
                lead_strategy_name=lead.strategy_name, lead_magic_number=lead.magic_number,
                entry_price=lead.entry_price, original_sl_price=round(chosen_sl, 6),
                tp_price=tp, sl_pips=round(sl_dist / pip_size, 2), rr_ratio=lead.rr_ratio,
                opportunity_rank_score=rank_score,
                voting_strategies=[s.strategy_id for s in sell_sigs],
                decision_reason=f"MAJORITY SELL ({sell_votes} Sell vs {buy_votes} Buy | Lead: {lead.strategy_id} [{lead.structural_sl_type}])",
                timestamp_utc=timestamp_utc,
            )

        return ConsensusDecision(
            symbol=symbol, asset_class=asset_class, timeframe=timeframe,
            final_action="HOLD_CONFLICT", buy_votes=buy_votes, sell_votes=sell_votes,
            weighted_buy_score=w_buy, weighted_sell_score=w_sell,
            conflict_detected=conflict, lead_strategy_id="MARGIN_TOO_LOW",
            lead_strategy_name="Below Vote Margin", lead_magic_number=0,
            entry_price=current_price, original_sl_price=0.0, tp_price=0.0,
            sl_pips=0.0, rr_ratio=0.0, opportunity_rank_score=0.0,
            voting_strategies=[s.strategy_id for s in signals],
            decision_reason=f"Vote margin below threshold ({buy_votes}B vs {sell_votes}S)",
            timestamp_utc=timestamp_utc,
        )