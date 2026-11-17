"""Vectorised StrategyEngine60 (Phase 0-C).

Computes the candidate signals of all 60 rule strategies for *every* bar at once.
Every rule is transcribed from ``engine_60.StrategyEngine60.evaluate_bar_signals``;
``tests/test_engine_60_vectorized.py`` checks bar by bar that both engines produce
the same signals, so research on this engine describes the live engine.

Note: Gann rules S27 (day-of-year cycle) and S29 (hour % 3) depend on the clock of
``timestamp_utc``. Research data uses true UTC.
"""
from __future__ import annotations

from typing import Any, Dict

import numpy as np
import pandas as pd

from strategies.engine_60 import MAGIC_BASE_60, STRATEGY_CATALOG, StrategyEngine60


def _sh(a: np.ndarray, k: int) -> np.ndarray:
    out = np.empty_like(a, dtype=float)
    out[:k] = np.nan
    out[k:] = a[:-k]
    return out


def _sq9_scale(price: np.ndarray) -> np.ndarray:
    """Same float operations as engine_60.universal_sq9_scale, element-wise."""
    scale = np.ones_like(price, dtype=float)
    valid = price > 0
    for _ in range(12):
        m = valid & (price * scale < 1000.0)
        if not m.any():
            break
        scale[m] *= 10.0
    for _ in range(12):
        m = valid & (price * scale > 99999.0)
        if not m.any():
            break
        scale[m] /= 10.0
    return scale


