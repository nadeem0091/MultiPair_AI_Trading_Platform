from __future__ import annotations
from typing import Dict, List, Tuple, Any
import numpy as np
import pandas as pd

from data_center.duckdb_store import DuckDBStore


class PortfolioCorrelationAnalyzer:
    """
    Computes empirical return correlations across currency pairs from DuckDB OHLC
    history and blocks new positions whose directional correlation with an already
    open position exceeds `max_allowed_correlation` (default 0.75).
    """

    def __init__(self, max_allowed_correlation: float = 0.75) -> None:
        self.max_allowed_correlation = max_allowed_correlation

    @staticmethod
    def build_return_correlation_matrix(
        store: DuckDBStore,
        symbols: List[str],
        timeframe: str = "H1",
        lookback_bars: int = 300,
    ) -> pd.DataFrame:
        series_map: Dict[str, pd.Series] = {}
        for sym in symbols:
            df = store.load_ohlc(sym, timeframe, limit=lookback_bars)
            if len(df) >= 50:
                s = df.set_index("timestamp_utc")["close"].astype(float).pct_change().dropna()
                series_map[sym] = s

        if not series_map:
            return pd.DataFrame()

        combined = pd.DataFrame(series_map).dropna(how="all")
        return combined.corr().round(3)

    def check_correlation_conflict(
        self,
        candidate_symbol: str,
        candidate_direction: str,
        open_positions: List[Dict[str, str]],
        corr_matrix: pd.DataFrame,
    ) -> Tuple[bool, str]:
        """
        Returns (is_allowed, reason).
        Directional correlation = raw_corr * (+1 if same direction else -1).
        """
        if corr_matrix.empty or candidate_symbol not in corr_matrix.columns:
            return True, "NO_CORR_CONFLICT"

        cand_sign = 1.0 if candidate_direction.upper() == "BUY" else -1.0

        for pos in open_positions:
            open_sym = pos["symbol"]
            open_dir = pos["direction"]
            if open_sym not in corr_matrix.columns or open_sym == candidate_symbol:
                continue

            raw_corr = float(corr_matrix.loc[candidate_symbol, open_sym])
            if np.isnan(raw_corr):
                continue

            open_sign = 1.0 if open_dir.upper() == "BUY" else -1.0
            directional_corr = round(raw_corr * cand_sign * open_sign, 3)

            if directional_corr >= self.max_allowed_correlation:
                return (
                    False,
                    f"HIGH_DIRECTIONAL_CORRELATION_WITH_{open_sym}_{open_dir} (corr={directional_corr:+.2f} >= {self.max_allowed_correlation:.2f})",
                )

        return True, "CORRELATION_OK"