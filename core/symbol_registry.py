"""SymbolSpec registry (Phase 0-B).

One record per broker symbol, with everything sizing and cost code needs:
contract size, digits, point, pip size, tick size/value, volume limits, stops and
freeze level, swaps (incl. triple-swap day), margin and profit currency.

Broker suffixes (``EURUSDm``, ``EURUSD.raw``) resolve to the canonical pair.
Metals (XAUUSD: contract 100, pip 0.1) are classified as METAL and never treated
as an FX pair.
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, fields
from datetime import datetime, timezone
from typing import Dict, Iterable, Optional

from core.symbol_discovery import classify_symbol_name, compute_pip_size

REGISTRY_PATH = os.path.join("config", "symbol_registry.json")


@dataclass(frozen=True)
class SymbolSpec:
    broker_symbol: str
    canonical: str
    asset_class: str
    base_currency: str
    quote_currency: str
    profit_currency: str
    margin_currency: str
    digits: int
    point: float
    pip_size: float
    contract_size: float
    tick_size: float
    tick_value_at_snapshot: float   # account currency per tick per 1 lot, at snapshot time only
    volume_min: float
    volume_max: float
    volume_step: float
    stops_level_points: int
    freeze_level_points: int
    swap_long: float
    swap_short: float
    swap_mode: int                  # MT5 SYMBOL_SWAP_MODE_* (1 = points)
    swap_rollover3days: int         # weekday of triple swap (0=Sun .. 3=Wed)
    trade_calc_mode: int
    snapshot_utc: str

    @property
    def is_fx(self) -> bool:
        return self.asset_class.startswith("FOREX")

    def quote_value_per_price_unit(self) -> float:
        """Quote-currency P/L of 1 lot for a 1.0 price move (contract size)."""
        return self.contract_size

    def swap_quote_per_lot_per_night(self, direction: str) -> float:
        """Swap in quote currency for 1 lot per night (points mode only; other modes raise)."""
        if self.swap_mode != 1:
            raise NotImplementedError(f"swap_mode {self.swap_mode} not supported for {self.broker_symbol}")
        pts = self.swap_long if direction.upper() == "BUY" else self.swap_short
        return pts * self.point * self.contract_size


def spec_from_mt5_info(info, snapshot_utc: Optional[str] = None) -> SymbolSpec:
    canonical, a_cls, base_c, quote_c, _, _ = classify_symbol_name(
        info.name, getattr(info, "path", ""), getattr(info, "currency_base", ""),
        getattr(info, "currency_profit", ""),
    )
    point = float(info.point) if info.point > 0 else 10.0 ** (-int(info.digits))
    return SymbolSpec(
        broker_symbol=info.name, canonical=canonical, asset_class=a_cls,
        base_currency=base_c, quote_currency=quote_c,
        profit_currency=str(info.currency_profit), margin_currency=str(info.currency_margin),
        digits=int(info.digits), point=point, pip_size=compute_pip_size(int(info.digits), point, a_cls),
        contract_size=float(info.trade_contract_size), tick_size=float(info.trade_tick_size),
        tick_value_at_snapshot=float(info.trade_tick_value),
        volume_min=float(info.volume_min), volume_max=float(info.volume_max), volume_step=float(info.volume_step),
        stops_level_points=int(info.trade_stops_level), freeze_level_points=int(info.trade_freeze_level),
        swap_long=float(info.swap_long), swap_short=float(info.swap_short), swap_mode=int(info.swap_mode),
        swap_rollover3days=int(info.swap_rollover3days), trade_calc_mode=int(info.trade_calc_mode),
        snapshot_utc=snapshot_utc or datetime.now(timezone.utc).isoformat(),
    )


def snapshot_from_mt5(symbols: Iterable[str], terminal: Optional[str] = None,
                      path: str = REGISTRY_PATH) -> Dict[str, SymbolSpec]:
    """Read specs for ``symbols`` from a running MT5 terminal and save the registry (read-only on MT5)."""
    import MetaTrader5 as mt5

    ok = mt5.initialize(path=terminal) if terminal else mt5.initialize()
    if not ok:
        raise RuntimeError(f"MT5 initialize failed: {mt5.last_error()}")
    try:
        server = mt5.account_info().server
        now = datetime.now(timezone.utc).isoformat()
        reg: Dict[str, SymbolSpec] = {}
        for s in symbols:
            mt5.symbol_select(s, True)
            info = mt5.symbol_info(s)
            if info is not None:
                reg[s] = spec_from_mt5_info(info, now)
    finally:
        mt5.shutdown()
    save_registry(reg, path, server=server)
    return reg


def save_registry(reg: Dict[str, SymbolSpec], path: str = REGISTRY_PATH, server: str = "") -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    payload = {"server": server, "symbols": {k: asdict(v) for k, v in sorted(reg.items())}}
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    os.replace(tmp, path)


def load_registry(path: str = REGISTRY_PATH) -> Dict[str, SymbolSpec]:
    with open(path, "r", encoding="utf-8-sig") as f:
        raw = json.load(f)
    names = {f.name for f in fields(SymbolSpec)}
    return {k: SymbolSpec(**{n: v for n, v in rec.items() if n in names}) for k, rec in raw["symbols"].items()}


def resolve(reg: Dict[str, SymbolSpec], name: str) -> SymbolSpec:
    """Find a spec by broker symbol, or by canonical pair when the broker adds a suffix/prefix."""
    if name in reg:
        return reg[name]
    canon = classify_symbol_name(name)[0]
    hits = [s for s in reg.values() if s.canonical == canon]
    if len(hits) == 1:
        return hits[0]
    raise KeyError(f"Symbol '{name}' not in registry (canonical '{canon}', {len(hits)} matches)")
