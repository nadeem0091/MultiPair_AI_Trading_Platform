"""AI Module 9: meta-labelling with abstention (Phase 2.2).

Strategies propose candidates; this model estimates P(candidate is profitable after
costs). Labels are the simulator's triple-barrier outcomes (original SL, TP, time
barrier and the live EA management), so they describe the trade that is actually
taken, unlike Module 4 (audit L-4).

* Model: sklearn ``HistGradientBoostingClassifier`` (champion) vs
  ``GradientBoostingClassifier`` (legacy family). LightGBM / CatBoost are not
  installed; adding them needs a PyInstaller packaging check first.
* Purged walk-forward folds. Calibration (sigmoid) is fitted on the last 20% of each
  training fold only, never on test data.
* Promotion compares **net expectancy of the trades the model would take**, then
  calibration (Brier / ECE), never accuracy or AUC.
* Abstention: ``NO_TRADE - INSUFFICIENT EDGE`` unless expected R after costs >= threshold,
  fold-ensemble disagreement is small, and the input is inside the training support.
* Feature stability: permutation importance per fold (SHAP is not installed).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional

import numpy as np
import pandas as pd
from sklearn.calibration import CalibratedClassifierCV
from sklearn.ensemble import GradientBoostingClassifier, HistGradientBoostingClassifier
from sklearn.frozen import FrozenEstimator
from sklearn.inspection import permutation_importance
from sklearn.metrics import brier_score_loss, log_loss, roc_auc_score

from backtester.advanced_validation import purged_walk_forward_splits

BASE_FEATURES = ["f_adx", "f_atr_pct", "f_bbw_atr", "f_vol_ratio", "f_close_pos", "f_ema50_dist", "f_ema200_dist",
                 "f_macd_norm", "f_body_atr", "f_hour", "f_weekday", "f_atr_rank", "sl_atr", "is_buy", "rr_ratio"]


def expected_calibration_error(y: np.ndarray, p: np.ndarray, n_bins: int = 10) -> float:
    bins = np.clip((p * n_bins).astype(int), 0, n_bins - 1)
    ece = 0.0
    for b in range(n_bins):
        m = bins == b
        if m.any():
            ece += m.mean() * abs(y[m].mean() - p[m].mean())
    return float(ece)


def build_xy(led: pd.DataFrame, r_col: str = "ea_net_r") -> pd.DataFrame:
    d = led.copy()
    d["sl_atr"] = d["sl_distance_price"] / (d["f_atr_pct"] * d["entry_price"]).replace(0, np.nan)
    d["is_buy"] = (d["direction"] == "BUY").astype(int)
    for g in sorted(d["concept_group"].unique()):
        d[f"grp_{g}"] = (d["concept_group"] == g).astype(int)
    d["y"] = (d[r_col] > 0).astype(int)
    return d


@dataclass
class AbstentionPolicy:
    min_expected_r: float = 0.05
    max_ensemble_std: float = 0.08
    max_out_of_support: int = 1          # features outside [q01, q99] of training data


@dataclass
class FoldResult:
    fold: int
    n_train: int
    n_test: int
    brier: float
    brier_base: float
    log_loss: float
    ece: float
    auc: float
    take_rate: float
    exp_r_all: float
    exp_r_taken: float
    importances: Dict[str, float] = field(default_factory=dict)


class MetaLabeler:
    def __init__(self, model: str = "hgb", seed: int = 0, policy: AbstentionPolicy = AbstentionPolicy()) -> None:
        self.model_name = model
        self.seed = seed
        self.policy = policy
        self.models: List[CalibratedClassifierCV] = []
        self.features: List[str] = []
        self.q_lo: Optional[np.ndarray] = None
        self.q_hi: Optional[np.ndarray] = None
        self.avg_win = 1.0
        self.avg_loss = 1.0

    def _base(self):
        if self.model_name == "lgbm":
            from lightgbm import LGBMClassifier       # pinned in requirements.txt
            return LGBMClassifier(n_estimators=300, learning_rate=0.05, num_leaves=31, min_child_samples=200,
                                  reg_lambda=1.0, subsample=0.8, subsample_freq=1, colsample_bytree=0.8,
                                  random_state=self.seed, verbose=-1)
        if self.model_name == "gbm":
            return GradientBoostingClassifier(n_estimators=150, max_depth=3, learning_rate=0.05, subsample=0.8,
                                              random_state=self.seed)
        return HistGradientBoostingClassifier(max_iter=250, learning_rate=0.05, max_leaf_nodes=31, l2_regularization=1.0,
                                              min_samples_leaf=200, random_state=self.seed)

    def _fit_calibrated(self, X: np.ndarray, y: np.ndarray) -> CalibratedClassifierCV:
        cut = int(len(X) * 0.8)                          # chronological: fit on first 80%, calibrate on last 20%
        base = self._base().fit(X[:cut], y[:cut])
        cal = CalibratedClassifierCV(FrozenEstimator(base), method="sigmoid")
        return cal.fit(X[cut:], y[cut:])

    def expected_r(self, p: np.ndarray) -> np.ndarray:
        return p * self.avg_win - (1 - p) * self.avg_loss

    def walk_forward(self, d: pd.DataFrame, features: List[str], r_col: str = "ea_net_r", n_splits: int = 5,
                     exit_col: str = "ea_exit_ts", max_train: int = 400_000) -> List[FoldResult]:
        d = d.sort_values("entry_ts").reset_index(drop=True)
        X, y, r = d[features].to_numpy(float), d["y"].to_numpy(), d[r_col].to_numpy()
        out = []
        for k, (tr, te) in enumerate(purged_walk_forward_splits(d["entry_ts"].to_numpy(), d[exit_col].to_numpy(), n_splits)):
            tr = tr[-max_train:]
            m = self._fit_calibrated(X[tr], y[tr])
            p = m.predict_proba(X[te])[:, 1]
            wins, losses = r[tr][r[tr] > 0], -r[tr][r[tr] <= 0]
            self.avg_win, self.avg_loss = float(wins.mean()), float(losses.mean())
            take = self.expected_r(p) >= self.policy.min_expected_r
            sample = te[:: max(1, len(te) // 4000)]
            pi = permutation_importance(m, X[sample], y[sample], scoring="neg_brier_score", n_repeats=3,
                                        random_state=self.seed)
            base = float(y[tr].mean())
            out.append(FoldResult(
                k, len(tr), len(te), float(brier_score_loss(y[te], p)), float(brier_score_loss(y[te], np.full(len(te), base))),
                float(log_loss(y[te], np.clip(p, 1e-6, 1 - 1e-6))), expected_calibration_error(y[te], p),
                float(roc_auc_score(y[te], p)) if len(np.unique(y[te])) > 1 else float("nan"),
                float(take.mean()), float(r[te].mean()), float(r[te][take].mean()) if take.any() else float("nan"),
                dict(zip(features, pi.importances_mean.round(6).tolist()))))
        return out

    def fit_ensemble(self, d: pd.DataFrame, features: List[str], r_col: str = "ea_net_r", n_members: int = 3) -> None:
        """Final model: ``n_members`` models on time-chunked training data (ensemble spread = uncertainty)."""
        d = d.sort_values("entry_ts").reset_index(drop=True)
        X, y, r = d[features].to_numpy(float), d["y"].to_numpy(), d[r_col].to_numpy()
        self.features = features
        self.q_lo, self.q_hi = np.nanquantile(X, 0.01, axis=0), np.nanquantile(X, 0.99, axis=0)
        self.avg_win, self.avg_loss = float(r[r > 0].mean()), float(-r[r <= 0].mean())
        n = len(X)
        self.models = [self._fit_calibrated(X[int(n * i / (n_members + 1)):], y[int(n * i / (n_members + 1)):])
                       for i in range(n_members)]

    def decide(self, x: np.ndarray) -> Dict[str, object]:
        """Trade / abstain decision for one candidate feature vector."""
        x = np.asarray(x, float).reshape(1, -1)
        ps = np.array([m.predict_proba(x)[0, 1] for m in self.models])
        p, sd = float(ps.mean()), float(ps.std())
        er = float(self.expected_r(np.array([p]))[0])
        oos = int(np.sum((x[0] < self.q_lo) | (x[0] > self.q_hi)))
        reasons = []
        if er < self.policy.min_expected_r:
            reasons.append(f"expected R {er:+.3f} < {self.policy.min_expected_r}")
        if sd > self.policy.max_ensemble_std:
            reasons.append(f"model disagreement {sd:.3f} > {self.policy.max_ensemble_std}")
        if oos > self.policy.max_out_of_support:
            reasons.append(f"{oos} features outside training support")
        return {"decision": "TRADE" if not reasons else "NO_TRADE - INSUFFICIENT EDGE", "p": p, "p_std": sd,
                "expected_r": er, "out_of_support": oos, "reasons": reasons}


def stable_features(folds: List[FoldResult], min_positive_share: float = 0.8) -> List[str]:
    """Features whose permutation importance is positive in at least ``min_positive_share`` of folds."""
    names = list(folds[0].importances)
    imp = np.array([[f.importances[n] for n in names] for f in folds])
    return [n for j, n in enumerate(names) if (imp[:, j] > 0).mean() >= min_positive_share]
