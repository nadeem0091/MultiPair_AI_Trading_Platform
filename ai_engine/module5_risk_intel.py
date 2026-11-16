from __future__ import annotations
import math
from dataclasses import dataclass, asdict
from typing import Dict, List, Any, Tuple


@dataclass
class PortfolioRiskAuthorization:
    symbol: str
    timeframe: str
    direction: str
    authorized: bool
    rejection_reason: str
    calculated_lots: float
    risk_usd: float
    risk_pct_of_capital: float
    base_currency: str
    quote_currency: str
    post_trade_ccy_exposure_pct: Dict[str, float]
    post_trade_aggregate_risk_pct: float
    account_tier: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class RiskIntelligenceEngine:
    """
    AI MODULE 5: UNIVERSAL BROKER (EXNESS / FTMO / IC MARKETS) & SMALL ACCOUNT AUTO-SCALER
    Automatically adapts risk, lot sizing, and SL-width tolerances for:
      - MICRO_ACCOUNT ($100 - $499): Allows 0.01 micro-lots safely, caps SL distance so 0.01 lot
        never exceeds 2.5% risk, limits max concurrent trades to 2-3.
      - SMALL_ACCOUNT ($500 - $2,499): Caps per-trade risk at ~1.0%, max concurrent trades 3-4.
      - STANDARD_PROP_ACCOUNT ($2,500 - $200,000+): Strict FTMO 0.50% risk, 1.50% currency cap, 5 positions.
    """

    def __init__(self, ftmo_rules: Dict[str, Any]) -> None:
        self.ftmo_rules = ftmo_rules
        self.hard_limits = ftmo_rules.get("internal_hard_safety_limits", {})
        self.base_risk_per_trade_pct = float(self.hard_limits.get("max_risk_per_trade_pct", 0.50))
        self.base_agg_open_risk_pct = float(self.hard_limits.get("max_aggregate_open_risk_pct", 2.50))
        self.base_ccy_exposure_pct = float(self.hard_limits.get("max_single_currency_exposure_pct", 1.50))
        self.base_max_concurrent = int(self.hard_limits.get("max_concurrent_positions", 5))
        self.max_per_symbol = int(self.hard_limits.get("max_positions_per_symbol", 1))

        self.reset_portfolio_state()

    def reset_portfolio_state(self) -> None:
        self.currency_exposure_pct: Dict[str, float] = {}
        self.symbol_open_counts: Dict[str, int] = {}
        self.total_open_risk_pct: float = 0.0
        self.total_open_positions: int = 0

    def get_adaptive_tier_limits(self, capital_usd: float) -> Dict[str, Any]:
        """Dynamically scales limits for $100, $500, $1,000 (Exness/Retail) vs $10k/$100k (FTMO)."""
        if capital_usd < 300.0:
            # $100 - $299 Micro Account: 0.01 lot is the minimum possible broker order
            return {
                "tier": "MICRO_100_ACCOUNT",
                "risk_per_trade_pct": max(self.base_risk_per_trade_pct, 1.50),
                "max_single_trade_risk_pct": 3.00,  # Rejects wide SLs where 0.01 lot would risk > $3 on $100
                "max_agg_risk_pct": 6.00,
                "max_ccy_exp_pct": 4.50,
                "max_concurrent": 2,
            }
        if capital_usd < 1200.0:
            # $500 - $1,000 Small Account
            return {
                "tier": "SMALL_500_1000_ACCOUNT",
                "risk_per_trade_pct": max(self.base_risk_per_trade_pct, 0.80),
                "max_single_trade_risk_pct": 1.60,
                "max_agg_risk_pct": 4.00,
                "max_ccy_exp_pct": 2.50,
                "max_concurrent": 3,
            }
        return {
            "tier": "STANDARD_FTMO_PROP_ACCOUNT",
            "risk_per_trade_pct": self.base_risk_per_trade_pct,
            "max_single_trade_risk_pct": self.base_risk_per_trade_pct * 1.35,
            "max_agg_risk_pct": self.base_agg_open_risk_pct,
            "max_ccy_exp_pct": self.base_ccy_exposure_pct,
            "max_concurrent": self.base_max_concurrent,
        }

    @staticmethod
    def _extract_currencies(symbol: str, spec: Dict[str, Any]) -> Tuple[str, str]:
        base_c = str(spec.get("base_currency", "")).upper()
        quote_c = str(spec.get("quote_currency", "")).upper()
        if len(base_c) == 3 and len(quote_c) == 3:
            return base_c, quote_c
        canon = str(spec.get("canonical_pair", symbol)).upper()
        if len(canon) >= 6:
            return canon[:3], canon[3:6]
        return "UNK", "USD"

    def calculate_lots_for_original_sl(
        self,
        capital_usd: float,
        risk_pct: float,
        sl_distance_price: float,
        spec: Dict[str, Any],
    ) -> Tuple[float, float]:
        tick_size = float(spec.get("tick_size", 0.0))
        tick_value = float(spec.get("tick_value", 0.0))
        vol_min = float(spec.get("volume_min", 0.01))
        vol_max = float(spec.get("volume_max", 100.0))
        vol_step = float(spec.get("volume_step", 0.01))

        if sl_distance_price <= 0 or tick_size <= 0 or tick_value <= 0 or vol_step <= 0:
            return 0.0, 0.0

        loss_per_1lot = (sl_distance_price / tick_size) * tick_value
        if loss_per_1lot <= 0:
            return 0.0, 0.0

        desired_risk_usd = capital_usd * (risk_pct / 100.0)
        raw_lots = desired_risk_usd / loss_per_1lot
        stepped_lots = math.floor((raw_lots / vol_step) + 1e-9) * vol_step

        if stepped_lots < vol_min - 1e-9:
            stepped_lots = vol_min

        final_lots = min(vol_max, round(stepped_lots, 2))
        actual_risk_usd = round(final_lots * loss_per_1lot, 2)
        return final_lots, actual_risk_usd

    def evaluate_and_authorize(
        self,
        symbol: str,
        timeframe: str,
        direction: str,
        sl_distance_price: float,
        spec: Dict[str, Any],
        capital_usd: float,
        current_daily_loss_pct: float = 0.0,
        current_overall_loss_pct: float = 0.0,
    ) -> PortfolioRiskAuthorization:
        base_c, quote_c = self._extract_currencies(symbol, spec)
        tier_cfg = self.get_adaptive_tier_limits(capital_usd)
        tier_name = tier_cfg["tier"]

        if current_daily_loss_pct >= float(self.hard_limits.get("internal_daily_loss_stop_pct", 3.8)):
            return PortfolioRiskAuthorization(
                symbol, timeframe, direction, False, "DAILY_LOSS_BUFFER_REACHED",
                0.0, 0.0, 0.0, base_c, quote_c, dict(self.currency_exposure_pct), self.total_open_risk_pct, tier_name
            )
        if current_overall_loss_pct >= float(self.hard_limits.get("internal_overall_loss_stop_pct", 8.0)):
            return PortfolioRiskAuthorization(
                symbol, timeframe, direction, False, "MAX_LOSS_BUFFER_REACHED",
                0.0, 0.0, 0.0, base_c, quote_c, dict(self.currency_exposure_pct), self.total_open_risk_pct, tier_name
            )

        max_conc = int(tier_cfg["max_concurrent"])
        if self.total_open_positions >= max_conc:
            return PortfolioRiskAuthorization(
                symbol, timeframe, direction, False, f"MAX_CONCURRENT_POSITIONS_REACHED ({max_conc} for {tier_name})",
                0.0, 0.0, 0.0, base_c, quote_c, dict(self.currency_exposure_pct), self.total_open_risk_pct, tier_name
            )
        if self.symbol_open_counts.get(symbol, 0) >= self.max_per_symbol:
            return PortfolioRiskAuthorization(
                symbol, timeframe, direction, False, f"MAX_POSITIONS_ON_{symbol}_REACHED",
                0.0, 0.0, 0.0, base_c, quote_c, dict(self.currency_exposure_pct), self.total_open_risk_pct, tier_name
            )

        lots, risk_usd = self.calculate_lots_for_original_sl(
            capital_usd, float(tier_cfg["risk_per_trade_pct"]), sl_distance_price, spec
        )
        actual_risk_pct = round((risk_usd / max(capital_usd, 1.0)) * 100.0, 3)

        # Small account safety guard: If even 0.01 minimum lot risks too much because the SL is huge, skip it!
        if actual_risk_pct > float(tier_cfg["max_single_trade_risk_pct"]) + 1e-6:
            return PortfolioRiskAuthorization(
                symbol, timeframe, direction, False,
                f"SL_TOO_WIDE_FOR_SMALL_ACCOUNT (0.01 lot risks {actual_risk_pct:.2f}% > {tier_cfg['max_single_trade_risk_pct']:.2f}%)",
                0.0, 0.0, 0.0, base_c, quote_c, dict(self.currency_exposure_pct), self.total_open_risk_pct, tier_name
            )

        max_agg = float(tier_cfg["max_agg_risk_pct"])
        if self.total_open_risk_pct + actual_risk_pct > max_agg + 1e-6:
            return PortfolioRiskAuthorization(
                symbol, timeframe, direction, False,
                f"AGGREGATE_PORTFOLIO_RISK_CAP ({self.total_open_risk_pct + actual_risk_pct:.2f}% > {max_agg:.2f}%)",
                0.0, 0.0, 0.0, base_c, quote_c, dict(self.currency_exposure_pct), self.total_open_risk_pct, tier_name
            )

        sign = 1.0 if direction == "BUY" else -1.0
        new_base_exp = round(self.currency_exposure_pct.get(base_c, 0.0) + sign * actual_risk_pct, 3)
        new_quote_exp = round(self.currency_exposure_pct.get(quote_c, 0.0) - sign * actual_risk_pct, 3)
        max_ccy = float(tier_cfg["max_ccy_exp_pct"])

        if abs(new_base_exp) > max_ccy + 1e-6:
            return PortfolioRiskAuthorization(
                symbol, timeframe, direction, False,
                f"CORRELATED_{base_c}_EXPOSURE_CAP ({new_base_exp:+.2f}% exceeds +/-{max_ccy:.2f}%)",
                0.0, 0.0, 0.0, base_c, quote_c, dict(self.currency_exposure_pct), self.total_open_risk_pct, tier_name
            )
        if abs(new_quote_exp) > max_ccy + 1e-6:
            return PortfolioRiskAuthorization(
                symbol, timeframe, direction, False,
                f"CORRELATED_{quote_c}_EXPOSURE_CAP ({new_quote_exp:+.2f}% exceeds +/-{max_ccy:.2f}%)",
                0.0, 0.0, 0.0, base_c, quote_c, dict(self.currency_exposure_pct), self.total_open_risk_pct, tier_name
            )

        self.currency_exposure_pct[base_c] = new_base_exp
        self.currency_exposure_pct[quote_c] = new_quote_exp
        self.symbol_open_counts[symbol] = self.symbol_open_counts.get(symbol, 0) + 1
        self.total_open_risk_pct = round(self.total_open_risk_pct + actual_risk_pct, 3)
        self.total_open_positions += 1

        return PortfolioRiskAuthorization(
            symbol=symbol,
            timeframe=timeframe,
            direction=direction,
            authorized=True,
            rejection_reason="AUTHORIZED",
            calculated_lots=lots,
            risk_usd=risk_usd,
            risk_pct_of_capital=actual_risk_pct,
            base_currency=base_c,
            quote_currency=quote_c,
            post_trade_ccy_exposure_pct=dict(self.currency_exposure_pct),
            post_trade_aggregate_risk_pct=self.total_open_risk_pct,
            account_tier=tier_name,
        )