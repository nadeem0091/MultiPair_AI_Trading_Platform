"""Aggregate MT5 deals into one trade per position (Phase 1.3, fixes audit L-12).

A position opened once and closed in parts (partial close, break-even exit) produces
several deals. Learning must see **one** trade with **one** net R, otherwise a 50%
partial counts as a separate "win" and a break-even exit with commission as a "loss".
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Dict, Iterable, List, Optional

DEAL_ENTRY_IN, DEAL_ENTRY_OUT, DEAL_ENTRY_INOUT, DEAL_ENTRY_OUT_BY = 0, 1, 2, 3
BE_BAND_R = 0.10   # |net R| below this is classed BREAKEVEN, not win/loss


@dataclass
class PositionTrade:
    position_id: int
    symbol: str
    magic: int
    direction: str
    volume: float
    entry_price: float
    initial_sl: Optional[float]
    open_time: int
    close_time: int
    net_profit: float           # profit + commission + swap + fee over all deals
    n_exit_deals: int
    initial_risk: Optional[float]
    net_r: Optional[float]
    outcome: str                # WIN | LOSS | BREAKEVEN | UNKNOWN_RISK


def aggregate_positions(deals: Iterable, initial_sl_by_position: Dict[int, float],
                        risk_fn: Callable[[str, str, float, float, float], Optional[float]]) -> List[PositionTrade]:
    """Group deals by ``position_id`` and return closed positions only.

    ``risk_fn(symbol, direction, volume, entry, sl)`` returns the money at risk at the
    initial SL (e.g. via ``mt5.order_calc_profit``), or None when it cannot be computed.
    """
    by_pos: Dict[int, list] = {}
    for d in deals:
        by_pos.setdefault(int(d.position_id), []).append(d)
    out: List[PositionTrade] = []
    for pid, ds in by_pos.items():
        ins = [d for d in ds if int(d.entry) == DEAL_ENTRY_IN]
        outs = [d for d in ds if int(d.entry) in (DEAL_ENTRY_OUT, DEAL_ENTRY_OUT_BY, DEAL_ENTRY_INOUT)]
        if not ins or not outs:
            continue                                     # still open, or history incomplete
        vol_in = sum(float(d.volume) for d in ins)
        vol_out = sum(float(d.volume) for d in outs)
        if vol_out + 1e-9 < vol_in:
            continue                                     # partially closed, still open
        first = min(ins, key=lambda d: int(d.time))
        direction = "BUY" if int(first.type) == 0 else "SELL"
        entry = sum(float(d.price) * float(d.volume) for d in ins) / vol_in
        net = sum(float(d.profit) + float(d.commission) + float(d.swap) + float(getattr(d, "fee", 0.0)) for d in ds)
        sl = initial_sl_by_position.get(pid)
        risk = risk_fn(str(first.symbol), direction, vol_in, entry, sl) if sl else None
        net_r = net / risk if risk and risk > 0 else None
        if net_r is None:
            outcome = "UNKNOWN_RISK"
        elif abs(net_r) < BE_BAND_R:
            outcome = "BREAKEVEN"
        else:
            outcome = "WIN" if net_r > 0 else "LOSS"
        out.append(PositionTrade(pid, str(first.symbol), int(first.magic), direction, vol_in, entry, sl,
                                 int(first.time), max(int(d.time) for d in outs), net, len(outs), risk, net_r, outcome))
    return sorted(out, key=lambda t: t.close_time)
