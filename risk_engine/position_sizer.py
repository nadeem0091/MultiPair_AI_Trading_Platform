"""Floor-aware position sizing (Phase 3.2) and account policies (Phase 3.3).

Size from **actual equity** and the **remaining distance to the nearest floor**
(internal and official, tracked independently), never from starting balance:

    risk_usd = equity * risk_pct * vol/regime/confidence multipliers
               capped by: policy max, a fraction of the remaining daily room,
               a fractional-Kelly ceiling, and drawdown deleveraging.

Lots are rounded **down** to ``volume_step``. If ``volume_min`` already exceeds the
allowed risk the trade is **rejected**; the stop is never tightened to fit.
"""
from __future__ import annotations

import math
import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

POLICY_DIR = os.path.join("config", "account_policies")


def load_policy(name: str, directory: str = POLICY_DIR) -> Dict[str, Any]:
    """Load ``<name>.yaml``, merging the file named in ``inherits`` (one level)."""
    import yaml

    with open(os.path.join(directory, f"{name}.yaml"), "r", encoding="utf-8-sig") as f:
        pol = yaml.safe_load(f)
    parent = pol.get("inherits")
    if parent:
        with open(os.path.join(directory, parent), "r", encoding="utf-8-sig") as f:
            base = yaml.safe_load(f)
        pol = {**base, **pol}
    return pol


@dataclass(frozen=True)
class AccountState:
    equity: float
    balance: float
    day_start_balance: float      # balance at the policy's daily reset (00:00 Europe/Prague for FTMO)
    initial_capital: float
    open_risk_usd: float = 0.0
    open_positions: int = 0


@dataclass(frozen=True)
class Floors:
    official_daily: Optional[float]
    official_overall: Optional[float]
    internal_daily: float
    internal_overall: float

    @property
    def nearest(self) -> float:
        vals = [v for v in (self.official_daily, self.official_overall, self.internal_daily, self.internal_overall) if v is not None]
        return max(vals)


def compute_floors(st: AccountState, policy: Dict[str, Any]) -> Floors:
    off = policy.get("official") or {}
    it = policy["internal"]
    init = st.initial_capital
    od = st.day_start_balance - init * off["daily_loss_pct_of_initial"] / 100 if off else None
    oo = init * (1 - off["max_loss_pct_of_initial"] / 100) if off else None
    return Floors(od, oo, st.day_start_balance - init * it["daily_loss_stop_pct"] / 100,
                  init * (1 - it["overall_loss_stop_pct"] / 100))


@dataclass
class SizingDecision:
    approved: bool
    lots: float
    risk_usd: float
    risk_pct_of_equity: float
    reason: str
    details: Dict[str, float] = field(default_factory=dict)
    multipliers: Dict[str, float] = field(default_factory=dict)


