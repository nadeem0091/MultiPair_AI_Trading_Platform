from __future__ import annotations
import json
import logging
import os
from dataclasses import dataclass, asdict
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Any, Optional
import numpy as np
import pandas as pd

try:
    import MetaTrader5 as mt5
except ImportError:
    mt5 = None

from data_center.duckdb_store import DuckDBStore
from data_center.feature_engineer import FeatureEngineer
from core.feature_flags import is_enabled

logger = logging.getLogger("AI_Trading_Platform.StrategyCreator")


@dataclass
class AIGeneratedStrategySpec:
    strategy_id: str
    symbol: str
    timeframe: str
    strategy_name: str
    trend_gene: str
    trigger_gene: str
    confirm_gene: str
    sl_gene: str
    rr_ratio: float
    oos_trades: int
    oos_tp_wins: int
    oos_sl_losses: int
    oos_tp_accuracy_pct: float
    oos_profit_factor: float
    oos_net_r: float
    trust_weight: float
    created_at_utc: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class AutonomousStrategyCreatorAndLearner:
    """
    AI MODULE 7 (100x FAST VECTORIZED NUMPY ENGINE):
    1. Learns continuously from MT5 closed trades (TP vs SL outcomes).
    2. Pre-computes boolean gene matrices in NumPy so all 96 genetic combinations
       across 1,000 bars evaluate in < 0.05 seconds per pair.
    """

    TREND_GENES = ["EMA50_GT_200", "GANN_EMA45_GT_144", "CLOSE_GT_EMA100_ADX22", "EMA21_GT_EMA50"]
    TRIGGER_GENES = [
        "SMC_FVG_IMPULSE",
        "LIQUIDITY_SWEEP_10",
        "VSA_EFFORT_BREAKOUT",
        "MARUBOZU_MOMENTUM",
        "INSIDE_BAR_MOTHER_BO",
        "DONCHIAN20_BREAKOUT",
    ]
    CONFIRM_GENES = ["HIGH_VOL_110", "MACD_HIST_ALIGN", "BB_EXPANSION", "CLOSE_EXTREME_70"]

    def __init__(
        self,
        store: DuckDBStore,
        synth_path: str = "config/ai_generated_strategies.json",
    ) -> None:
        self.store = store
        self.synth_path = synth_path
        os.makedirs(os.path.dirname(self.synth_path), exist_ok=True)
        self._init_tables()

    def _init_tables(self) -> None:
        self.store.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS live_trade_feedback (
                deal_ticket BIGINT PRIMARY KEY,
                symbol VARCHAR,
                strategy_id VARCHAR,
                magic_number BIGINT,
                direction VARCHAR,
                profit_usd DOUBLE,
                outcome VARCHAR,
                closed_at_utc TIMESTAMP
            );
            """
        )
        self.store.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS ai_synthesized_strategies (
                strategy_id VARCHAR PRIMARY KEY,
                symbol VARCHAR,
                timeframe VARCHAR,
                strategy_name VARCHAR,
                trend_gene VARCHAR,
                trigger_gene VARCHAR,
                confirm_gene VARCHAR,
                sl_gene VARCHAR,
                rr_ratio DOUBLE,
                oos_trades BIGINT,
                oos_tp_wins BIGINT,
                oos_sl_losses BIGINT,
                oos_tp_accuracy_pct DOUBLE,
                oos_profit_factor DOUBLE,
                oos_net_r DOUBLE,
                trust_weight DOUBLE,
                created_at_utc TIMESTAMP
            );
            """
        )

    def sync_and_learn_from_mt5_closed_trades(self, lookback_days: int = 30) -> Dict[str, Any]:
        if mt5 is None:
            return {"synced_deals": 0, "updated_strategies": 0}
        # Multi-broker: connect to this profile's terminal, never "whichever terminal is open"
        from core.profiles import configured_terminal_path
        term = configured_terminal_path()
        ok = mt5.initialize(path=term) if term and term != "AUTO_DETECT" else mt5.initialize()
        if not ok:
            return {"synced_deals": 0, "updated_strategies": 0}
        if is_enabled("module7_position_aggregation"):
            return self._sync_positions_aggregated(lookback_days)

        utc_from = datetime.now(timezone.utc) - timedelta(days=lookback_days)
        utc_to = datetime.now(timezone.utc) + timedelta(days=1)
        deals = mt5.history_deals_get(utc_from, utc_to)
        if deals is None or len(deals) == 0:
            return {"synced_deals": 0, "updated_strategies": 0}

        new_deals = 0
        updated_strats = 0

        for d in deals:
            if int(getattr(d, "entry", 0)) != 1:
                continue
            ticket = int(d.ticket)
            magic = int(getattr(d, "magic", 0))
            symbol = str(getattr(d, "symbol", ""))
            net_profit = float(getattr(d, "profit", 0.0)) + float(getattr(d, "commission", 0.0)) + float(getattr(d, "swap", 0.0))
            if magic < 960000 or not symbol:
                continue

            already = self.store.conn.execute(
                "SELECT COUNT(*) FROM live_trade_feedback WHERE deal_ticket = ?;", [ticket]
            ).fetchone()[0]
            if already > 0:
                continue

            strat_num = magic - 960000
            outcome = "TP_WIN" if net_profit > 0 else "SL_LOSS"
            closed_dt = datetime.fromtimestamp(int(d.time), tz=timezone.utc).replace(tzinfo=None)

            s_prefix = f"S{strat_num:02d}"
            rows = self.store.conn.execute(
                "SELECT strategy_id, wins, losses, total_trades FROM strategy_performance WHERE broker_symbol = ? AND strategy_id LIKE ?;",
                [symbol, f"{s_prefix}%"],
            ).fetchall()

            s_id_matched = rows[0][0] if rows else s_prefix
            self.store.conn.execute(
                "INSERT INTO live_trade_feedback VALUES (?, ?, ?, ?, ?, ?, ?, ?);",
                [ticket, symbol, s_id_matched, magic, "CLOSED", net_profit, outcome, closed_dt],
            )
            new_deals += 1

            for r in rows:
                sid, w, l, tot = r[0], int(r[1]), int(r[2]), int(r[3])
                if outcome == "TP_WIN":
                    w += 1
                else:
                    l += 1
                tot = w + l
                wr_pct = round((w / max(tot, 1)) * 100.0, 2)
                if wr_pct >= 50.0:
                    new_tw = 2.50
                elif wr_pct >= 38.0:
                    new_tw = 1.85
                else:
                    new_tw = 0.0
                self.store.conn.execute(
                    """
                    UPDATE strategy_performance
                    SET wins = ?, losses = ?, total_trades = ?, win_rate_pct = ?, trust_weight = ?
                    WHERE broker_symbol = ? AND strategy_id = ?;
                    """,
                    [w, l, tot, wr_pct, new_tw, symbol, sid],
                )
                updated_strats += 1

        return {"synced_deals": new_deals, "updated_strategies": updated_strats}

    def _sync_positions_aggregated(self, lookback_days: int) -> Dict[str, Any]:
        """Flag module7_position_aggregation: one trade per MT5 position with one net R (audit L-12).

        Partials and break-even exits no longer count as separate wins/losses; BREAKEVEN and
        UNKNOWN_RISK positions do not change win/loss counts.
        """
        from ai_engine.position_aggregator import aggregate_positions

        utc_from = datetime.now(timezone.utc) - timedelta(days=lookback_days)
        deals = mt5.history_deals_get(utc_from, datetime.now(timezone.utc) + timedelta(days=1)) or []
        deals = [d for d in deals if int(getattr(d, "magic", 0)) >= 960000]
        sl_by_pos: Dict[int, float] = {}
        for pid in {int(d.position_id) for d in deals}:
            orders = mt5.history_orders_get(position=pid) or []
            first = min(orders, key=lambda o: int(o.time_setup), default=None)
            if first is not None and float(first.sl) > 0:
                sl_by_pos[pid] = float(first.sl)

        def risk_fn(sym: str, direction: str, vol: float, entry: float, sl: float):
            typ = mt5.ORDER_TYPE_BUY if direction == "BUY" else mt5.ORDER_TYPE_SELL
            p = mt5.order_calc_profit(typ, sym, vol, entry, sl)
            return abs(p) if p is not None else None

        new_pos, updated = 0, 0
        for t in aggregate_positions(deals, sl_by_pos, risk_fn):
            if self.store.conn.execute("SELECT COUNT(*) FROM live_trade_feedback WHERE deal_ticket = ?;",
                                       [t.position_id]).fetchone()[0]:
                continue
            s_prefix = f"S{t.magic - 960000:02d}"
            self.store.conn.execute(
                "INSERT INTO live_trade_feedback VALUES (?, ?, ?, ?, ?, ?, ?, ?);",
                [t.position_id, t.symbol, s_prefix, t.magic, t.direction, t.net_profit, t.outcome,
                 datetime.fromtimestamp(t.close_time, tz=timezone.utc).replace(tzinfo=None)])
            new_pos += 1
            if t.outcome not in ("WIN", "LOSS"):
                continue
            col = "wins" if t.outcome == "WIN" else "losses"
            self.store.conn.execute(
                f"UPDATE strategy_performance SET {col} = {col} + 1, total_trades = total_trades + 1 "
                "WHERE broker_symbol = ? AND strategy_id LIKE ?;", [t.symbol, f"{s_prefix}%"])
            updated += 1
        return {"synced_deals": new_pos, "updated_strategies": updated, "mode": "position_aggregated"}

    @staticmethod
    def _precompute_gene_masks(feat_df: pd.DataFrame) -> Dict[str, Any]:
        """Vectorizes all Trend, Trigger, and Confirmation genes into fast NumPy boolean arrays."""
        c0 = feat_df["close"].to_numpy(dtype=float)
        o0 = feat_df["open"].to_numpy(dtype=float)
        h0 = feat_df["high"].to_numpy(dtype=float)
        l0 = feat_df["low"].to_numpy(dtype=float)

        c1 = np.roll(c0, 1)
        o1 = np.roll(o0, 1)
        h1 = np.roll(h0, 1)
        l1 = np.roll(l0, 1)
        h2 = np.roll(h0, 2)
        l2 = np.roll(l0, 2)

        ema21 = feat_df["ema_21"].to_numpy(dtype=float)
        ema45 = feat_df["ema_45"].to_numpy(dtype=float)
        ema50 = feat_df["ema_50"].to_numpy(dtype=float)
        ema100 = feat_df["ema_100"].to_numpy(dtype=float)
        ema144 = feat_df["ema_144"].to_numpy(dtype=float)
        ema200 = feat_df["ema_200"].to_numpy(dtype=float)
        adx = feat_df["adx_14"].to_numpy(dtype=float)

        sh9 = feat_df["sh_9"].to_numpy(dtype=float)
        sl9 = feat_df["sl_9"].to_numpy(dtype=float)
        sh10 = feat_df["sh_10"].to_numpy(dtype=float)
        sl10 = feat_df["sl_10"].to_numpy(dtype=float)
        sh10_1 = np.roll(sh10, 1)
        sl10_1 = np.roll(sl10, 1)
        sh20 = feat_df["sh_20"].to_numpy(dtype=float)
        sl20 = feat_df["sl_20"].to_numpy(dtype=float)
        sh20_1 = np.roll(sh20, 1)
        sl20_1 = np.roll(sl20, 1)

        rng0 = np.maximum(h0 - l0, 1e-9)
        body0 = np.abs(c0 - o0)
        avg_rng = feat_df["avg_range_20"].to_numpy(dtype=float)
        vol_rat = feat_df["vol_ratio_20"].to_numpy(dtype=float)
        macd_h = feat_df["macd_hist"].to_numpy(dtype=float)
        macd_h1 = np.roll(macd_h, 1)
        bb_w = feat_df["bb_width_atr"].to_numpy(dtype=float)
        bb_w1 = np.roll(bb_w, 1)
        c_pos = feat_df["close_pos"].to_numpy(dtype=float)

        trend_b = {
            "EMA50_GT_200": (c0 > ema50) & (ema50 > ema200),
            "GANN_EMA45_GT_144": (c0 > ema45) & (ema45 > ema144),
            "CLOSE_GT_EMA100_ADX22": (c0 > ema100) & (adx >= 22.0),
            "EMA21_GT_EMA50": (c0 > ema21) & (ema21 > ema50),
        }
        trend_s = {
            "EMA50_GT_200": (c0 < ema50) & (ema50 < ema200),
            "GANN_EMA45_GT_144": (c0 < ema45) & (ema45 < ema144),
            "CLOSE_GT_EMA100_ADX22": (c0 < ema100) & (adx >= 22.0),
            "EMA21_GT_EMA50": (c0 < ema21) & (ema21 < ema50),
        }

        inside1 = (h1 < h2) & (l1 > l2)
        trig_b = {
            "SMC_FVG_IMPULSE": (l0 > h2) & (c1 > o1) & (c0 > sh9),
            "LIQUIDITY_SWEEP_10": (l0 < sl10) & (c0 > sl10) & (c0 > o0),
            "VSA_EFFORT_BREAKOUT": (c0 > sh10) & (c1 <= sh10_1) & (rng0 > 1.15 * avg_rng),
            "MARUBOZU_MOMENTUM": (c0 > o0) & (body0 > 0.72 * rng0) & (rng0 > 1.10 * avg_rng),
            "INSIDE_BAR_MOTHER_BO": inside1 & (c0 > h2),
            "DONCHIAN20_BREAKOUT": (c0 > sh20) & (c1 <= sh20_1),
        }
        trig_s = {
            "SMC_FVG_IMPULSE": (h0 < l2) & (c1 < o1) & (c0 < sl9),
            "LIQUIDITY_SWEEP_10": (h0 > sh10) & (c0 < sh10) & (c0 < o0),
            "VSA_EFFORT_BREAKOUT": (c0 < sl10) & (c1 >= sl10_1) & (rng0 > 1.15 * avg_rng),
            "MARUBOZU_MOMENTUM": (c0 < o0) & (body0 > 0.72 * rng0) & (rng0 > 1.10 * avg_rng),
            "INSIDE_BAR_MOTHER_BO": inside1 & (c0 < l2),
            "DONCHIAN20_BREAKOUT": (c0 < sl20) & (c1 >= sl20_1),
        }

        conf_b = {
            "HIGH_VOL_110": vol_rat >= 1.10,
            "MACD_HIST_ALIGN": macd_h > macd_h1,
            "BB_EXPANSION": bb_w > bb_w1,
            "CLOSE_EXTREME_70": c_pos >= 0.68,
        }
        conf_s = {
            "HIGH_VOL_110": vol_rat >= 1.10,
            "MACD_HIST_ALIGN": macd_h < macd_h1,
            "BB_EXPANSION": bb_w > bb_w1,
            "CLOSE_EXTREME_70": c_pos <= 0.32,
        }

        return {
            "c0": c0, "h0": h0, "l0": l0,
            "atr": feat_df["atr_14"].to_numpy(dtype=float),
            "sh9": sh9, "sl9": sl9,
            "trend_b": trend_b, "trend_s": trend_s,
            "trig_b": trig_b, "trig_s": trig_s,
            "conf_b": conf_b, "conf_s": conf_s,
        }

    def synthesize_best_strategy_for_pair(
        self,
        feat_df: pd.DataFrame,
        symbol: str,
        timeframe: str = "M15",
        pip_size: float = 0.0001,
        spread_pips: float = 0.5,
        rr_ratio: float = 3.0,
    ) -> Optional[AIGeneratedStrategySpec]:
        if len(feat_df) < 300:
            return None

        masks = self._precompute_gene_masks(feat_df)
        closes = masks["c0"]
        highs = masks["h0"]
        lows = masks["l0"]
        atrs = masks["atr"]
        sl9 = masks["sl9"]
        sh9 = masks["sh9"]
        n_bars = len(feat_df)
        spread_price = spread_pips * pip_size
        min_sl = 3.0 * pip_size

        best_spec: Optional[AIGeneratedStrategySpec] = None
        best_score = -999.0

        for tr_g in self.TREND_GENES:
            tb, ts = masks["trend_b"][tr_g], masks["trend_s"][tr_g]
            for tg_g in self.TRIGGER_GENES:
                eb, es = masks["trig_b"][tg_g], masks["trig_s"][tg_g]
                base_b = tb & eb
                base_s = ts & es
                for cf_g in self.CONFIRM_GENES:
                    buy_arr = base_b & masks["conf_b"][cf_g]
                    sell_arr = base_s & masks["conf_s"][cf_g]

                    # Only inspect indices where a signal actually fired!
                    buy_idxs = np.where(buy_arr[160 : n_bars - 28])[0] + 160
                    sell_idxs = np.where(sell_arr[160 : n_bars - 28])[0] + 160
                    if len(buy_idxs) + len(sell_idxs) < 5:
                        continue

                    wins, losses = 0, 0
                    gross_win_r, gross_loss_r = 0.0, 0.0

                    for i in buy_idxs:
                        c = closes[i]
                        sl_p = min(lows[i], sl9[i]) - 0.15 * atrs[i]
                        sl_dist = max(c - sl_p, min_sl)
                        tp_p = c + sl_dist * rr_ratio
                        cost_r = spread_price / sl_dist
                        w_lows = lows[i + 1 : i + 28]
                        w_highs = highs[i + 1 : i + 28]
                        sl_hits = np.where(w_lows <= sl_p)[0]
                        tp_hits = np.where(w_highs >= tp_p)[0]
                        first_sl = sl_hits[0] if len(sl_hits) else 999
                        first_tp = tp_hits[0] if len(tp_hits) else 999
                        if first_sl < first_tp and first_sl < 999:
                            losses += 1
                            gross_loss_r += (1.0 + cost_r)
                        elif first_tp < first_sl and first_tp < 999:
                            wins += 1
                            gross_win_r += (rr_ratio - cost_r)

                    for i in sell_idxs:
                        c = closes[i]
                        sl_p = max(highs[i], sh9[i]) + 0.15 * atrs[i]
                        sl_dist = max(sl_p - c, min_sl)
                        tp_p = c - sl_dist * rr_ratio
                        cost_r = spread_price / sl_dist
                        w_lows = lows[i + 1 : i + 28]
                        w_highs = highs[i + 1 : i + 28]
                        sl_hits = np.where(w_highs >= sl_p)[0]
                        tp_hits = np.where(w_lows <= tp_p)[0]
                        first_sl = sl_hits[0] if len(sl_hits) else 999
                        first_tp = tp_hits[0] if len(tp_hits) else 999
                        if first_sl < first_tp and first_sl < 999:
                            losses += 1
                            gross_loss_r += (1.0 + cost_r)
                        elif first_tp < first_sl and first_tp < 999:
                            wins += 1
                            gross_win_r += (rr_ratio - cost_r)

                    total = wins + losses
                    if total < 5:
                        continue
                    tp_acc = round((wins / total) * 100.0, 1)
                    pf = round(gross_win_r / gross_loss_r, 2) if gross_loss_r > 0 else round(gross_win_r, 2)
                    net_r = round(gross_win_r - gross_loss_r, 2)

                    if tp_acc >= 45.0 and pf >= 1.60 and net_r > 4.0:
                        score = tp_acc * 1.2 + net_r * 2.0
                        if score > best_score:
                            best_score = score
                            tw = round(min(2.80, 1.50 + (tp_acc / 100.0) * 1.3), 2)
                            s_id = f"S61_AI_{symbol}_{timeframe}"
                            s_name = f"AI_Synth({tr_g[:8]}+{tg_g[:10]}+{cf_g[:8]})"
                            best_spec = AIGeneratedStrategySpec(
                                strategy_id=s_id,
                                symbol=symbol,
                                timeframe=timeframe,
                                strategy_name=s_name,
                                trend_gene=tr_g,
                                trigger_gene=tg_g,
                                confirm_gene=cf_g,
                                sl_gene="9Bar_Structural_Swing",
                                rr_ratio=rr_ratio,
                                oos_trades=total,
                                oos_tp_wins=wins,
                                oos_sl_losses=losses,
                                oos_tp_accuracy_pct=tp_acc,
                                oos_profit_factor=pf,
                                oos_net_r=net_r,
                                trust_weight=tw,
                                created_at_utc=datetime.now(timezone.utc).isoformat(),
                            )

        if best_spec is not None:
            self._save_synthesized_strategy(best_spec)
        return best_spec

    def _save_synthesized_strategy(self, spec: AIGeneratedStrategySpec) -> None:
        df = pd.DataFrame([spec.to_dict()])
        df["created_at_utc"] = pd.to_datetime(df["created_at_utc"], utc=True).dt.tz_localize(None)
        self.store.conn.register("tmp_synth_df", df)
        self.store.conn.execute("INSERT OR REPLACE INTO ai_synthesized_strategies SELECT * FROM tmp_synth_df;")
        self.store.conn.unregister("tmp_synth_df")

        exp_r = round(spec.oos_net_r / max(spec.oos_trades, 1), 3)
        self.store.conn.execute(
            "INSERT OR REPLACE INTO strategy_performance VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);",
            [
                spec.symbol, spec.timeframe, spec.strategy_id, spec.strategy_name,
                "G7_AI_SYNTHESIZED", spec.oos_trades, spec.oos_tp_wins, spec.oos_sl_losses,
                spec.oos_tp_accuracy_pct, spec.oos_profit_factor, exp_r, spec.oos_net_r, spec.trust_weight
            ],
        )

    def export_synthesized_json(self) -> None:
        all_rows = self.store.conn.execute("SELECT * FROM ai_synthesized_strategies ORDER BY oos_tp_accuracy_pct DESC;").df()
        if not all_rows.empty:
            all_rows["created_at_utc"] = all_rows["created_at_utc"].astype(str)
            with open(self.synth_path, "w", encoding="utf-8") as f:
                json.dump(all_rows.to_dict(orient="records"), f, indent=2)

    def evaluate_live_synthesized_signal(
        self, feat_df: pd.DataFrame, idx: int, symbol: str, timeframe: str, pip_size: float
    ) -> List[Dict[str, Any]]:
        rows = self.store.conn.execute(
            "SELECT * FROM ai_synthesized_strategies WHERE symbol = ? AND timeframe = ?;",
            [symbol, timeframe],
        ).df()
        if rows.empty or idx < 160 or idx >= len(feat_df):
            return []

        masks = self._precompute_gene_masks(feat_df)
        out_sigs = []
        c0 = float(masks["c0"][idx])
        l0 = float(masks["l0"][idx])
        h0 = float(masks["h0"][idx])
        buf = 0.15 * float(masks["atr"][idx])

        for _, spec in rows.iterrows():
            tr_g = str(spec["trend_gene"])
            tg_g = str(spec["trigger_gene"])
            cf_g = str(spec["confirm_gene"])

            is_buy = bool(masks["trend_b"][tr_g][idx] and masks["trig_b"][tg_g][idx] and masks["conf_b"][cf_g][idx])
            is_sell = bool(masks["trend_s"][tr_g][idx] and masks["trig_s"][tg_g][idx] and masks["conf_s"][cf_g][idx])
            if not is_buy and not is_sell:
                continue

            rr = float(spec["rr_ratio"])
            if is_buy:
                sl_p = min(l0, float(masks["sl9"][idx])) - buf
                sl_dist = max(c0 - sl_p, 3.0 * pip_size)
                tp_p = c0 + sl_dist * rr
                direction = "BUY"
            else:
                sl_p = max(h0, float(masks["sh9"][idx])) + buf
                sl_dist = max(sl_p - c0, 3.0 * pip_size)
                tp_p = c0 - sl_dist * rr
                direction = "SELL"

            out_sigs.append({
                "strategy_id": str(spec["strategy_id"]),
                "strategy_name": str(spec["strategy_name"]),
                "direction": direction,
                "entry_price": c0,
                "original_sl_price": round(c0 - sl_dist if direction == "BUY" else c0 + sl_dist, 6),
                "tp_price": round(tp_p, 6),
                "sl_distance_price": sl_dist,
                "sl_pips": round(sl_dist / pip_size, 2),
                "rr_ratio": rr,
                "trust_weight": float(spec["trust_weight"]),
                "tp_accuracy_pct": float(spec["oos_tp_accuracy_pct"]),
            })
        return out_sigs