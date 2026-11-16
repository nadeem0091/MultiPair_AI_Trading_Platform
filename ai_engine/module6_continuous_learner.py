from __future__ import annotations
import json
import logging
import os
from datetime import datetime, timezone
from typing import Dict, List, Any
import pandas as pd

from strategies.engine_60 import StrategyEngine60

logger = logging.getLogger("AI_Trading_Platform.ContinuousLearner")


class ContinuousSelfImprovingLearner:
    """
    AI MODULE 6: CONTINUOUS LEARNING & AUTONOMOUS STRATEGY SELF-IMPROVEMENT
    - Periodically tests Challenger strategy parameter genomes against the currently
      deployed Champion genome on chronological out-of-sample data.
    - Enforces strict validation gates (Challenger must beat Champion net expectancy R
      and maintain profit factor >= 1.20 on out-of-sample bars).
    - Maintains version history in models/model_registry.json with 1-click rollback.
    """

    def __init__(
        self,
        genome_path: str = "config/strategy_genomes.json",
        registry_path: str = "models/model_registry.json",
    ) -> None:
        self.genome_path = genome_path
        self.registry_path = registry_path
        os.makedirs(os.path.dirname(self.registry_path), exist_ok=True)
        with open(self.genome_path, "r", encoding="utf-8-sig") as f:
            self.genome_config = json.load(f)
        self._init_registry()

    def _init_registry(self) -> None:
        if not os.path.isfile(self.registry_path):
            initial_reg = {
                "active_version": "v1.0.0-baseline",
                "history": [
                    {
                        "version": "v1.0.0-baseline",
                        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                        "status": "DEPLOYED_CHAMPION",
                        "notes": "Initial baseline 60-strategy genome configuration",
                        "per_symbol_overrides": {},
                    }
                ],
            }
            with open(self.registry_path, "w", encoding="utf-8") as f:
                json.dump(initial_reg, f, indent=2)

    @staticmethod
    def _evaluate_genome_slice(
        feat_df: pd.DataFrame,
        start_idx: int,
        end_idx: int,
        symbol: str,
        asset_class: str,
        timeframe: str,
        pip_size: float,
        candidate_cfg: Dict[str, Any],
    ) -> Dict[str, float]:
        engine = StrategyEngine60(candidate_cfg)
        highs = feat_df["high"].to_numpy(dtype=float)
        lows = feat_df["low"].to_numpy(dtype=float)
        n_bars = len(feat_df)

        wins, losses = 0, 0
        win_r, loss_r = 0.0, 0.0

        for idx in range(max(155, start_idx), min(end_idx, n_bars - 24), 3):
            sigs = engine.evaluate_bar_signals(feat_df, idx, symbol, asset_class, timeframe, pip_size)
            if not sigs:
                continue
            dec = engine.build_consensus_decision(
                sigs, symbol, asset_class, timeframe, float(feat_df.iloc[idx]["close"]),
                pip_size, str(feat_df.iloc[idx]["timestamp_utc"])
            )
            if dec.final_action not in ("BUY", "SELL"):
                continue

            for fwd in range(idx + 1, min(idx + 25, n_bars)):
                if dec.final_action == "BUY":
                    if lows[fwd] <= dec.original_sl_price:
                        losses += 1
                        loss_r += 1.0
                        break
                    if highs[fwd] >= dec.tp_price:
                        wins += 1
                        win_r += dec.rr_ratio
                        break
                else:
                    if highs[fwd] >= dec.original_sl_price:
                        losses += 1
                        loss_r += 1.0
                        break
                    if lows[fwd] <= dec.tp_price:
                        wins += 1
                        win_r += dec.rr_ratio
                        break

        total = wins + losses
        net_r = round(win_r - loss_r, 2)
        pf = round(win_r / loss_r, 2) if loss_r > 0 else (win_r if win_r > 0 else 0.0)
        exp_r = round(net_r / total, 3) if total > 0 else 0.0
        return {"trades": total, "net_r": net_r, "pf": pf, "expectancy_r": exp_r}

    def optimize_symbol_champion_challenger(
        self,
        feat_df: pd.DataFrame,
        symbol: str,
        asset_class: str,
        timeframe: str,
        pip_size: float,
    ) -> Dict[str, Any]:
        """
        Tests candidate hyperparameter genomes (SL Buffer ATR, ADX threshold, Volume threshold)
        and promotes a Challenger to Champion ONLY if it beats the Champion on Out-Of-Sample data.
        """
        if feat_df is None or len(feat_df) < 300:
            return {"symbol": symbol, "status": "SKIPPED_SHORT_DATA"}

        oos_start = int(len(feat_df) * 0.60)
        oos_end = len(feat_df) - 25

        # 1. Evaluate current Champion on OOS window
        champ_metrics = self._evaluate_genome_slice(
            feat_df, oos_start, oos_end, symbol, asset_class, timeframe, pip_size, self.genome_config
        )

        # 2. Evaluate Challenger candidates on OOS window
        candidates = [
            {"sl_buffer_atr": 0.10, "vol_Ratio_threshold": 1.00, "adx_trend_threshold": 20.0, "rr_ratio": 3.0},
            {"sl_buffer_atr": 0.20, "vol_Ratio_threshold": 1.15, "adx_trend_threshold": 25.0, "rr_ratio": 3.0},
            {"sl_buffer_atr": 0.25, "vol_Ratio_threshold": 1.20, "adx_trend_threshold": 28.0, "rr_ratio": 3.0},
            {"sl_buffer_atr": 0.15, "vol_Ratio_threshold": 1.05, "adx_trend_threshold": 22.0, "rr_ratio": 2.5},
        ]

        best_challenger = None
        best_metrics = champ_metrics

        for cand in candidates:
            test_cfg = json.loads(json.dumps(self.genome_config))
            test_cfg.setdefault("per_symbol_overrides", {})[symbol] = cand
            m = self._evaluate_genome_slice(
                feat_df, oos_start, oos_end, symbol, asset_class, timeframe, pip_size, test_cfg
            )
            # Validation Gate: Challenger must have >= 3 OOS trades, PF >= 1.20, and strictly higher Net R
            if m["trades"] >= 3 and m["pf"] >= 1.20 and m["net_r"] > best_metrics["net_r"] + 0.5:
                best_metrics = m
                best_challenger = cand

        if best_challenger is not None:
            self.genome_config.setdefault("per_symbol_overrides", {})[symbol] = best_challenger
            with open(self.genome_path, "w", encoding="utf-8") as f:
                json.dump(self.genome_config, f, indent=2)

            self._record_deployment(symbol, best_challenger, champ_metrics, best_metrics)
            return {
                "symbol": symbol,
                "status": "CHALLENGER_PROMOTED",
                "champion_oos_net_r": champ_metrics["net_r"],
                "challenger_oos_net_r": best_metrics["net_r"],
                "challenger_oos_pf": best_metrics["pf"],
                "new_params": best_challenger,
            }

        return {
            "symbol": symbol,
            "status": "CHAMPION_RETAINED",
            "champion_oos_net_r": champ_metrics["net_r"],
            "champion_oos_pf": champ_metrics["pf"],
        }

    def _record_deployment(
        self, symbol: str, new_params: Dict[str, Any], old_m: Dict[str, float], new_m: Dict[str, float]
    ) -> None:
        with open(self.registry_path, "r", encoding="utf-8-sig") as f:
            reg = json.load(f)

        ver_num = len(reg.get("history", [])) + 1
        new_ver = f"v1.{ver_num}.0-auto-{symbol}"
        reg["active_version"] = new_ver
        reg.setdefault("history", []).append({
            "version": new_ver,
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "symbol": symbol,
            "status": "PROMOTED_CHALLENGER",
            "old_champion_net_r": old_m["net_r"],
            "new_challenger_net_r": new_m["net_r"],
            "promoted_params": new_params,
        })
        with open(self.registry_path, "w", encoding="utf-8") as f:
            json.dump(reg, f, indent=2)

    def rollback_to_previous_version(self) -> str:
        with open(self.registry_path, "r", encoding="utf-8-sig") as f:
            reg = json.load(f)
        hist = reg.get("history", [])
        if len(hist) > 1:
            hist.pop()
            reg["active_version"] = hist[-1]["version"]
            with open(self.registry_path, "w", encoding="utf-8") as f:
                json.dump(reg, f, indent=2)
        return reg["active_version"]