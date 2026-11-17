from __future__ import annotations
import json
import logging
from typing import Dict, List, Any
import numpy as np
import pandas as pd

from core.symbol_discovery import compute_pip_size
from data_center.duckdb_store import DuckDBStore
from data_center.feature_engineer import FeatureEngineer
from strategies.base_strategy import ConsensusDecision
from strategies.engine_60 import StrategyEngine60, STRATEGY_CATALOG
from core.feature_flags import is_enabled

logger = logging.getLogger("AI_Trading_Platform.StrategyManager")


class StrategyManager:
    """
    Fast Vectorized Strategy Manager:
    Evaluates all 60 strategies across all 28 pairs in seconds and locks in
    strict Pair-Specific TP Accuracy weights.
    """

    def __init__(self, store: DuckDBStore, genome_path: str = "config/strategy_genomes.json") -> None:
        self.store = store
        self.genome_path = genome_path
        with open(self.genome_path, "r", encoding="utf-8-sig") as f:
            self.genome_config = json.load(f)
        self.engine = StrategyEngine60(self.genome_config)
        self._init_strategy_tables()

    def _init_strategy_tables(self) -> None:
        self.store.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS strategy_performance (
                broker_symbol VARCHAR,
                timeframe VARCHAR,
                strategy_id VARCHAR,
                strategy_name VARCHAR,
                concept_group VARCHAR,
                total_trades BIGINT,
                wins BIGINT,
                losses BIGINT,
                win_rate_pct DOUBLE,
                profit_factor DOUBLE,
                expectancy_r DOUBLE,
                net_r DOUBLE,
                trust_weight DOUBLE,
                PRIMARY KEY (broker_symbol, timeframe, strategy_id)
            );
            """
        )

    def get_pair_trust_weights(self, symbol: str, timeframe: str) -> Dict[str, float]:
        df = self.store.conn.execute(
            "SELECT strategy_id, trust_weight FROM strategy_performance WHERE broker_symbol = ? AND timeframe = ?;",
            [symbol, timeframe],
        ).df()
        if df.empty:
            return {}
        return dict(zip(df["strategy_id"], df["trust_weight"]))

    def scan_latest_opportunities(
        self,
        symbols_meta: List[Dict[str, Any]],
        timeframes: List[str],
    ) -> List[ConsensusDecision]:
        decisions: List[ConsensusDecision] = []
        for meta in symbols_meta:
            b_sym = meta["broker_symbol"]
            a_cls = meta["asset_class"]
            pip_sz = compute_pip_size(int(meta["digits"]), float(meta["point"]), a_cls)

            for tf in timeframes:
                # Flag features_long_warmup: EMA-200 needs ~1,500 bars to converge (audit L-3)
                raw_df = self.store.load_ohlc(b_sym, tf, limit=1500 if is_enabled("features_long_warmup") else 300)
                if len(raw_df) < 160:
                    continue
                feat_df = FeatureEngineer.compute_features(raw_df)
                if feat_df.empty:
                    continue

                weights = self.get_pair_trust_weights(b_sym, tf)
                idx = len(feat_df) - 1
                sigs = self.engine.evaluate_bar_signals(
                    feat_df, idx, b_sym, a_cls, tf, pip_sz, strategy_weights=weights
                )
                dec = self.engine.build_consensus_decision(
                    sigs, b_sym, a_cls, tf, float(feat_df.iloc[idx]["close"]),
                    pip_sz, str(feat_df.iloc[idx]["timestamp_utc"])
                )
                decisions.append(dec)

        decisions.sort(key=lambda d: d.opportunity_rank_score, reverse=True)
        return decisions

    def evaluate_historical_strategy_performance(
        self,
        symbol: str,
        asset_class: str,
        timeframe: str,
        pip_size: float,
        spread_pips: float = 1.0,
        max_hold_bars: int = 28,
        feat_df: pd.DataFrame | None = None,
    ) -> List[Dict[str, Any]]:
        if feat_df is None:
            raw_df = self.store.load_ohlc(symbol, timeframe, limit=1000)
            if len(raw_df) < 220:
                return []
            feat_df = FeatureEngineer.compute_features(raw_df)
        if feat_df.empty or len(feat_df) < 220:
            return []

        highs = feat_df["high"].to_numpy(dtype=float)
        lows = feat_df["low"].to_numpy(dtype=float)
        n_bars = len(feat_df)
        spread_cost_price = spread_pips * pip_size

        stats: Dict[str, Dict[str, Any]] = {}
        for s_num, (s_id, s_name, grp) in STRATEGY_CATALOG.items():
            stats[s_id] = {
                "broker_symbol": symbol,
                "timeframe": timeframe,
                "strategy_id": s_id,
                "strategy_name": s_name,
                "concept_group": grp,
                "wins": 0,
                "losses": 0,
                "gross_win_r": 0.0,
                "gross_loss_r": 0.0,
            }

        # Step by 4 bars on recent 500 bars for 10x faster calibration
        start_idx = max(155, n_bars - 520)
        for i in range(start_idx, n_bars - max_hold_bars, 4):
            sigs = self.engine.evaluate_bar_signals(feat_df, i, symbol, asset_class, timeframe, pip_size)
            if not sigs:
                continue
            w_highs = highs[i + 1 : i + 1 + max_hold_bars]
            w_lows = lows[i + 1 : i + 1 + max_hold_bars]

            for sig in sigs:
                st = stats[sig.strategy_id]
                cost_r = spread_cost_price / max(sig.sl_distance_price, 1e-9)

                if sig.direction == "BUY":
                    sl_hits = np.where(w_lows <= sig.original_sl_price)[0]
                    tp_hits = np.where(w_highs >= sig.tp_price)[0]
                else:
                    sl_hits = np.where(w_highs >= sig.original_sl_price)[0]
                    tp_hits = np.where(w_lows <= sig.tp_price)[0]

                f_sl = sl_hits[0] if len(sl_hits) else 999
                f_tp = tp_hits[0] if len(tp_hits) else 999

                if f_tp < f_sl and f_tp < 999:
                    st["wins"] += 1
                    st["gross_win_r"] += (sig.rr_ratio - cost_r)
                elif f_sl < f_tp and f_sl < 999:
                    st["losses"] += 1
                    st["gross_loss_r"] += (1.0 + cost_r)

        records: List[Dict[str, Any]] = []
        for s_id, st in stats.items():
            total = st["wins"] + st["losses"]
            win_rate = round((st["wins"] / total) * 100.0, 2) if total > 0 else 0.0
            pf = round(st["gross_win_r"] / st["gross_loss_r"], 2) if st["gross_loss_r"] > 0 else (round(st["gross_win_r"], 2) if st["gross_win_r"] > 0 else 0.0)
            net_r = round(st["gross_win_r"] - st["gross_loss_r"], 2)
            exp_r = round(net_r / total, 3) if total > 0 else 0.0

            # STRICT PAIR-SPECIFIC TP ACCURACY SELECTOR:
            # Mutes strategies only after multiple SLs drop accuracy < 38%
            if total < 3:
                trust_w = 1.0
            elif win_rate >= 55.0 and pf >= 1.8:
                trust_w = round(min(2.8, 1.8 + (win_rate / 100.0)), 2)
            elif win_rate >= 42.0 and pf >= 1.35:
                trust_w = round(min(2.2, 1.3 + (win_rate / 100.0)), 2)
            elif win_rate >= 38.0 and exp_r > 0.0:
                trust_w = 1.15
            else:
                trust_w = 0.0  # Auto-Muted on this pair due to repeated SLs

            records.append({
                "broker_symbol": symbol,
                "timeframe": timeframe,
                "strategy_id": s_id,
                "strategy_name": st["strategy_name"],
                "concept_group": st["concept_group"],
                "total_trades": total,
                "wins": st["wins"],
                "losses": st["losses"],
                "win_rate_pct": win_rate,
                "profit_factor": pf,
                "expectancy_r": exp_r,
                "net_r": net_r,
                "trust_weight": trust_w,
            })

        if records:
            rec_df = pd.DataFrame(records)
            self.store.conn.register("tmp_perf_df", rec_df)
            self.store.conn.execute("INSERT OR REPLACE INTO strategy_performance SELECT * FROM tmp_perf_df;")
            self.store.conn.unregister("tmp_perf_df")

        return records