def size_position(st: AccountState, policy: Dict[str, Any], sl_distance_price: float, contract_size: float,
                  quote_to_usd: float, volume_min: float, volume_max: float, volume_step: float,
                  regime_mult: float = 1.0, confidence_mult: float = 1.0, vol_mult: float = 1.0,
                  p_win: Optional[float] = None, payoff_ratio: Optional[float] = None) -> SizingDecision:
    it = policy["internal"]
    fl = compute_floors(st, policy)
    details: Dict[str, float] = {"nearest_floor": fl.nearest, "internal_daily_floor": fl.internal_daily,
                                 "internal_overall_floor": fl.internal_overall}
    if fl.official_daily is not None:
        details.update(official_daily_floor=fl.official_daily, official_overall_floor=fl.official_overall)

    def reject(reason: str) -> SizingDecision:
        return SizingDecision(False, 0.0, 0.0, 0.0, reason, details, {})

    if sl_distance_price <= 0 or contract_size <= 0 or quote_to_usd <= 0 or volume_step <= 0:
        return reject("INVALID_INPUT")
    room = st.equity - fl.nearest
    details["room_to_nearest_floor"] = room
    if room <= 0:
        return reject("AT_OR_BELOW_FLOOR")
    if st.open_positions >= int(it["max_positions"]):
        return reject("MAX_POSITIONS")

    # Drawdown deleveraging: share of the internal allowance already used (daily and overall)
    daily_allow = st.initial_capital * it["daily_loss_stop_pct"] / 100
    overall_allow = st.initial_capital * it["overall_loss_stop_pct"] / 100
    used_daily = max(0.0, st.day_start_balance - st.equity) / daily_allow
    used_overall = max(0.0, st.initial_capital - st.equity) / overall_allow
    used = max(used_daily, used_overall)
    details.update(dd_used_daily=used_daily, dd_used_overall=used_overall)
    if used > it["halt_at_dd_used"]:
        return reject(f"DRAWDOWN_HALT ({used:.0%} of allowance used)")
    dd_mult = 0.5 if used > it["deleverage_at_dd_used"] else 1.0

    mults = {"regime": regime_mult, "confidence": confidence_mult, "volatility": vol_mult, "drawdown": dd_mult}
    risk_pct = it["risk_per_trade_pct"] * regime_mult * confidence_mult * vol_mult * dd_mult
    risk_pct = min(risk_pct, it["max_risk_per_trade_pct"])
    if p_win is not None and payoff_ratio and payoff_ratio > 0:
        kelly = (p_win * payoff_ratio - (1 - p_win)) / payoff_ratio
        ceiling = max(0.0, kelly) * it["kelly_fraction_ceiling"] * 100
        details["kelly_ceiling_pct"] = ceiling
        if ceiling <= 0:
            return reject("NEGATIVE_KELLY (no edge)")
        risk_pct = min(risk_pct, ceiling)
    risk_usd = st.equity * risk_pct / 100
    daily_room = st.equity - max(fl.internal_daily, fl.official_daily or -math.inf)
    risk_usd = min(risk_usd, daily_room * it["max_risk_fraction_of_daily_room"])
    if it.get("max_cash_risk_per_trade_usd"):
        risk_usd = min(risk_usd, float(it["max_cash_risk_per_trade_usd"]))
    open_cap = st.equity * it["max_open_risk_pct"] / 100 - st.open_risk_usd
    risk_usd = min(risk_usd, open_cap)
    details["risk_budget_usd"] = risk_usd
    if risk_usd <= 0:
        return reject("NO_RISK_BUDGET (open risk cap or daily room)")

    loss_per_lot = sl_distance_price * contract_size * quote_to_usd
    raw = risk_usd / loss_per_lot
    lots = math.floor(raw / volume_step + 1e-9) * volume_step
    lots = round(min(lots, volume_max), 8)
    if lots < volume_min - 1e-12:
        min_risk = volume_min * loss_per_lot
        return reject(f"MIN_LOT_EXCEEDS_RISK (min lot risks {min_risk:.2f} USD > budget {risk_usd:.2f} USD)")
    actual = lots * loss_per_lot
    return SizingDecision(True, lots, actual, actual / st.equity * 100, "APPROVED", details, mults)


def circuit_breaker(st: AccountState, policy: Dict[str, Any]) -> str:
    """'OK' | 'STOP_NEW_ENTRIES' | 'FLATTEN' from the share of today's internal room already lost."""
    it = policy["internal"]
    allow = st.initial_capital * it["daily_loss_stop_pct"] / 100
    used = max(0.0, st.day_start_balance - st.equity) / allow
    if used >= it["circuit_breaker_flatten_pct_of_daily_room"]:
        return "FLATTEN"
    if used >= it["circuit_breaker_stop_entries_pct_of_daily_room"]:
        return "STOP_NEW_ENTRIES"
    return "OK"


def list_policies(directory: str = POLICY_DIR) -> List[str]:
    return sorted(f[:-5] for f in os.listdir(directory) if f.endswith(".yaml") and not f.startswith("_"))
