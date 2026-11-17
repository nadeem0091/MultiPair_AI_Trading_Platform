"""AI Module 10: regime *transition* detection (Phase 2.3).

Outputs ``regime``, ``regime_confidence`` in [0, 1] and ``regime_stability`` for every
closed bar, using past data only. Regime is an **input to allocation and sizing**
(:func:`regime_risk_multiplier`), never a standalone trade trigger.

Inputs: ADX slope, ATR percentile and acceleration, EMA21/50 separation and its change,
Bollinger width, Kaufman Efficiency Ratio, a two-sided CUSUM change-point detector on
returns, and the FX session (Asia / London / NY / London-NY overlap, by UTC hour).
Currency-strength inputs can be added as columns (``csm_*``); equity proxies
(SPY / VIX / TLT) are deliberately not used.

Challenger: a 3-state model with Gaussian-mixture emissions and a transition matrix,
run as a **causal forward filter** (no smoothing). It is fitted on a rolling window
and refitted weekly, never on full history. ``hmmlearn`` is not installed, so this
is a hand-written HMM filter rather than Baum-Welch.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import numpy as np
import pandas as pd
from sklearn.mixture import GaussianMixture

from data_center.time_utils import to_epoch_seconds

REGIMES = ("TREND_STABLE", "TREND_EXHAUSTING", "RANGE", "BREAKOUT_FORMING", "HIGH_VOL_SHOCK")


def efficiency_ratio(close: pd.Series, n: int = 20) -> pd.Series:
    change = (close - close.shift(n)).abs()
    vol = close.diff().abs().rolling(n).sum()
    return change / vol.replace(0, np.nan)


def cusum_bars_since_change(ret: pd.Series, k_sigma: float = 0.5, h_sigma: float = 5.0, vol_window: int = 100) -> np.ndarray:
    """Two-sided CUSUM on standardised returns; returns bars since the last detected change."""
    sd = ret.rolling(vol_window, min_periods=20).std().shift(1).to_numpy()
    z = np.nan_to_num(ret.to_numpy() / sd, nan=0.0)
    s_pos = s_neg = 0.0
    since = np.zeros(len(z))
    last = 0
    for i, x in enumerate(z):
        s_pos = max(0.0, s_pos + x - k_sigma)
        s_neg = min(0.0, s_neg + x + k_sigma)
        if s_pos > h_sigma or s_neg < -h_sigma:
            last, s_pos, s_neg = i, 0.0, 0.0
        since[i] = i - last
    return since


def fx_session(hour_utc: np.ndarray) -> np.ndarray:
    h = np.asarray(hour_utc)
    return np.select([(h >= 12) & (h < 16), (h >= 7) & (h < 12), (h >= 16) & (h < 21)],
                     ["LDN_NY_OVERLAP", "LONDON", "NEW_YORK"], default="ASIA")


def transition_features(feat: pd.DataFrame) -> pd.DataFrame:
    """Causal transition features from FeatureEngineer output (needs close, atr_14, adx_14, ema_21, ema_50, bb_width_atr)."""
    close = feat["close"].astype(float)
    atr = feat["atr_14"].astype(float)
    out = pd.DataFrame(index=feat.index)
    out["adx"] = feat["adx_14"]
    out["adx_slope"] = feat["adx_14"] - feat["adx_14"].shift(5)
    out["atr_pct"] = atr.rolling(500, min_periods=100).rank(pct=True)
    out["atr_accel"] = atr / atr.shift(5) - 1.0
    sep = (feat["ema_21"] - feat["ema_50"]) / atr.replace(0, np.nan)
    out["ema_sep"] = sep
    out["ema_sep_change"] = sep.abs() - sep.abs().shift(5)
    out["bb_width"] = feat["bb_width_atr"]
    out["er"] = efficiency_ratio(close, 20)
    out["bars_since_cp"] = cusum_bars_since_change(np.log(close).diff().fillna(0.0))
    ts = pd.to_datetime(feat["timestamp_utc"], utc=True)
    out["session"] = fx_session(ts.dt.hour.to_numpy())
    return out


def classify(tf: pd.DataFrame, stability_window: int = 20) -> pd.DataFrame:
    """Rule-based level + transition regime with confidence and stability."""
    adx, slope, atr_pct, accel = tf["adx"], tf["adx_slope"], tf["atr_pct"], tf["atr_accel"]
    er, sep_ch, bbw = tf["er"], tf["ema_sep_change"], tf["bb_width"]
    shock = (atr_pct > 0.95) & (accel > 0.25)
    breakout = (bbw < bbw.rolling(200, min_periods=50).quantile(0.2)) & (slope > 0) & (er > 0.3)
    trend = (adx >= 25) & (er > 0.35)
    exhausting = trend & ((slope < -2) | (sep_ch < 0))
    regime = np.select([shock, breakout, exhausting, trend], ["HIGH_VOL_SHOCK", "BREAKOUT_FORMING",
                                                              "TREND_EXHAUSTING", "TREND_STABLE"], default="RANGE")
    # Confidence: distance from the nearest decision threshold, squashed into [0, 1]
    margins = np.vstack([
        np.abs(adx - 25) / 10.0, np.abs(er - 0.35) / 0.2, np.abs(atr_pct - 0.95) / 0.05, np.abs(slope) / 4.0,
    ]).T
    conf = np.clip(np.nanmin(np.nan_to_num(margins, nan=0.0), axis=1), 0, 1)
    reg = pd.Series(regime, index=tf.index)
    stab = np.zeros(len(reg))
    vals = reg.to_numpy()
    for i in range(len(vals)):
        w = vals[max(0, i - stability_window + 1): i + 1]
        stab[i] = np.mean(w == vals[i])
    return pd.DataFrame({"regime": regime, "regime_confidence": conf, "regime_stability": stab}, index=tf.index)


@dataclass
class RegimeMultiplierPolicy:
    unstable_mult: float = 0.5        # HIGH_VOL_SHOCK or stability < min_stability
    stable_trend_mult: float = 1.10   # <= 1.25 by policy
    default_mult: float = 1.0
    min_stability: float = 0.6
    min_confidence: float = 0.3


def regime_risk_multiplier(regime: str, confidence: float, stability: float,
                           policy: RegimeMultiplierPolicy = RegimeMultiplierPolicy()) -> float:
    if regime == "HIGH_VOL_SHOCK" or stability < policy.min_stability:
        return policy.unstable_mult
    if regime == "TREND_STABLE" and confidence >= policy.min_confidence:
        return min(policy.stable_trend_mult, 1.25)
    return policy.default_mult


class GMMForwardFilter:
    """3-state regime model: GMM emissions + transition matrix, causal forward filtering."""

    def __init__(self, n_states: int = 3, seed: int = 0) -> None:
        self.n = n_states
        self.seed = seed
        self.gmm: Optional[GaussianMixture] = None
        self.A: Optional[np.ndarray] = None

    @staticmethod
    def _obs(close: pd.Series, atr: pd.Series) -> np.ndarray:
        r = np.log(close).diff()
        v = np.log(atr / close)
        return np.column_stack([r.fillna(0.0), v.bfill()])

    def fit(self, close: pd.Series, atr: pd.Series) -> "GMMForwardFilter":
        X = self._obs(close, atr)
        self.gmm = GaussianMixture(self.n, covariance_type="full", random_state=self.seed).fit(X)
        lab = self.gmm.predict(X)
        A = np.ones((self.n, self.n))
        np.add.at(A, (lab[:-1], lab[1:]), 1.0)
        self.A = A / A.sum(axis=1, keepdims=True)
        return self

    def filter(self, close: pd.Series, atr: pd.Series) -> np.ndarray:
        """P(state_t | obs_1..t) for each t: uses past and present only."""
        X = self._obs(close, atr)
        like = np.exp(self.gmm._estimate_weighted_log_prob(X) - np.log(self.gmm.weights_))
        alpha = np.zeros((len(X), self.n))
        prev = self.gmm.weights_.copy()
        for t in range(len(X)):
            pred = prev @ self.A if t else prev
            a = pred * like[t]
            s = a.sum()
            alpha[t] = a / s if s > 0 else pred
            prev = alpha[t]
        return alpha


class HMMLearnFilter(GMMForwardFilter):
    """3-state Gaussian HMM fitted with Baum-Welch (hmmlearn); same causal forward filter as above.

    Fitting uses the training window only; ``filter`` uses the learned emissions + transitions and
    past/present observations only (forward algorithm, no smoothing), so there is no look-ahead.
    """

    def fit(self, close: pd.Series, atr: pd.Series) -> "HMMLearnFilter":
        from hmmlearn.hmm import GaussianHMM          # pinned in requirements.txt
        X = self._obs(close, atr)
        self.hmm = GaussianHMM(self.n, covariance_type="full", n_iter=100, random_state=self.seed).fit(X)
        self.A = self.hmm.transmat_
        return self

    def filter(self, close: pd.Series, atr: pd.Series) -> np.ndarray:
        from scipy.stats import multivariate_normal
        X = self._obs(close, atr)
        like = np.column_stack([multivariate_normal(self.hmm.means_[k], self.hmm.covars_[k], allow_singular=True).pdf(X)
                                for k in range(self.n)])
        alpha = np.zeros((len(X), self.n))
        prev = self.hmm.startprob_.copy()
        for t in range(len(X)):
            pred = prev @ self.A if t else prev
            a = pred * like[t]
            s = a.sum()
            alpha[t] = a / s if s > 0 else pred
            prev = alpha[t]
        return alpha


def rolling_gmm_posteriors(close: pd.Series, atr: pd.Series, ts_utc: pd.Series, window_bars: int = 5000,
                           refit_days: int = 7, seed: int = 0) -> np.ndarray:
    """Refit weekly on the trailing window; filter forward only up to each bar (no look-ahead)."""
    ts = to_epoch_seconds(ts_utc)
    out = np.full((len(close), 3), np.nan)
    i = window_bars
    while i < len(close):
        model = GMMForwardFilter(3, seed).fit(close.iloc[i - window_bars:i], atr.iloc[i - window_bars:i])
        j = int(np.searchsorted(ts, ts[i] + refit_days * 86400))
        seg = slice(i - 200, max(j, i + 1))                     # 200 bars of burn-in before the segment
        post = model.filter(close.iloc[seg], atr.iloc[seg])
        out[i:max(j, i + 1)] = post[200:]
        i = max(j, i + 1)
    return out
