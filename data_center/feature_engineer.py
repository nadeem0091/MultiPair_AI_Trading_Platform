from __future__ import annotations
import numpy as np
import pandas as pd


class FeatureEngineer:
    """
    Computes vectorized technical, structural, volume, and Gann/SMC features
    for all 60 strategies and AI Regime/Prediction models with ZERO look-ahead bias.
    """

    @staticmethod
    def compute_features(df: pd.DataFrame) -> pd.DataFrame:
        if df is None or len(df) < 150:
            return pd.DataFrame()

        out = df.sort_values("timestamp_utc").copy().reset_index(drop=True)
        close = out["close"].astype(float)
        high = out["high"].astype(float)
        low = out["low"].astype(float)
        open_p = out["open"].astype(float)
        vol = out["tick_volume"].astype(float)

        # 1. EMAs required across all 60 strategies (9, 21, 45, 50, 90, 100, 144, 200)
        for p in (9, 21, 45, 50, 90, 100, 144, 200):
            out[f"ema_{p}"] = close.ewm(span=p, adjust=False).mean()

        # 2. True Range & ATR(14)
        prev_close = close.shift(1)
        tr = np.maximum(
            high - low,
            np.maximum((high - prev_close).abs(), (low - prev_close).abs()),
        )
        out["atr_14"] = tr.ewm(alpha=1.0 / 14.0, adjust=False).mean()

        # 3. MACD (12, 26, 9)
        ema12 = close.ewm(span=12, adjust=False).mean()
        ema26 = close.ewm(span=26, adjust=False).mean()
        out["macd_main"] = ema12 - ema26
        out["macd_signal"] = out["macd_main"].ewm(span=9, adjust=False).mean()
        out["macd_hist"] = out["macd_main"] - out["macd_signal"]

        # 4. ADX(14)
        up_move = high.diff()
        dn_move = -low.diff()
        plus_dm = np.where((up_move > dn_move) & (up_move > 0), up_move, 0.0)
        minus_dm = np.where((dn_move > up_move) & (dn_move > 0), dn_move, 0.0)
        tr14 = pd.Series(tr).ewm(span=14, adjust=False).mean()
        pdm14 = pd.Series(plus_dm).ewm(span=14, adjust=False).mean()
        mdm14 = pd.Series(minus_dm).ewm(span=14, adjust=False).mean()
        pdi = 100.0 * pdm14 / (tr14 + 1e-12)
        mdi = 100.0 * mdm14 / (tr14 + 1e-12)
        dx = 100.0 * (pdi - mdi).abs() / (pdi + mdi + 1e-12)
        out["adx_14"] = dx.ewm(span=14, adjust=False).mean()

        # 5. Prior Structural Channels (shifted by 1 bar so bar[t] never sees its own high/low)
        for win in (9, 10, 20, 21, 45, 49, 50, 90, 144):
            out[f"sh_{win}"] = high.shift(1).rolling(win).max()
            out[f"sl_{win}"] = low.shift(1).rolling(win).min()

        # 6. VSA & Candlestick Geometry
        rng = (high - low).replace(0, 1e-9)
        out["bar_range"] = rng
        out["body_size"] = (close - open_p).abs()
        out["close_pos"] = (close - low) / rng
        out["avg_range_20"] = rng.rolling(20).mean()
        out["avg_vol_20"] = vol.rolling(20).mean()
        out["vol_ratio_20"] = vol / (out["avg_vol_20"] + 1e-9)

        # 7. Bollinger Band Width (Volatility Regime Feature)
        sma20 = close.rolling(20).mean()
        sd20 = close.rolling(20).std()
        out["bb_upper"] = sma20 + 2.0 * sd20
        out["bb_lower"] = sma20 - 2.0 * sd20
        out["bb_width_atr"] = (4.0 * sd20) / (out["atr_14"] + 1e-9)

        return out