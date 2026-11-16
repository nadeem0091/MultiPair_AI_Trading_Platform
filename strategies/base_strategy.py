from __future__ import annotations
from dataclasses import dataclass, asdict
from typing import List, Dict, Any


@dataclass
class StrategySignal:
    strategy_id: str
    strategy_num: int
    strategy_name: str
    concept_group: str
    magic_number: int
    symbol: str
    timeframe: str
    direction: str  # "BUY" or "SELL"
    entry_price: float
    original_sl_price: float
    tp_price: float
    sl_distance_price: float
    sl_pips: float
    rr_ratio: float
    trust_weight: float
    structural_sl_type: str
    timestamp_utc: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ConsensusDecision:
    symbol: str
    asset_class: str
    timeframe: str
    final_action: str  # "BUY", "SELL", "HOLD_CONFLICT", "NO_SIGNAL"
    buy_votes: int
    sell_votes: int
    weighted_buy_score: float
    weighted_sell_score: float
    conflict_detected: bool
    lead_strategy_id: str
    lead_strategy_name: str
    lead_magic_number: int
    entry_price: float
    original_sl_price: float
    tp_price: float
    sl_pips: float
    rr_ratio: float
    opportunity_rank_score: float
    voting_strategies: List[str]
    decision_reason: str
    timestamp_utc: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)