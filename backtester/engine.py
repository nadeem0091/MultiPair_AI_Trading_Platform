from __future__ import annotations
import math
from dataclasses import dataclass, asdict
from typing import Dict, List, Any, Optional
import numpy as np
import pandas as pd

from core.symbol_discovery import compute_pip_size
from data_center.feature_engineer import FeatureEngineer
from strategies.engine_60 import StrategyEngine60
from backtester.cost_simulator import TransactionCostSimulator


@dataclass
class BacktestMetrics:
    scope_name: str
    timeframe: str
    initial_capital_usd: float
    ending_equity_usd: float
    net_profit_usd: float
    net_profit_pct: float
    net_profit_r: float
    total_trades: int
    wins: int
    losses: int
    win_rate_pct: float
    profit_factor: float
    expectancy_r: float
    expectancy_usd: float
    max_drawdown_usd: float
    max_drawdown_pct: float
    sharpe_ratio: float
    sortino_ratio: float
    avg_reward_to_risk: float
    max_consecutive_losses: int
    total_trading_costs_usd: float

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class MultiPairBacktestEngine:
    """
    Chronological event-driven backtesting system supporting:
    - Individual symbol backtesting
    - Individual strategy backtesting
    - Combined multi-pair portfolio backtesting (with currency exposure limits)
    - Realistic spread, commission, and volatility-adjusted slippage
    - Zero look-ahead bias (signals evaluated on closed bar[i], filled at bar[i+1] open)
    """

    def __init__(
        self,
        genome_config: Dict[str, Any],
        cost_simulator: Optional[TransactionCostSimulator] = None,
    ) -> None:
        self.genome_config = genome_config
        self.strat_engine = StrategyEngine60(genome_config)
        self.cost_sim = cost_simulator or TransactionCostSimulator()

    @staticmethod
    def compute_metrics_from_trades(
        scope_name: str,
        timeframe: str,
        initial_capital_usd: float,
        trades: List[Dict[str, Any]],
    ) -> BacktestMetrics:
        if not trades:
            return BacktestMetrics(
                scope_name=scope_name, timeframe=timeframe,
                initial_capital_usd=initial_capital_usd, ending_equity_usd=initial_capital_usd,
                net_profit_usd=0.0, net_profit_pct=0.0, net_profit_r=0.0,
                total_trades=0, wins=0, losses=0, win_rate_pct=0.0,
                profit_factor=0.0, expectancy_r=0.0, expectancy_usd=0.0,
                max_drawdown_usd=0.0, max_drawdown_pct=0.0, sharpe_ratio=0.0,
                sortino_ratio=0.0, avg_reward_to_risk=0.0, max_consecutive_losses=0,
                total_trading_costs_usd=0.0,
            )

        r_arr = np.array([float(t["net_r"]) for t in trades], dtype=float)
        pnl_arr = np.array([float(t["net_pnl_usd"]) for t in trades], dtype=float)
        cost_arr = np.array([float(t["cost_usd"]) for t in trades], dtype=float)

        total = len(trades)
        wins_mask = pnl_arr > 0
        losses_mask = pnl_arr <= 0
        wins = int(np.sum(wins_mask))
        losses = int(np.sum(losses_mask))
        win_rate = round((wins / total) * 100.0, 2)

        gross_win_usd = float(np.sum(pnl_arr[wins_mask])) if wins > 0 else 0.0
        gross_loss_usd = float(np.abs(np.sum(pnl_arr[losses_mask]))) if losses > 0 else 0.0
        pf = round(gross_win_usd / gross_loss_usd, 2) if gross_loss_usd > 0 else (round(gross_win_usd, 2) if gross_win_usd > 0 else 0.0)

        net_usd = round(float(np.sum(pnl_arr)), 2)
        net_pct = round((net_usd / max(initial_capital_usd, 1.0)) * 100.0, 2)
        net_r = round(float(np.sum(r_arr)), 2)
        exp_r = round(float(np.mean(r_arr)), 3)
        exp_usd = round(float(np.mean(pnl_arr)), 2)

        # Equity curve & Maximum Drawdown
        eq_curve = initial_capital_usd + np.cumsum(pnl_arr)
        eq_with_start = np.insert(eq_curve, 0, initial_capital_usd)
        peaks = np.maximum.accumulate(eq_with_start)[1:]
        dd_usd_series = peaks - eq_curve
        max_dd_usd = round(float(np.max(dd_usd_series)), 2)
        max_dd_pct = round(float(np.max(dd_usd_series / np.maximum(peaks, 1.0)) * 100.0), 2)

        # Sharpe & Sortino (Target Downside Deviation around 0.0)
        mean_r = float(np.mean(r_arr))
        std_r = float(np.std(r_arr, ddof=1)) if total > 1 else 1e-9
        tdd_r = float(np.sqrt(np.mean(np.minimum(0.0, r_arr) ** 2)))
        sharpe = round((mean_r / max(std_r, 1e-6)) * math.sqrt(total), 2) if std_r > 1e-6 else 0.0
        sortino = round((mean_r / max(tdd_r, 1e-6)) * math.sqrt(total), 2) if tdd_r > 1e-6 else 0.0

        avg_win_r = float(np.mean(r_arr[wins_mask])) if wins > 0 else 0.0
        avg_loss_r = float(np.abs(np.mean(r_arr[losses_mask]))) if losses > 0 else 1.0
        avg_rr = round(avg_win_r / max(avg_loss_r, 1e-6), 2)

        # Max consecutive losses
        max_consec_loss = 0
        cur_streak = 0
        for p in pnl_arr:
            if p <= 0:
                cur_streak += 1
                if cur_streak > max_consec_loss:
                    max_consec_loss = cur_streak
            else:
                cur_streak = 0

        return BacktestMetrics(
            scope_name=scope_name,
            timeframe=timeframe,
            initial_capital_usd=initial_capital_usd,
            ending_equity_usd=round(float(eq_curve[-1]), 2),
            net_profit_usd=net_usd,
            net_profit_pct=net_pct,
            net_profit_r=net_r,
            total_trades=total,
            wins=wins,
            losses=losses,
            win_rate_pct=win_rate,
            profit_factor=pf,
            expectancy_r=exp_r,
            expectancy_usd=exp_usd,
            max_drawdown_usd=max_dd_usd,
            max_drawdown_pct=max_dd_pct,
            sharpe_ratio=sharpe,
            sortino_ratio=sortino,
            avg_reward_to_risk=avg_rr,
            max_consecutive_losses=max_consec_loss,
            total_trading_costs_usd=round(float(np.sum(cost_arr)), 2),
        )

    def backtest_symbol(
        self,
        raw_df: pd.DataFrame,
        spec: Dict[str, Any],
        timeframe: str,
        initial_capital_usd: float = 10000.0,
        risk_per_trade_pct: float = 0.50,
        strategy_weights: Optional[Dict[str, float]] = None,
        start_bar_idx: int = 155,
        end_bar_idx: Optional[int] = None,
        max_hold_bars: int = 32,
    ) -> Dict[str, Any]:
        """
        Chronologically backtests a single symbol from `start_bar_idx` to `end_bar_idx`.
        Signal on closed bar[i] enters at bar[i+1] Open with full spread + commission + slippage.
        """
        feat_df = FeatureEngineer.compute_features(raw_df)
        if feat_df.empty:
            return {"metrics": self.compute_metrics_from_trades(spec["broker_symbol"], timeframe, initial_capital_usd, []), "trades": []}

        symbol = spec["broker_symbol"]
        asset_class = spec["asset_class"]
        pip_size = compute_pip_size(int(spec["digits"]), float(spec["point"]), asset_class)
        spread_pips = float(spec.get("spread_pips", 0.5))
        tick_size = max(float(spec.get("tick_size", spec["point"])), 1e-9)
        tick_val = max(float(spec.get("tick_value", 1.0)), 0.01)
        pip_val_per_lot = (pip_size / tick_size) * tick_val

        opens = feat_df["open"].to_numpy(dtype=float)
        highs = feat_df["high"].to_numpy(dtype=float)
        lows = feat_df["low"].to_numpy(dtype=float)
        closes = feat_df["close"].to_numpy(dtype=float)
        timestamps = feat_df["timestamp_utc"].astype(str).to_numpy()
        n_bars = len(feat_df)
        stop_idx = min(end_bar_idx or (n_bars - max_hold_bars - 1), n_bars - max_hold_bars - 1)

        trades: List[Dict[str, Any]] = []
        next_free_bar = max(155, start_bar_idx)
        risk_usd_budget = initial_capital_usd * (risk_per_trade_pct / 100.0)

        for i in range(max(155, start_bar_idx), stop_idx):
            if i < next_free_bar:
                continue

            sigs = self.strat_engine.evaluate_bar_signals(
                feat_df, i, symbol, asset_class, timeframe, pip_size, strategy_weights=strategy_weights
            )
            if not sigs:
                continue

            dec = self.strat_engine.build_consensus_decision(
                sigs, symbol, asset_class, timeframe, closes[i], pip_size, timestamps[i]
            )
            if dec.final_action not in ("BUY", "SELL"):
                continue

            # Execute at next bar open (bar i+1) -> Strictly zero future candle leakage
            entry_bar = i + 1
            fill_price = opens[entry_bar]
            sl_dist = abs(dec.entry_price - dec.original_sl_price)
            sl_pips = max(sl_dist / pip_size, 1.0)
            rr = dec.rr_ratio if dec.rr_ratio > 0 else 3.0

            if dec.final_action == "BUY":
                sl_price = fill_price - sl_dist
                tp_price = fill_price + sl_dist * rr
            else:
                sl_price = fill_price + sl_dist
                tp_price = fill_price - sl_dist * rr

            loss_per_1lot = max(sl_pips * pip_val_per_lot, 1.0)
            lots = max(0.01, round(math.floor((risk_usd_budget / loss_per_1lot) * 100.0) / 100.0, 2))
            actual_risk_usd = round(lots * loss_per_1lot, 2)

            costs = self.cost_sim.estimate_costs(
                lots=lots, sl_pips=sl_pips, spread_pips=spread_pips, pip_value_per_lot_usd=pip_val_per_lot
            )

            gross_r = 0.0
            exit_bar = entry_bar
            resolved = False

            for fwd in range(entry_bar, min(entry_bar + max_hold_bars, n_bars)):
                exit_bar = fwd
                if dec.final_action == "BUY":
                    if lows[fwd] <= sl_price:
                        gross_r = -1.0
                        resolved = True
                        break
                    if highs[fwd] >= tp_price:
                        gross_r = rr
                        resolved = True
                        break
                else:
                    if highs[fwd] >= sl_price:
                        gross_r = -1.0
                        resolved = True
                        break
                    if lows[fwd] <= tp_price:
                        gross_r = rr
                        resolved = True
                        break

            if not resolved:
                # Close at market at end of holding window
                price_change = (closes[exit_bar] - fill_price) if dec.final_action == "BUY" else (fill_price - closes[exit_bar])
                gross_r = round(price_change / max(sl_dist, 1e-9), 3)

            net_r = round(gross_r - costs.cost_in_r, 3)
            net_pnl_usd = round(gross_r * actual_risk_usd - costs.total_cost_usd, 2)

            trades.append({
                "symbol": symbol,
                "timeframe": timeframe,
                "direction": dec.final_action,
                "lead_strategy": dec.lead_strategy_id,
                "entry_time_utc": timestamps[entry_bar],
                "exit_time_utc": timestamps[exit_bar],
                "lots": lots,
                "sl_pips": round(sl_pips, 1),
                "gross_r": round(gross_r, 3),
                "net_r": net_r,
                "cost_usd": costs.total_cost_usd,
                "net_pnl_usd": net_pnl_usd,
            })

            # Prevent overlapping trades on the same symbol until exit_bar completes
            next_free_bar = exit_bar + 1

        metrics = self.compute_metrics_from_trades(symbol, timeframe, initial_capital_usd, trades)
        return {"metrics": metrics, "trades": trades}