"""Live position sizing with the Phase 3 sizer (fixes audit R-1..R-3 on the live path).

R-1 stale balance -> equity/balance come from the MT5 refresh of this cycle.
R-2 loss % never passed -> today's loss is measured from the Prague-midnight balance (closed deals
    of today) and the official + internal floors are enforced with drawdown deleveraging.
R-3 open positions ignored -> the real open risk of every position on the account (to its SL,
    from ``order_calc_profit``) counts against ``max_open_risk_pct``, and accumulates within a cycle.

Policy: ``config/settings.json -> environment.account_policy`` (a file in config/account_policies),
else FTMO servers -> ``ftmo_2step_challenge``, other brokers -> ``retail_small``.
Circuit breaker: STOP_NEW_ENTRIES skips the cycle, FLATTEN engages the kill switch with flatten.
"""
from __future__ import annotations

import json
import logging
import os
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from risk_engine.position_sizer import AccountState, circuit_breaker, load_policy, size_position

logger = logging.getLogger("AI_Trading_Platform.LiveSizer")


def prague_midnight_utc(now_utc: datetime) -> datetime:
    local = now_utc.astimezone(ZoneInfo("Europe/Prague"))
    return local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)


def account_risk_snapshot(mt5, server_offset_sec: int, now_utc: Optional[datetime] = None) -> Dict[str, Any]:
    """While connected: today's closed P/L (since 00:00 Prague) and the open risk of every position."""
    now_utc = now_utc or datetime.now(timezone.utc)
    start_srv = prague_midnight_utc(now_utc) + timedelta(seconds=server_offset_sec)
    deals = mt5.history_deals_get(start_srv.replace(tzinfo=None), (now_utc + timedelta(days=1)).replace(tzinfo=None)) or []
    closed = sum(d.profit + d.swap + d.commission + getattr(d, "fee", 0.0) for d in deals
                 if d.type in (0, 1) and d.entry in (1, 2, 3))
    open_risk, n_all, n_ai, unknown = 0.0, 0, 0, 0
    for p in mt5.positions_get() or []:
        n_all += 1
        n_ai += int(960000 <= int(p.magic) <= 969999)
        if p.sl and p.sl > 0:
            otype = mt5.ORDER_TYPE_BUY if p.type == 0 else mt5.ORDER_TYPE_SELL
            pnl = mt5.order_calc_profit(otype, p.symbol, p.volume, p.price_open, p.sl)
            open_risk += max(0.0, -(pnl or 0.0))
        else:
            unknown += 1
    return {"closed_pnl_today": float(closed), "open_risk_usd": float(open_risk), "open_positions_all": n_all,
            "open_positions_ai": n_ai, "positions_without_sl": unknown}


def choose_policy(server: str) -> Dict[str, Any]:
    name = None
    try:
        with open(os.path.join("config", "settings.json"), "r", encoding="utf-8-sig") as f:
            name = json.load(f).get("environment", {}).get("account_policy")
    except (OSError, ValueError):
        pass
    name = name or ("ftmo_2step_challenge" if str(server).upper().startswith("FTMO") else "retail_small")
    pol = load_policy(name)
    pol["_name"] = name
    return pol


def build_state(data: Dict[str, Any], policy: Dict[str, Any]) -> AccountState:
    acc, risk = data["account"], data["risk"]
    init = policy.get("initial_capital_usd") or acc["balance"]
    # A position without SL has unknown risk: count it at the policy's max risk per trade
    unknown = risk["positions_without_sl"] * acc["equity"] * policy["internal"]["max_risk_per_trade_pct"] / 100
    return AccountState(equity=float(acc["equity"]), balance=float(acc["balance"]),
                        day_start_balance=float(acc["balance"]) - risk["closed_pnl_today"],
                        initial_capital=float(init), open_risk_usd=risk["open_risk_usd"] + unknown,
                        open_positions=int(risk["open_positions_ai"]))


def _spec(symbol: str) -> Optional[Dict[str, Any]]:
    try:
        with open(os.path.join("reports", "phase2_broker_audit.json"), "r", encoding="utf-8-sig") as f:
            for s in json.load(f).get("eligible_forex_symbols", []):
                if s["broker_symbol"] == symbol:
                    return s
    except (OSError, ValueError):
        pass
    return None


def size_signals(sigs: List[Dict[str, Any]], data: Dict[str, Any],
                 p_wins: Optional[List[Optional[float]]] = None) -> Tuple[List[Dict[str, Any]], List[str], str]:
    """Resize publish kwargs with the policy. Returns (approved kwargs, rejection notes, circuit state)."""
    policy = choose_policy(data["account"].get("server", ""))
    st = build_state(data, policy)
    cb = circuit_breaker(st, policy)
    if cb != "OK":
        return [], [f"circuit breaker {cb}"], cb
    out, notes = [], []
    for i, sig in enumerate(sigs):
        spec = _spec(sig["symbol"])
        if spec is None:
            notes.append(f"{sig['symbol']}: no symbol spec")
            continue
        sl_d = abs(float(sig["entry_price"]) - float(sig["stop_loss"]))
        tp_d = abs(float(sig["take_profit"]) - float(sig["entry_price"]))
        per_price = float(spec["tick_value"]) / float(spec["tick_size"])      # USD per 1.0 price move per lot
        pw = p_wins[i] if p_wins else None
        dec = size_position(st, policy, sl_d, per_price, 1.0, float(spec["volume_min"]), float(spec["volume_max"]),
                            float(spec["volume_step"]), p_win=pw, payoff_ratio=(tp_d / sl_d) if sl_d > 0 and pw else None)
        if not dec.approved:
            notes.append(f"{sig['symbol']}: {dec.reason}")
            continue
        out.append({**sig, "lots": float(dec.lots), "risk_percent": round(dec.risk_pct_of_equity, 4)})
        st = replace(st, open_risk_usd=st.open_risk_usd + dec.risk_usd, open_positions=st.open_positions + 1)
    return out, notes, cb
