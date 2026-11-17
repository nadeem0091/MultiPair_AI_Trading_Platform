"""EA Guard: filter the trades of *your* EAs on any MT5 account, without the AI bridge EA.

One background process per account (``--profile <name> --guard``), attached directly to that
account's terminal with the MetaTrader5 Python API. Every 2 s it reads open positions. Each **new**
position of a source EA (``config/ea_filter.json``, keyed by magic) is evaluated once:

* kill switch of this account;
* high-impact news window for either currency;
* cross-EA "avoid" cell (symbol, session) when ``apply_insight_filter`` is on;
* the EA's own verdict from the EA analysis (``LOSING`` -> block) when ``block_losing_ea``;
* missing stop loss when ``close_without_sl``;
* risk to SL above the account policy's max risk per trade -> **reduce** the volume to fit;
* the account's circuit breaker (daily room used) -> block.

Modes per source EA: ``OFF`` | ``GUARD`` (close / reduce rejected trades here) | ``COPY`` (do not touch
the source; copy approved trades to ``copy_to`` account) | ``GUARD+COPY``. Copies are queued for the
target account's engine, which publishes them through that account's bridge.
Every decision goes to ``logs/ea_guard.jsonl``.
"""
from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("AI_Trading_Platform.EAGuard")

FILTER_FILE = os.path.join("config", "ea_filter.json")
SEEN_FILE = os.path.join("database", "ea_guard_seen.json")
LOG_FILE = os.path.join("logs", "ea_guard.jsonl")
MODES = ("OFF", "GUARD", "COPY", "GUARD+COPY")


def load_filter(path: str = FILTER_FILE) -> Dict[str, Any]:
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            d = json.load(f)
    except (OSError, ValueError):
        d = {}
    d.setdefault("sources", {})
    return d


def save_filter(d: Dict[str, Any], path: str = FILTER_FILE) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(d, f, indent=2)
    os.replace(path + ".tmp", path)


def active_sources(d: Dict[str, Any]) -> Dict[int, Dict[str, Any]]:
    return {int(m): s for m, s in d.get("sources", {}).items() if s.get("mode", "OFF") != "OFF"}


def source_defaults(name: str = "") -> Dict[str, Any]:
    return {"mode": "GUARD", "name": name, "copy_to": "default", "copy_risk_pct": 0.5,
            "close_without_sl": False, "block_losing_ea": True}


# ---------------------------------------------------------------- decisions (pure, unit-tested)

def evaluate(pos: Dict[str, Any], src: Dict[str, Any], ctx: Dict[str, Any]) -> Tuple[str, List[str], float]:
    """Returns (action, reasons, new_volume): action ALLOW | CLOSE | REDUCE."""
    reasons: List[str] = []
    if ctx.get("kill_switch"):
        reasons.append("KILL_SWITCH")
    if ctx.get("circuit") in ("STOP_NEW_ENTRIES", "FLATTEN"):
        reasons.append(f"CIRCUIT_{ctx['circuit']}")
    if ctx.get("news_reason"):
        reasons.append(ctx["news_reason"])
    if ctx.get("in_avoid_cell"):
        reasons.append("AVOID_CELL (every EA loses here)")
    if src.get("block_losing_ea", True) and ctx.get("ea_verdict") == "LOSING":
        reasons.append("EA_VERDICT_LOSING")
    if src.get("close_without_sl") and not pos.get("sl"):
        reasons.append("NO_STOP_LOSS")
    if reasons:
        return "CLOSE", reasons, 0.0
    risk_usd, equity, max_pct = ctx.get("risk_usd"), ctx.get("equity", 0.0), ctx.get("max_risk_pct")
    if risk_usd and equity > 0 and max_pct and risk_usd / equity * 100 > max_pct + 1e-9:
        step = ctx.get("volume_step", 0.01) or 0.01
        vmin = ctx.get("volume_min", 0.01)
        allowed = pos["volume"] * (equity * max_pct / 100) / risk_usd
        allowed = int(allowed / step + 1e-9) * step
        if allowed < vmin - 1e-12:
            return "CLOSE", [f"RISK {risk_usd / equity * 100:.2f}% > {max_pct}% and min lot too big"], 0.0
        return "REDUCE", [f"RISK {risk_usd / equity * 100:.2f}% > {max_pct}%"], round(allowed, 2)
    return "ALLOW", [], pos["volume"]


