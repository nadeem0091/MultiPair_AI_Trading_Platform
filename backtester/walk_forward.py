from __future__ import annotations
from typing import Dict, Any, List
import pandas as pd

from core.symbol_discovery import compute_pip_size
from data_center.feature_engineer import FeatureEngineer
from strategies.engine_60 import StrategyEngine60, STRATEGY_CATALOG
from backtester.engine import MultiPairBacktestEngine


class WalkForwardValidator:
    """
    Performs strict chronological Walk-Forward Out-of-Sample Validation:
    - Window 1 (In-Sample 60%): Evaluates all 60 strategies on past bars and
      computes calibrated Trust Weights (zero access to future test bars).
    - Window 2 (Out-of-Sample 40%): Freezes Trust Weights from In-Sample and
      runs an un-peeked Out-of-Sample backtest with full FTMO transaction costs.
    """

    def __init__(self, genome_config: Dict[str, Any]) -> None:
        self.genome_config = genome_config
        self.bt_engine = MultiPairBacktestEngine(genome_config)
        self.strat_engine = StrategyEngine60(genome_config)

    def _calibrate_insample_weights(
        self,
        feat_df: pd.DataFrame,
        end_insample_idx: int,
        symbol: str,
        asset_class: str,
        timeframe: str,
        pip_size: float,
    ) -> Dict[str, float]:
        highs = feat_df["high"].to_numpy(dtype=float)
        lows = feat_df["low"].to_numpy(dtype=float)

        wins_by_s: Dict[str, int] = {v[0]: 0 for v in STRATEGY_CATALOG.values()}
        loss_by_s: Dict[str, int] = {v[0]: 0 for v in STRATEGY_CATALOG.values()}

        for i in range(155, max(160, end_insample_idx - 24), 2):
            sigs = self.strat_engine.evaluate_bar_signals(feat_df, i, symbol, asset_class, timeframe, pip_size)
            for s in sigs:
                for fwd in range(i + 1, min(i + 25, end_insample_idx)):
                    if s.direction == "BUY":
                        if lows[fwd] <= s.original_sl_price:
                            loss_by_s[s.strategy_id] += 1
                            break
                        if highs[fwd] >= s.tp_price:
                            wins_by_s[s.strategy_id] += 1
                            break
                    else:
                        if highs[fwd] >= s.original_sl_price:
                            loss_by_s[s.strategy_id] += 1
                            break
                        if lows[fwd] <= s.tp_price:
                            wins_by_s[s.strategy_id] += 1
                            break

        weights: Dict[str, float] = {}
        for s_id in wins_by_s:
            w = wins_by_s[s_id]
            l = loss_by_s[s_id]
            tot = w + l
            if tot < 2:
                weights[s_id] = 1.0
            else:
                exp_r = (w * 3.0 - l * 1.0) / tot
                if exp_r > 0.25:
                    weights[s_id] = min(2.0, round(1.0 + exp_r * 0.6, 2))
                elif exp_r > 0.0:
                    weights[s_id] = 1.10
                else:
                    weights[s_id] = 0.20
        return weights

    def run_walk_forward(
        self,
        raw_df: pd.DataFrame,
        spec: Dict[str, Any],
        timeframe: str,
        initial_capital_usd: float = 10000.0,
        risk_per_trade_pct: float = 0.50,
    ) -> Dict[str, Any]:
        feat_df = FeatureEngineer.compute_features(raw_df)
        if len(feat_df) < 350:
            return {"status": "INSUFFICIENT_BARS"}

        split_idx = int(len(feat_df) * 0.60)
        symbol = spec["broker_symbol"]
        asset_class = spec["asset_class"]
        pip_size = compute_pip_size(int(spec["digits"]), float(spec["point"]), asset_class)

        # 1. Calibrate weights strictly on In-Sample [155 .. split_idx]
        insample_weights = self._calibrate_insample_weights(
            feat_df, split_idx, symbol, asset_class, timeframe, pip_size
        )

        # 2. Run In-Sample Backtest
        is_res = self.bt_engine.backtest_symbol(
            raw_df, spec, timeframe, initial_capital_usd, risk_per_trade_pct,
            strategy_weights=insample_weights, start_bar_idx=155, end_bar_idx=split_idx
        )

        # 3. Run Out-of-Sample Backtest [split_idx .. end] using frozen In-Sample weights
        oos_res = self.bt_engine.backtest_symbol(
            raw_df, spec, timeframe, initial_capital_usd, risk_per_trade_pct,
            strategy_weights=insample_weights, start_bar_idx=split_idx, end_bar_idx=len(feat_df) - 33
        )

        return {
            "symbol": symbol,
            "timeframe": timeframe,
            "insample_metrics": is_res["metrics"].to_dict(),
            "oos_metrics": oos_res["metrics"].to_dict(),
            "oos_trades": oos_res["trades"],
        }