def generate_candidates(feat_df: pd.DataFrame, symbol: str, asset_class: str, timeframe: str,
                        pip_size: float, genome_config: Dict[str, Any]) -> pd.DataFrame:
    """All candidate signals (one row per strategy per bar), like evaluate_bar_signals with no weights.

    Returns columns: bar_idx, strategy_id, strategy_num, concept_group, magic_number, direction,
    entry_price, original_sl_price, tp_price, sl_distance_price, sl_pips, rr_ratio, structural_sl_type.
    """
    params = StrategyEngine60(genome_config).get_symbol_params(symbol, asset_class)
    enabled_groups = genome_config.get("enabled_groups", {})
    disabled = set(genome_config.get("disabled_strategies", []))
    f = feat_df
    n = len(f)
    col = {c: f[c].to_numpy(dtype=float) for c in f.columns
           if c != "timestamp_utc" and pd.api.types.is_numeric_dtype(f[c]) and not pd.api.types.is_bool_dtype(f[c])}

    c0, o0, h0, l0, v0 = col["close"], col["open"], col["high"], col["low"], col["tick_volume"]
    c1, o1, h1, l1, v1 = (_sh(x, 1) for x in (c0, o0, h0, l0, v0))
    c2, o2, h2, l2, v2 = (_sh(x, 2) for x in (c0, o0, h0, l0, v0))
    c3, o3, h3, l3, v3 = (_sh(x, 3) for x in (c0, o0, h0, l0, v0))
    atr0 = col["atr_14"]
    atr1, atr2 = _sh(atr0, 1), _sh(atr0, 2)
    valid = (np.arange(n) >= 150) & (atr0 > 0) & ~np.isnan(atr0)

    ema9_0, ema21_0 = col["ema_9"], col["ema_21"]
    ema9_1, ema21_1 = _sh(ema9_0, 1), _sh(ema21_0, 1)
    ema45_0, ema50_0, ema90_0 = col["ema_45"], col["ema_50"], col["ema_90"]
    ema100_0, ema144_0, ema200_0 = col["ema_100"], col["ema_144"], col["ema_200"]
    macdM0 = col["macd_main"]
    hist0 = col["macd_hist"]
    hist1 = _sh(hist0, 1)
    adx0 = col["adx_14"]

    def ch(w: int):
        hi, lo = col[f"sh_{w}"], col[f"sl_{w}"]
        return hi, lo, _sh(hi, 1), _sh(lo, 1)

    sh9_0, sl9_0, _, _ = ch(9)
    sh10_0, sl10_0, sh10_1, sl10_1 = ch(10)
    donH20_0, donL20_0, donH20_1, donL20_1 = ch(20)
    sh21_0, sl21_0, sh21_1, sl21_1 = ch(21)
    sh45_0, sl45_0, sh45_1, sl45_1 = ch(45)
    sh49_0, sl49_0, sh49_1, sl49_1 = ch(49)
    donH50_0, donL50_0, donH50_1, donL50_1 = ch(50)
    sh90_0, sl90_0, sh90_1, sl90_1 = ch(90)
    sh144_0, sl144_0, sh144_1, sl144_1 = ch(144)

    rng0 = np.maximum(h0 - l0, 1e-9)
    rng1 = np.maximum(h1 - l1, 1e-9)
    body0, body1 = np.abs(c0 - o0), np.abs(c1 - o1)
    cPos0, cPos1 = (c0 - l0) / rng0, (c1 - l1) / rng1
    uWick0, lWick0 = h0 - np.maximum(c0, o0), np.minimum(c0, o0) - l0
    uWick1, lWick1 = h1 - np.maximum(c1, o1), np.minimum(c1, o1) - l1
    avgRng0, avgVol0 = col["avg_range_20"], col["avg_vol_20"]
    avgRng1, avgVol1 = _sh(avgRng0, 1), _sh(avgVol0, 1)
    highVol = v0 > (avgVol0 * float(params.get("vol_Ratio_threshold", 1.05)))

    buf = float(params.get("sl_buffer_atr", 0.15)) * atr0
    low1Bar, hi1Bar = l0 - buf, h0 + buf
    low2Bar, hi2Bar = np.minimum(l0, l1) - buf, np.maximum(h0, h1) + buf
    low3Bar, hi3Bar = np.minimum.reduce([l0, l1, l2]) - buf, np.maximum.reduce([h0, h1, h2]) + buf
    low4Bar, hi4Bar = np.minimum.reduce([l0, l1, l2, l3]) - buf, np.maximum.reduce([h0, h1, h2, h3]) + buf
    swLow9, swHi9 = np.minimum(l0, sl9_0) - buf, np.maximum(h0, sh9_0) + buf
    swLow20, swHi20 = np.minimum(l0, donL20_0) - buf, np.maximum(h0, donH20_0) + buf
    swLow21, swHi21 = np.minimum(l0, sl21_0) - buf, np.maximum(h0, sh21_0) + buf
    swLow45, swHi45 = np.minimum(l0, sl45_0) - buf, np.maximum(h0, sh45_0) + buf
    swLow49, swHi49 = np.minimum(l0, sl49_0) - buf, np.maximum(h0, sh49_0) + buf
    swLow50, swHi50 = np.minimum(l0, donL50_0) - buf, np.maximum(h0, donH50_0) + buf

    adx_t = float(params.get("adx_trend_threshold", 23.0))
    T = np.ones(n, dtype=bool)
    t2_b, t2_s = c0 > ema50_0, c0 < ema50_0
    t3_b, t3_s = c0 > ema200_0, c0 < ema200_0
    t4_b, t4_s = (c0 > ema50_0) & (ema50_0 > ema200_0), (c0 < ema50_0) & (ema50_0 < ema200_0)
    t5_b, t5_s = (c0 > ema100_0) & (adx0 > adx_t), (c0 < ema100_0) & (adx0 > adx_t)

    e1_b, e1_s = (ema9_1 <= ema21_1) & (ema9_0 > ema21_0), (ema9_1 >= ema21_1) & (ema9_0 < ema21_0)
    e2_b, e2_s = (c0 > donH20_0) & (c1 <= donH20_1), (c0 < donL20_0) & (c1 >= donL20_1)
    e3_b, e3_s = (c0 > donH50_0) & (c1 <= donH50_1), (c0 < donL50_0) & (c1 >= donL50_1)
    e6_b, e6_s = (hist1 < 0) & (hist0 > 0), (hist1 > 0) & (hist0 < 0)
    nearZero1 = np.abs(hist1) < (atr1 * 0.10)
    e7_b, e7_s = nearZero1 & (hist0 > hist1) & (macdM0 > 0), nearZero1 & (hist0 < hist1) & (macdM0 < 0)
    e8_b = (c1 < o1) & (c0 > o0) & (c0 > o1) & (o0 <= c1)
    e8_s = (c1 > o1) & (c0 < o0) & (c0 < o1) & (o0 >= c1)
    e9_b, e9_s = (l0 > h2) & (c1 > o1) & (c0 > donH20_1), (h0 < l2) & (c1 < o1) & (c0 < donL20_1)
    stUp1, stDn1 = (h1 + l1) / 2.0 + 3.0 * atr1, (h1 + l1) / 2.0 - 3.0 * atr1
    stUp2, stDn2 = (h2 + l2) / 2.0 + 3.0 * atr2, (h2 + l2) / 2.0 - 3.0 * atr2
    e10_b, e10_s = (c0 > stUp1) & (c1 <= stUp2), (c0 < stDn1) & (c1 >= stDn2)
    stBuySL, stSellSL = np.minimum(l0, stDn1) - buf, np.maximum(h0, stUp1) + buf
    emaBuySL, emaSellSL = np.minimum(ema21_0 - buf, swLow9), np.maximum(ema21_0 + buf, swHi9)

    rr = float(params.get("rr_ratio", 3.0))
    min_sl = float(params.get("min_sl_pips", 3.0)) * pip_size
    max_sl = float(params.get("max_sl_pips", 85.0)) * pip_size

    out = []

    def reg(s_num, b, s, b_sl, s_sl, label):
        s_id, _, grp = STRATEGY_CATALOG[s_num]
        if not enabled_groups.get(grp, True) or s_id in disabled:
            return
        b = valid & b
        s = valid & s
        buy = b & ~s
        sell = s & ~b
        for mask, sign, anchor, direction in ((buy, 1.0, b_sl, "BUY"), (sell, -1.0, s_sl, "SELL")):
            idx = np.nonzero(mask)[0]
            if len(idx) == 0:
                continue
            entry = c0[idx]
            raw = (entry - anchor[idx]) if sign > 0 else (anchor[idx] - entry)
            dist = np.minimum(np.maximum(raw, min_sl), max_sl)
            out.append(pd.DataFrame({
                "bar_idx": idx, "strategy_id": s_id, "strategy_num": s_num, "concept_group": grp,
                "magic_number": MAGIC_BASE_60 + s_num, "direction": direction, "entry_price": entry,
                "original_sl_price": np.round(entry - sign * dist, 6),
                "tp_price": np.round(entry + sign * dist * rr, 6),
                "sl_distance_price": dist, "sl_pips": np.round(dist / pip_size, 2),
                "rr_ratio": rr, "structural_sl_type": label,
            }))

    # --- GROUP 1 ---
    reg(1, t2_b & e9_b, t2_s & e9_s, low3Bar, hi3Bar, "3Bar_FVG_Swing")
    reg(2, T & e9_b, T & e9_s, low3Bar, hi3Bar, "3Bar_FVG_Swing")
    reg(3, t3_b & e9_b, t3_s & e9_s, low3Bar, hi3Bar, "3Bar_FVG_Swing")
    reg(4, t4_b & e8_b, t4_s & e8_s, low2Bar, hi2Bar, "2Bar_Engulfing")
    reg(5, t4_b & e6_b, t4_s & e6_s, swLow9, swHi9, "9Bar_Structural_Swing")
    reg(6, t3_b & e10_b, t3_s & e10_s, stBuySL, stSellSL, "Supertrend_Line")
    reg(7, t4_b & e9_b, t4_s & e9_s, low3Bar, hi3Bar, "3Bar_FVG_Swing")
    reg(8, t2_b & e8_b, t2_s & e8_s, low2Bar, hi2Bar, "2Bar_Engulfing")
    reg(9, t2_b & e6_b, t2_s & e6_s, swLow9, swHi9, "9Bar_Structural_Swing")
    reg(10, T & e7_b, T & e7_s, swLow9, swHi9, "9Bar_Structural_Swing")
    reg(11, t2_b & e10_b, t2_s & e10_s, stBuySL, stSellSL, "Supertrend_Line")
    reg(12, T & e10_b, T & e10_s, stBuySL, stSellSL, "Supertrend_Line")
    reg(13, t2_b & e7_b, t2_s & e7_s, swLow9, swHi9, "9Bar_Structural_Swing")
    reg(14, t3_b & e1_b, t3_s & e1_s, emaBuySL, emaSellSL, "EMA21_9Bar_Swing")
    reg(15, t3_b & e8_b, t3_s & e8_s, low2Bar, hi2Bar, "2Bar_Engulfing")
    reg(16, t5_b & e10_b, t5_s & e10_s, stBuySL, stSellSL, "Supertrend_Line")
    reg(17, t4_b & e2_b, t4_s & e2_s, swLow20, swHi20, "Donchian20_Band")
    reg(18, t5_b & e8_b, t5_s & e8_s, low2Bar, hi2Bar, "2Bar_Engulfing")
    reg(19, t4_b & e3_b, t4_s & e3_s, swLow50, swHi50, "Donchian50_Band")
    reg(20, t4_b & e1_b, t4_s & e1_s, emaBuySL, emaSellSL, "EMA21_9Bar_Swing")

    # --- GROUP 2: Gann ---
    upGann = (c0 > ema45_0) & (ema45_0 > ema144_0)
    dnGann = (c0 < ema45_0) & (ema45_0 < ema144_0)
    sq_scale = _sq9_scale(c0)
    with np.errstate(invalid="ignore"):
        sqP0 = np.sqrt(c0 * sq_scale)
        sqP1 = np.sqrt(c1 * sq_scale)
    sqGrid0 = np.floor(sqP0 * 2.0) / 2.0
    sqPrevSup = ((sqGrid0 - 0.5) ** 2) / sq_scale - buf
    sqNextRes = ((sqGrid0 + 1.0) ** 2) / sq_scale + buf
    reg(21, (c0 > ema144_0) & (c0 > sh90_0) & (c1 <= sh90_1),
        (c0 < ema144_0) & (c0 < sl90_0) & (c1 >= sl90_1), swLow9, swHi9, "Gann_9Bar_Pivot")
    g1u = sl45_0 + 22.5 * (0.12 * atr0)
    g1d = sh45_0 - 22.5 * (0.12 * atr0)
    reg(22, (c0 > ema144_0) & (c0 > sh144_0) & (c1 <= sh144_1) & (c0 > g1u) & highVol,
        (c0 < ema144_0) & (c0 < sl144_0) & (c1 >= sl144_1) & (c0 < g1d) & highVol,
        np.minimum(swLow21, g1u - buf), np.maximum(swHi21, g1d + buf), "Gann_1x1_Angle")
    reg(23, upGann & (c0 > sh49_0) & (c1 <= sh49_1) & highVol,
        dnGann & (c0 < sl49_0) & (c1 >= sl49_1) & highVol, swLow49, swHi49, "Gann_49Bar_Pivot")
    reg(24, upGann & (c0 > sh45_0) & (c1 <= sh45_1) & (sqP0 > sqGrid0) & (sqP1 <= sqGrid0) & highVol,
        dnGann & (c0 < sl45_0) & (c1 >= sl45_1) & (sqP0 < sqGrid0 + 0.5) & (sqP1 >= sqGrid0 + 0.5) & highVol,
        np.minimum(swLow9, sqPrevSup), np.maximum(swHi9, sqNextRes), "Gann_SQ9_Harmonic")
    vel18 = (c0 - _sh(c0, 18)) / 18.0
    vel36 = (c0 - _sh(c0, 36)) / 36.0
    reg(25, upGann & (vel18 > 1.5 * vel36) & (vel36 > 0) & (c0 > sh21_0) & (c1 <= sh21_1) & highVol,
        dnGann & (vel18 < 1.5 * vel36) & (vel36 < 0) & (c0 < sl21_0) & (c1 >= sl21_1) & highVol,
        swLow21, swHi21, "Gann_21Bar_Velocity")
    ratio = (sh45_1 - sl45_1) / (45.0 * atr1 + 1e-9)
    equi = (float(params.get("equi_square_min", 0.12)) <= ratio) & (ratio <= float(params.get("equi_square_max", 0.30)))
    reg(26, upGann & equi & (c0 > sh45_0) & (c1 <= sh45_1),
        dnGann & equi & (c0 < sl45_0) & (c1 >= sl45_1), swLow45, swHi45, "Gann_45x45_Box")
    ts = pd.to_datetime(f["timestamp_utc"])
    solar = (ts.dt.dayofyear.to_numpy() % 45)
    in_solar = (solar <= 4) | (solar >= 41)
    reg(27, in_solar & upGann & (c0 > sh21_0) & (c1 <= sh21_1) & highVol,
        in_solar & dnGann & (c0 < sl21_0) & (c1 >= sl21_1) & highVol, swLow21, swHi21, "Gann_Solar_21Bar")
    threeDn = (c1 < o1) & (c2 < o2) & (c3 < o3)
    threeUp = (c1 > o1) & (c2 > o2) & (c3 > o3)
    reg(28, (c0 > ema45_0) & (ema45_0 > ema90_0) & threeDn & (c0 > h1),
        (c0 < ema45_0) & (ema45_0 < ema90_0) & threeUp & (c0 < l1), low4Bar, hi4Bar, "Gann_3Bar_Pullback")
    card = (ts.dt.hour.to_numpy() % 3) == 0
    reg(29, card & upGann & (sqP0 > sqGrid0) & (sqP1 <= sqGrid0) & (c0 > o0) & highVol,
        card & dnGann & (sqP0 < sqGrid0 + 0.5) & (sqP1 >= sqGrid0 + 0.5) & (c0 < o0) & highVol,
        low2Bar, hi2Bar, "Gann_360_Wheel")

    # --- GROUP 3: VSA & Wyckoff ---
    reg(30, t4_b & (c0 > donH50_0) & (c1 <= donH50_1) & (rng0 > 1.25 * avgRng0) & (v0 > 1.35 * avgVol0) & (cPos0 > 0.70),
        t4_s & (c0 < donL50_0) & (c1 >= donL50_1) & (rng0 > 1.25 * avgRng0) & (v0 > 1.35 * avgVol0) & (cPos0 < 0.30),
        low2Bar, hi2Bar, "Wyckoff_JAC_Bar")
    noSup1 = (c1 < o1) & (rng1 < 0.85 * avgRng1) & (v1 < v2) & (v1 < v3)
    noDem1 = (c1 > o1) & (rng1 < 0.85 * avgRng1) & (v1 < v2) & (v1 < v3)
    reg(31, t4_b & noSup1 & (c0 > h1), t4_s & noDem1 & (c0 < l1), low2Bar, hi2Bar, "VSA_NoSupply_Test")
    reg(32, (c1 < o1) & (v1 > 1.5 * avgVol1) & (cPos1 > 0.45) & (c0 > h1) & t2_b,
        (c1 > o1) & (v1 > 1.5 * avgVol1) & (cPos1 < 0.55) & (c0 < l1) & t2_s, low2Bar, hi2Bar, "VSA_StoppingVol")
    reg(33, t3_b & (l0 < donL20_0) & (c0 > donL20_0) & (c0 > o0) & (cPos0 > 0.65) & highVol,
        t3_s & (h0 > donH20_0) & (c0 < donH20_0) & (c0 < o0) & (cPos0 < 0.35) & highVol, low1Bar, hi1Bar, "Wyckoff_Spring_Tail")
    reg(34, t2_b & (c0 > sh10_0) & (c1 <= sh10_1) & (v0 > 1.3 * avgVol0) & (rng0 > 1.2 * avgRng0),
        t2_s & (c0 < sl10_0) & (c1 >= sl10_1) & (v0 > 1.3 * avgVol0) & (rng0 > 1.2 * avgRng0), low2Bar, hi2Bar, "VSA_Effort_Bar")
    reg(35, t2_b & (l1 < l2) & (lWick1 > 0.55 * rng1) & (v1 > avgVol1) & (c0 > h1),
        t2_s & (h1 > h2) & (uWick1 > 0.55 * rng1) & (v1 > avgVol1) & (c0 < l1), low2Bar, hi2Bar, "VSA_Shakeout_Tail")
    reg(36, (c1 < o1) & (rng1 > 1.6 * avgRng1) & (v1 > 1.6 * avgVol1) & (c0 > o0) & (c0 > h1),
        (c1 > o1) & (rng1 > 1.6 * avgRng1) & (v1 > 1.6 * avgVol1) & (c0 < o0) & (c0 < l1), low2Bar, hi2Bar, "VSA_Climax_Extreme")
    reg(37, t2_b & (c1 < o1) & (c0 > o0) & (c0 > h1) & (v0 > avgVol0) & (v1 > avgVol1),
        t2_s & (c1 > o1) & (c0 < o0) & (c0 < l1) & (v0 > avgVol0) & (v1 > avgVol1), low2Bar, hi2Bar, "VSA_2Bar_Reversal")
    reg(38, t4_b & (c1 < o1) & (v1 < 0.75 * avgVol1) & (c0 > h1) & highVol,
        t4_s & (c1 > o1) & (v1 < 0.75 * avgVol1) & (c0 < l1) & highVol, low2Bar, hi2Bar, "VSA_DryUp_Bar")
    reg(39, t4_b & (rng0 > 1.4 * avgRng0) & (cPos0 > 0.78) & (v0 > 1.25 * avgVol0) & (c0 > sh9_0),
        t4_s & (rng0 > 1.4 * avgRng0) & (cPos0 < 0.22) & (v0 > 1.25 * avgVol0) & (c0 < sl9_0), low1Bar, hi1Bar, "Wyckoff_SOS_Bar")

    # --- GROUP 4: Candlesticks ---
    inside1 = (h1 < h2) & (l1 > l2)
    reg(40, t4_b & inside1 & (c0 > h2) & (c1 <= h2), t4_s & inside1 & (c0 < l2) & (c1 >= l2), low3Bar, hi3Bar, "MotherBar_Extreme")
    reg(41, t2_b & (c0 > o0) & (body0 > 0.80 * rng0) & (rng0 > 1.15 * avgRng0) & (c0 > sh9_0),
        t2_s & (c0 < o0) & (body0 > 0.80 * rng0) & (rng0 > 1.15 * avgRng0) & (c0 < sl9_0), low1Bar, hi1Bar, "Marubozu_Base")
    reg(42, t2_b & e8_b & (body0 > 0.6 * avgRng0), t2_s & e8_s & (body0 > 0.6 * avgRng0), low2Bar, hi2Bar, "Engulfing_2Bar")
    spin1 = (body1 < 0.25 * rng1) & (uWick1 > 0.25 * rng1) & (lWick1 > 0.25 * rng1)
    reg(43, t4_b & spin1 & (c0 > h1) & (body0 > 0.5 * rng0), t4_s & spin1 & (c0 < l1) & (body0 > 0.5 * rng0),
        low2Bar, hi2Bar, "SpinningTop_LowHigh")
    reg(44, t2_b & (h2 > h3) & (h2 > h1) & (c0 > h2) & (c1 <= h2),
        t2_s & (l2 < l3) & (l2 < l1) & (c0 < l2) & (c1 >= l2), low3Bar, hi3Bar, "Fractal_3Bar_Swing")
    eng1_b = (c2 < o2) & (c1 > o1) & (c1 > o2) & (o1 <= c2)
    eng1_s = (c2 > o2) & (c1 < o1) & (c1 < o2) & (o1 >= c2)
    reg(45, t2_b & eng1_b & (c0 > h1), t2_s & eng1_s & (c0 < l1), low3Bar, hi3Bar, "ThreeOutside_3Bar")
    reg(46, t4_b & (lWick0 > 0.60 * rng0) & (uWick0 < 0.20 * rng0) & (l0 < l1),
        t4_s & (uWick0 > 0.60 * rng0) & (lWick0 < 0.20 * rng0) & (h0 > h1), low1Bar, hi1Bar, "Pinbar_Wick_Tip")
    mid1 = (o1 + c1) / 2.0
    reg(47, t2_b & (c1 < o1) & (body1 > 0.6 * avgRng1) & (c0 > o0) & (o0 <= l1) & (c0 > mid1) & (c0 < o1),
        t2_s & (c1 > o1) & (body1 > 0.6 * avgRng1) & (c0 < o0) & (o0 >= h1) & (c0 < mid1) & (c0 > o1),
        low2Bar, hi2Bar, "Piercing_DarkCloud")
    reg(48, t2_b & (c1 < o1) & (body1 > 0.5 * avgRng1) & (c0 > o0) & (body0 > 1.2 * body1) & (c0 > h1),
        t2_s & (c1 > o1) & (body1 > 0.5 * avgRng1) & (c0 < o0) & (body0 > 1.2 * body1) & (c0 < l1), low2Bar, hi2Bar, "Kicker_2Bar")
    s3d = (c3 < o3) & (c2 < o2) & (c1 < o1) & (c1 < c2) & (c2 < c3)
    s3u = (c3 > o3) & (c2 > o2) & (c1 > o1) & (c1 > c2) & (c2 > c3)
    reg(49, t2_b & s3d & (c0 > o3) & (c0 > o0), t2_s & s3u & (c0 < o3) & (c0 < o0), low4Bar, hi4Bar, "3LineStrike_4Bar")

    # --- GROUP 5: ICT / SMC ---
    rng20 = np.maximum(donH20_0 - donL20_0, 1e-9)
    fibB = (l0 - donL20_0) / rng20
    fibS = (donH20_0 - h0) / rng20
    reg(50, t4_b & (fibB >= 0.21) & (fibB <= 0.38) & (c0 > o0) & highVol,
        t4_s & (fibS >= 0.21) & (fibS <= 0.38) & (c0 < o0) & highVol, swLow20, swHi20, "ICT_OTE_DealingRange")
    bullD = (c0 > o0) & (body0 > 1.2 * atr0)
    bearD = (c0 < o0) & (body0 > 1.2 * atr0)
    reg(51, (l1 > sl10_1) & (c0 > sh10_0) & (c1 <= sh10_1) & bullD & t2_b,
        (h1 < sh10_1) & (c0 < sl10_0) & (c1 >= sl10_1) & bearD & t2_s, low2Bar, hi2Bar, "SMC_Mitigation_Block")
    reg(52, t4_b & (c3 < o3) & (c2 > o2) & ((h2 - l2) > 1.3 * avgRng0) & (l0 <= h3) & (c0 > h3) & (c0 > o0),
        t4_s & (c3 > o3) & (c2 < o2) & ((h2 - l2) > 1.3 * avgRng0) & (h0 >= l3) & (c0 < l3) & (c0 < o0),
        low4Bar, hi4Bar, "SMC_OrderBlock_Origin")
    reg(53, t2_b & (l0 < sl10_0) & (c0 > sl10_0) & (c0 > o0) & (lWick0 > 0.45 * rng0),
        t2_s & (h0 > sh10_0) & (c0 < sh10_0) & (c0 < o0) & (uWick0 > 0.45 * rng0), low1Bar, hi1Bar, "ICT_LiquiditySweep_Wick")
    reg(54, t4_b & (c1 > sh10_1) & (l0 <= sh10_1) & (c0 > sh10_1) & (c0 > o0),
        t4_s & (c1 < sl10_1) & (h0 >= sl10_1) & (c0 < sl10_1) & (c0 < o0), low2Bar, hi2Bar, "SMC_Breaker_Retest")
    reg(55, (l0 > h2) & (c1 > o1) & (c0 > sh10_0) & (c1 <= sh10_1),
        (h0 < l2) & (c1 < o1) & (c0 < sl10_0) & (c1 >= sl10_1), low3Bar, hi3Bar, "ICT_FVG_MSS_Origin")
    reg(56, t2_b & (l1 < l2) & (c1 > l2) & (c0 > h1) & (body0 > 0.65 * rng0),
        t2_s & (h1 > h2) & (c1 < h2) & (c0 < l1) & (body0 > 0.65 * rng0), low2Bar, hi2Bar, "ICT_PO3_Manipulation")
    reg(57, t4_b & bullD & (cPos0 > 0.80) & (v0 > 1.25 * avgVol0) & (c0 > sh9_0),
        t4_s & bearD & (cPos0 < 0.20) & (v0 > 1.25 * avgVol0) & (c0 < sl9_0), low1Bar, hi1Bar, "SMC_Displacement_Base")

    # --- GROUP 6: Core breakout ---
    reg(58, t2_b & e2_b & highVol, t2_s & e2_s & highVol, swLow20, swHi20, "Donchian20_Channel")
    bb_up0, bb_dn0 = col["bb_upper"], col["bb_lower"]
    bb_up1, bb_dn1 = _sh(bb_up0, 1), _sh(bb_dn0, 1)
    bb_mid0 = (bb_up0 + bb_dn0) / 2.0
    bb_w0 = col["bb_width_atr"]
    bb_w1 = _sh(bb_w0, 1)
    reg(59, t2_b & (c0 > bb_up0) & (c1 <= bb_up1) & (bb_w0 > bb_w1),
        t2_s & (c0 < bb_dn0) & (c1 >= bb_dn1) & (bb_w0 > bb_w1),
        np.minimum(low1Bar, bb_mid0 - buf), np.maximum(hi1Bar, bb_mid0 + buf), "Bollinger_MidBand")
    reg(60, t2_b & e1_b, t2_s & e1_s, np.minimum(swLow9, ema50_0 - buf), np.maximum(swHi9, ema50_0 + buf), "EMA50_9Bar_Swing")

    if not out:
        return pd.DataFrame(columns=["bar_idx", "strategy_id", "strategy_num", "concept_group", "magic_number",
                                     "direction", "entry_price", "original_sl_price", "tp_price",
                                     "sl_distance_price", "sl_pips", "rr_ratio", "structural_sl_type"])
    res = pd.concat(out, ignore_index=True)
    return res.sort_values(["bar_idx", "strategy_num"], kind="mergesort").reset_index(drop=True)