def copy_signal(pos: Dict[str, Any], src: Dict[str, Any], target_specs: List[Dict[str, Any]],
                target_balance: float) -> Optional[Dict[str, Any]]:
    """Publish kwargs for the target account, or None (no SL / symbol not on target / lot too small)."""
    from execution.lab_live import lot_size
    if not pos.get("sl"):
        return None
    key = pos["symbol"][:6].upper()
    spec = next((s for s in target_specs if s["broker_symbol"][:6].upper() == key), None)
    if spec is None:
        return None
    sl_d = abs(pos["price_open"] - pos["sl"])
    lots = lot_size(target_balance, float(src.get("copy_risk_pct", 0.5)), sl_d, spec)
    if lots <= 0:
        return None
    return {"symbol": spec["broker_symbol"], "direction": pos["direction"], "strategy_id": f"COPY{pos['magic']}",
            "magic_number": 968000 + int(pos["magic"]) % 1000, "entry_price": pos["price_open"],
            "stop_loss": pos["sl"], "take_profit": pos.get("tp") or 0.0, "lots": lots,
            "risk_percent": float(src.get("copy_risk_pct", 0.5)), "max_spread_pips": 3.5,
            "model_version": "ea-copy", "portfolio_risk_authorized": True,
            "decision_reason": f"COPY of {src.get('name') or pos['magic']} #{pos['ticket']}"}


# ---------------------------------------------------------------- MT5 side

def _close(mt5, p, volume: float, comment: str) -> Tuple[bool, str]:
    tick = mt5.symbol_info_tick(p.symbol)
    if tick is None:
        return False, "no tick"
    req = {"action": mt5.TRADE_ACTION_DEAL, "symbol": p.symbol, "volume": float(volume),
           "type": mt5.ORDER_TYPE_SELL if p.type == 0 else mt5.ORDER_TYPE_BUY, "position": int(p.ticket),
           "price": tick.bid if p.type == 0 else tick.ask, "deviation": 30, "magic": int(p.magic),
           "comment": comment[:31]}
    last = ""
    for filling in (mt5.ORDER_FILLING_FOK, mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_RETURN):
        r = mt5.order_send({**req, "type_filling": filling})
        if r is not None and r.retcode == mt5.TRADE_RETCODE_DONE:
            return True, "done"
        last = f"{getattr(r, 'retcode', None)} {getattr(r, 'comment', '')}"
    return False, last


def _log(rec: Dict[str, Any]) -> None:
    os.makedirs("logs", exist_ok=True)
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, default=str) + "\n")


def _ea_verdicts() -> Dict[Tuple[int, int], str]:
    from core.profiles import root_dir
    try:
        with open(os.path.join(root_dir(), "reports", "ea_analysis.json"), "r", encoding="utf-8-sig") as f:
            a = json.load(f)
        live = {(int(e["login"]), int(e["magic"])): e["all"].get("verdict", "") for e in a.get("eas", [])}
    except (OSError, ValueError, KeyError):
        live = {}
    try:                       # backtest verdict of an uploaded EA until its live trades decide
        from execution.ea_shadow_tester import backtest_verdicts
        for k, v in backtest_verdicts().items():
            if live.get(k) in (None, "", "NOT_ENOUGH_TRADES"):
                live[k] = v
    except Exception:  # noqa: BLE001
        pass
    return live


def _avoid_cells() -> List[Dict[str, Any]]:
    from core.ea_lab_config import EALabConfig
    from core.profiles import root_dir
    if not EALabConfig.load(os.path.join(root_dir(), "config", "ea_lab.json")).apply_insight_filter:
        return []
    from ai_engine.ea_analyzer import load_avoid_cells
    return load_avoid_cells(os.path.join(root_dir(), "reports", "ea_analysis.json"))


