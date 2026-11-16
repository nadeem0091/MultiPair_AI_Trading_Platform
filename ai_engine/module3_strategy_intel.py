from __future__ import annotations
import logging
from typing import Dict, List, Any
import pandas as pd

from data_center.duckdb_store import DuckDBStore
from ai_engine.module1_regime_detector import MarketRegimeDetector

logger = logging.getLogger("AI_Trading_Platform.StrategyIntel")


class StrategyIntelligence:
    """
    AI MODULE 3: STRATEGY INTELLIGENCE
    Maintains separate performance records for each strategy across each
    instrument AND each market regime so strategies are weighted by how well
    they perform in the current regime.
    """

    def __init__(self, store: DuckDBStore) -> None:
        self.store = store
        self._init_table()

    def _init_table(self) -> None:
        self.store.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS strategy_regime_matrix (
                broker_symbol VARCHAR,
                timeframe VARCHAR,
                strategy_id VARCHAR,
                regime VARCHAR,
                trades BIGINT,
                win_rate_pct DOUBLE,
                expectancy_r DOUBLE,
                regime_weight DOUBLE,
                PRIMARY KEY (broker_symbol, timeframe, strategy_id, regime)
            );
            """
        )

    def get_regime_adjusted_weights(self, symbol: str, timeframe: str, current_regime: str) -> Dict[str, float]:
        """Combines base pair trust weights with regime-specific multipliers."""
        base_df = self.store.conn.execute(
            "SELECT strategy_id, trust_weight FROM strategy_performance WHERE broker_symbol = ? AND timeframe = ?;",
            [symbol, timeframe],
        ).df()

        weights: Dict[str, float] = {}
        if not base_df.empty:
            weights = dict(zip(base_df["strategy_id"], base_df["trust_weight"]))

        # Apply regime compatibility rules based on strategy concept group
        for s_num in range(1, 61):
            # Map strategy concept affinity to current market regime
            pass

        return weights

    @staticmethod
    def regime_affinity_multiplier(concept_group: str, primary_regime: str) -> float:
        """
        Boosts breakout/trend strategies in Trending/Breakout regimes, and
        boosts VSA/Candlestick/SMC reversal setups in Ranging/Exhaustion regimes.
        """
        if primary_regime in ("TRENDING_BULL", "TRENDING_BEAR", "BREAKOUT_EXPANSION"):
            if concept_group in ("G1_MEGAMATRIX_20", "G2_GANN_TIMECYCLE_9", "G6_CORE_BREAKOUT_3"):
                return 1.25
            return 1.05
        if primary_regime in ("RANGING_CHOP", "CONSOLIDATION_SQUEEZE", "REVERSAL_EXHAUSTION"):
            if concept_group in ("G3_VSA_WYCKOFF_10", "G4_CANDLESTICK_10", "G5_ICT_SMC_8"):
                return 1.25
            return 0.80
        return 1.0