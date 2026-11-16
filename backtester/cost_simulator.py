from __future__ import annotations
from dataclasses import dataclass, asdict
from typing import Dict, Any


@dataclass
class TradeCostBreakdown:
    spread_pips: float
    slippage_pips: float
    total_cost_pips: float
    commission_usd: float
    spread_plus_slippage_usd: float
    total_cost_usd: float
    cost_in_r: float

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class TransactionCostSimulator:
    """
    Simulates realistic FTMO trading costs for backtesting and expected-value checks:
    - Historical or live broker spread (pips)
    - Volatility-adjusted execution slippage (pips)
    - Round-turn ECN commission ($3.50 per 1.00 standard lot default)
    """

    def __init__(
        self,
        commission_per_lot_usd: float = 3.50,
        base_slippage_pips: float = 0.15,
    ) -> None:
        self.commission_per_lot_usd = commission_per_lot_usd
        self.base_slippage_pips = base_slippage_pips

    def estimate_costs(
        self,
        lots: float,
        sl_pips: float,
        spread_pips: float,
        pip_value_per_lot_usd: float = 10.0,
        atr_volatility_ratio: float = 1.0,
    ) -> TradeCostBreakdown:
        slip_pips = round(self.base_slippage_pips * max(0.8, min(2.5, atr_volatility_ratio)), 3)
        total_pips = round(max(0.0, spread_pips) + slip_pips, 3)

        comm_usd = round(lots * self.commission_per_lot_usd, 2)
        spread_slip_usd = round(lots * total_pips * pip_value_per_lot_usd, 2)
        total_usd = round(comm_usd + spread_slip_usd, 2)

        full_sl_risk_usd = max(lots * max(sl_pips, 0.5) * pip_value_per_lot_usd, 1e-6)
        cost_r = round(total_usd / full_sl_risk_usd, 4)

        return TradeCostBreakdown(
            spread_pips=round(spread_pips, 2),
            slippage_pips=slip_pips,
            total_cost_pips=total_pips,
            commission_usd=comm_usd,
            spread_plus_slippage_usd=spread_slip_usd,
            total_cost_usd=total_usd,
            cost_in_r=cost_r,
        )