class Guard:
    def __init__(self, mt5) -> None:
        self.mt5 = mt5
        try:
            with open(SEEN_FILE, "r", encoding="utf-8") as f:
                self.seen = set(json.load(f))
        except (OSError, ValueError):
            self.seen = set()
        self.first = True
        self.ctx_cache: Dict[str, Any] = {}
        self.ctx_time = 0.0

    def _save_seen(self) -> None:
        os.makedirs("database", exist_ok=True)
        with open(SEEN_FILE, "w", encoding="utf-8") as f:
            json.dump(sorted(self.seen)[-5000:], f)

    def _account_ctx(self) -> Dict[str, Any]:
        """Slow-changing context, refreshed every 30 s."""
        if time.time() - self.ctx_time < 30:
            return self.ctx_cache
        from core.profiles import current_bridge_dir
        from execution import kill_switch
        from execution.autopilot import measured_server_offset
        from execution.live_sizer import account_risk_snapshot, build_state, choose_policy
        from risk_engine.position_sizer import circuit_breaker
        mt5 = self.mt5
        info = mt5.account_info()
        ticks = [getattr(mt5.symbol_info_tick(s), "time", 0) for s in ("EURUSD", "EURUSDm", "GBPUSD", "USDJPY")]
        offset = measured_server_offset([t for t in ticks if t], time.time()) or 0
        policy = choose_policy(info.server)
        data = {"account": {"server": info.server, "balance": info.balance, "equity": info.equity},
                "risk": account_risk_snapshot(mt5, offset)}
        self.ctx_cache = {"login": int(info.login), "equity": float(info.equity), "balance": float(info.balance),
                          "max_risk_pct": float(policy["internal"]["max_risk_per_trade_pct"]),
                          "circuit": circuit_breaker(build_state(data, policy), policy),
                          "kill_switch": bool(kill_switch.status(current_bridge_dir()).get("block_entries")),
                          "verdicts": _ea_verdicts(), "avoid": _avoid_cells()}
        self.ctx_time = time.time()
        return self.ctx_cache

    def step(self) -> int:
        mt5 = self.mt5
        sources = active_sources(load_filter())
        positions = mt5.positions_get() or []
        if self.first:                                      # never act on positions that existed before start
            self.seen.update(int(p.ticket) for p in positions)
            self.first = False
            self._save_seen()
            return 0
        acted, new = 0, 0
        for p in positions:
            t = int(p.ticket)
            if t in self.seen or int(p.magic) not in sources:
                continue
            self.seen.add(t)
            new += 1
            src = sources[int(p.magic)]
            acct = self._account_ctx()
            pos = {"ticket": t, "symbol": p.symbol, "magic": int(p.magic), "volume": float(p.volume),
                   "direction": "BUY" if p.type == 0 else "SELL", "price_open": float(p.price_open),
                   "sl": float(p.sl or 0.0), "tp": float(p.tp or 0.0)}
            ctx = dict(acct)
            from ai_engine.ea_analyzer import signal_in_avoid_cell
            from execution.news_filter import news_block_reason
            ctx["news_reason"] = news_block_reason(p.symbol)
            ctx["in_avoid_cell"] = signal_in_avoid_cell(p.symbol, datetime.now(timezone.utc).hour, acct["avoid"])
            ctx["ea_verdict"] = acct["verdicts"].get((acct["login"], int(p.magic)), "")
            if pos["sl"]:
                otype = mt5.ORDER_TYPE_BUY if p.type == 0 else mt5.ORDER_TYPE_SELL
                ctx["risk_usd"] = max(0.0, -(mt5.order_calc_profit(otype, p.symbol, p.volume, p.price_open, p.sl) or 0.0))
            si = mt5.symbol_info(p.symbol)
            ctx["volume_step"], ctx["volume_min"] = (si.volume_step, si.volume_min) if si else (0.01, 0.01)
            mode = src.get("mode", "OFF")
            action, reasons, new_vol = evaluate(pos, src, ctx)
            rec = {"utc": datetime.now(timezone.utc).isoformat(), "ticket": t, "magic": int(p.magic),
                   "ea": src.get("name", ""), "symbol": p.symbol, "direction": pos["direction"],
                   "volume": pos["volume"], "mode": mode, "decision": action, "reasons": reasons}
            if "GUARD" in mode and action == "CLOSE":
                rec["result"] = _close(mt5, p, p.volume, "GUARD " + (reasons[0] if reasons else ""))
                acted += 1
            elif "GUARD" in mode and action == "REDUCE" and new_vol < p.volume:
                rec["result"] = _close(mt5, p, round(p.volume - new_vol, 2), "GUARD risk")
                rec["new_volume"] = new_vol
                acted += 1
            if "COPY" in mode and action != "CLOSE":
                rec["copy"] = self._copy(pos, src)
            _log(rec)
        if new:
            self._save_seen()
        return acted

    def _copy(self, pos: Dict[str, Any], src: Dict[str, Any]) -> str:
        from core.profiles import profile_dir
        from execution.engine import queue_copy, read_json
        target = src.get("copy_to", "default")
        tdir = profile_dir(target)
        p2 = read_json(os.path.join(tdir, "reports", "phase2_broker_audit.json"))
        bal = float(p2.get("readiness", {}).get("account", {}).get("balance", 0.0))
        sig = copy_signal(pos, src, p2.get("eligible_forex_symbols", []), bal)
        if sig is None:
            return "SKIPPED (no SL, symbol not on target, or lot below minimum)"
        queue_copy(tdir, sig)
        return f"QUEUED to {target}: {sig['symbol']} {sig['direction']} {sig['lots']} lots"


def main(profile: str) -> int:
    """Guard process for the current profile (cwd = profile dir)."""
    import MetaTrader5 as mt5

    from core.profiles import configured_terminal_path
    from execution.engine import claim_pid
    os.makedirs("logs", exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(name)s | %(message)s",
                        handlers=[logging.FileHandler(os.path.join("logs", "ea_guard.log"), encoding="utf-8")])
    if not claim_pid(os.path.join("database", "ea_guard.pid")):
        return 2
    path = configured_terminal_path()
    guard = None
    while True:
        try:
            if not active_sources(load_filter()):
                time.sleep(5)
                continue
            if guard is None:
                ok = mt5.initialize(path=path) if path and path != "AUTO_DETECT" else mt5.initialize()
                if not ok:
                    logger.warning("cannot attach to %s: %s", path, mt5.last_error())
                    time.sleep(10)
                    continue
                guard = Guard(mt5)
            guard.step()
        except Exception:  # noqa: BLE001 - reconnect on any failure
            logger.exception("guard step failed; reconnecting")
            try:
                mt5.shutdown()
            except Exception:  # noqa: BLE001
                pass
            guard = None
            time.sleep(5)
        time.sleep(2)
