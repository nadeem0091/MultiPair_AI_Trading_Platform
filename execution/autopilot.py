"""Autopilot: refresh data -> AI scan -> publish authorized signals, once per closed M15 candle.

Replaces the two manual GUI clicks ("Run Live AI Scan Now" + "Publish Authorized Signals").
Every cycle:

1. **Guards**: kill switch, market open (fresh ticks), EA heartbeat fresh, EA floor guard empty.
2. **Refresh**: account snapshot -> ``reports/phase2_broker_audit.json``, then the latest
   **closed** M15/H1/H4 bars for every eligible symbol -> DuckDB. Before this module the scan
   re-used whatever bars were last collected; on 2026-11-17 signals were built from bars ~19 h old.
3. **Scan**: ``run_phase5_ai_engine.main()`` (unchanged AI pipeline).
4. **Publish**: AUTHORIZED opportunities whose signal bar is the most recent closed bar
   (``signal_is_fresh``). At most ``max_signals_per_cycle``.

The EA still enforces its own limits (spread, 1 per symbol, 5 concurrent, loss floors).
The execution mode (SHADOW / LIMITED) is whatever the GUI has set; the autopilot never changes it.
Every cycle is logged to ``logs/autopilot.jsonl``.
"""
from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

import pandas as pd

from core.mt5_session import MT5_LOCK
from execution import kill_switch

logger = logging.getLogger("AI_Trading_Platform.Autopilot")

STATE_FILE = os.path.join("config", "autopilot.json")
LOG_FILE = os.path.join("logs", "autopilot.jsonl")
P2_REPORT = os.path.join("reports", "phase2_broker_audit.json")
P5_REPORT = os.path.join("reports", "phase5_ai_intelligence_report.json")
TF_SEC = {"M15": 900, "H1": 3600, "H4": 14400}
REFRESH_TFS = ("M15", "H1", "H4")
CYCLE_SEC = 900                      # one cycle per closed M15 candle
CYCLE_DELAY_SEC = 20                 # wait this long after the candle close (broker bar finalisation)
EA_HEARTBEAT_MAX_AGE_SEC = 60
TICK_MAX_AGE_SEC = 600               # newest tick older than this -> market closed / feed down


@dataclass
class AutopilotState:
    enabled: bool = False
    execution_mode: str = "SHADOW_VALIDATION_ONLY"
    max_signals_per_cycle: int = 3
    max_trades_per_day: int = 0          # your limit for this account; 0 = no limit (execution/trade_limit.py)

    @classmethod
    def load(cls, path: str = STATE_FILE) -> "AutopilotState":
        try:
            with open(path, "r", encoding="utf-8-sig") as f:
                raw = json.load(f)
            return cls(**{k: raw[k] for k in ("enabled", "execution_mode", "max_signals_per_cycle",
                                                "max_trades_per_day") if k in raw})
        except (OSError, ValueError, TypeError):
            return cls()

    def save(self, path: str = STATE_FILE) -> None:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(asdict(self), f, indent=2)
        os.replace(tmp, path)


@dataclass
class CycleResult:
    started_utc: str
    status: str = "STARTED"          # SKIPPED / OK / ERROR
    reason: str = ""
    server_offset_sec: Optional[int] = None
    bars_refreshed: int = 0
    authorized: int = 0
    published: int = 0
    rejected_stale: int = 0
    skipped_insight: int = 0
    published_lab: int = 0
    notes: List[str] = field(default_factory=list)     # sizer / news / circuit-breaker reasons
    published_ids: List[str] = field(default_factory=list)
    duration_sec: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------- pure helpers (unit-tested)

def next_cycle_epoch(now_epoch: float, period: int = CYCLE_SEC, delay: int = CYCLE_DELAY_SEC) -> int:
    """First ``boundary + delay`` strictly after ``now``. M15/H1 boundaries align in UTC and server time."""
    base = int(now_epoch) - int(now_epoch) % period
    t = base + delay
    return t if t > now_epoch else t + period


def cycle_due(now_epoch: float, last_cycle_boundary: Optional[int], period: int = CYCLE_SEC,
              delay: int = CYCLE_DELAY_SEC) -> Optional[int]:
    """Return the candle boundary to process if a cycle is due now, else None (exactly once per boundary)."""
    boundary = int(now_epoch) - int(now_epoch) % period
    if now_epoch < boundary + delay or boundary == last_cycle_boundary:
        return None
    return boundary


def measured_server_offset(tick_server_epochs: List[int], utc_now: float) -> Optional[int]:
    """Broker server-time offset from the freshest tick, rounded to 30 min (works for any broker)."""
    fresh = [t for t in tick_server_epochs if t > 0]
    if not fresh:
        return None
    raw = max(fresh) - utc_now
    return int(round(raw / 1800.0) * 1800)


def signal_is_fresh(bar_open_server: str | pd.Timestamp, timeframe: str, server_now_epoch: float,
                    grace_sec: int = 120) -> bool:
    """True if the signal's bar is the most recently *closed* bar of its timeframe.

    ``bar_open_server`` is the bar label stored by the live collector (broker server time).
    The bar closes at open + tf; the next bar closes at open + 2*tf. Fresh means we are past
    the close but not yet past the following close (+ a small grace for scan time).
    """
    tf = TF_SEC.get(str(timeframe).upper())
    if tf is None:
        return False
    try:
        ts = pd.Timestamp(bar_open_server)
    except (ValueError, TypeError):
        return False
    if ts.tzinfo is None:
        ts = ts.tz_localize("UTC")
    open_epoch = int(ts.timestamp())
    close_epoch = open_epoch + tf
    return close_epoch <= server_now_epoch + 5 and server_now_epoch < close_epoch + tf + grace_sec


def ea_guard(heartbeat: Dict[str, Any], utc_now: float, max_age: int = EA_HEARTBEAT_MAX_AGE_SEC) -> Optional[str]:
    """Reason to skip publishing based on the EA heartbeat, or None."""
    try:
        age = utc_now - int(heartbeat.get("ea_epoch", 0))
    except (TypeError, ValueError):
        return "EA heartbeat unreadable"
    if not heartbeat.get("ea_epoch"):
        return "AI bridge EA not attached on this account (no heartbeat)"
    if age > max_age:
        return f"EA heartbeat {int(age)} s old (EA not running / AutoTrading off?)"
    if heartbeat.get("floor_guard"):
        return f"EA loss floor active: {heartbeat.get('floor_guard')}"
    return None


def account_guard(heartbeat: Dict[str, Any], python_login: Any) -> Optional[str]:
    """Refuse when the EA on this bridge folder runs on a different account than Python is connected to.

    With several brokers this catches a terminal attached to the wrong bridge folder (it would
    execute another account's signals) and a Setup Wizard path pointing at the wrong terminal.
    """
    ea_login = heartbeat.get("login")
    if not ea_login or not python_login:
        return "account login unknown (EA heartbeat or MT5 account missing)"
    if int(ea_login) != int(python_login):
        return (f"EA on this bridge folder is account {ea_login}, but this profile is connected to "
                f"{python_login}: check InpBridgeFolder / terminal path")
    return None


def select_signals(opportunities: List[Dict[str, Any]], server_now_epoch: float, max_signals: int,
                   open_symbols: Optional[set] = None, avoid_cells: Optional[List[Dict[str, Any]]] = None,
                   server_offset_sec: int = 0, skipped: Optional[List[str]] = None) -> tuple[List[Dict[str, Any]], int]:
    """AUTHORIZED + fresh + not already open on that symbol, best rank first. Returns (selected, n_stale).

    ``avoid_cells`` (cross-EA insight filter): skip signals in a (symbol, session) where every
    monitored EA loses; skipped symbols are appended to ``skipped``.
    """
    out, stale = [], 0
    seen = set(open_symbols or ())
    for item in opportunities:
        if item.get("portfolio_status") != "AUTHORIZED":
            continue
        c = item.get("consensus", {})
        bar = c.get("bar_timestamp_utc") or c.get("timestamp_utc")
        if not signal_is_fresh(bar, c.get("timeframe", "M15"), server_now_epoch):
            stale += 1
            continue
        sym = c.get("symbol")
        if sym in seen:
            continue
        if avoid_cells:
            from ai_engine.ea_analyzer import signal_in_avoid_cell
            hour_utc = int(((pd.Timestamp(bar).tz_localize(None).value // 10**9) - server_offset_sec) % 86400 // 3600)
            if signal_in_avoid_cell(str(sym), hour_utc, avoid_cells):
                if skipped is not None:
                    skipped.append(str(sym))
                continue
        seen.add(sym)
        out.append(item)
        if len(out) >= max_signals:
            break
    return out, stale


def item_to_signal(item: Dict[str, Any]) -> Dict[str, Any]:
    c = item.get("consensus", {})
    pred = item.get("prediction", {})
    return dict(
            symbol=c.get("symbol", "EURUSD"),
            direction=c.get("final_action", "BUY"),
            strategy_id=c.get("lead_strategy_id", "S01"),
            magic_number=int(c.get("lead_magic_number", 960001)),
            entry_price=float(c.get("entry_price", 0.0)),
            stop_loss=float(c.get("original_sl_price", 0.0)),
            take_profit=float(c.get("tp_price", 0.0)),
            lots=float(item.get("authorized_lots", 0.01)),
            risk_percent=0.50,
            max_spread_pips=3.5,
            model_version=pred.get("model_version", "v5.0-CalibratedGBM"),
            portfolio_risk_authorized=True,
            decision_reason=c.get("decision_reason", "AI Authorized"),
        )


SIZING_NOTES: List[str] = []


def publish_signals(bridge, sigs: List[Dict[str, Any]], data: Optional[Dict[str, Any]] = None,
                    p_wins: Optional[List[Optional[float]]] = None) -> List[str]:
    """News filter, then size with the account policy (flag live_position_sizer), then publish."""
    from core.feature_flags import is_enabled
    try:
        from execution.news_filter import news_block_reason
        kept = []
        for i, sig in enumerate(sigs):
            why = news_block_reason(sig["symbol"])
            if why:
                SIZING_NOTES.append(f"{sig['symbol']}: {why}")
                continue
            kept.append((sig, p_wins[i] if p_wins else None))
        sigs = [k[0] for k in kept]
        p_wins = [k[1] for k in kept] if p_wins else None
    except Exception:  # noqa: BLE001 - the news feed is optional
        logger.exception("news filter failed")
    if data and "risk" in data and is_enabled("live_position_sizer") and sigs:
        from execution.live_sizer import size_signals
        sigs, notes, cb = size_signals(sigs, data, p_wins)
        SIZING_NOTES[:] = notes
        if cb == "FLATTEN":
            kill_switch.engage("circuit breaker: daily room almost used", flatten=True, bridge_dir=bridge.bridge_dir)
    from execution import trade_limit
    room = trade_limit.allow(len(sigs))
    if room < len(sigs):
        SIZING_NOTES.append(f"daily trade limit {trade_limit.limit()} reached: {len(sigs) - room} signal(s) not sent")
        sigs = sigs[:room]
    ids = []
    for sig in sigs:
        res = bridge.publish_validated_signal(**sig)
        if res.get("published"):
            ids.append(res["signal_id"])
    trade_limit.record(len(ids))
    return ids


def publish_items(bridge, items: List[Dict[str, Any]], data: Optional[Dict[str, Any]] = None) -> List[str]:
    """Publish AI opportunities (same parameters as the old GUI button), sized by the live sizer."""
    p_wins = [i.get("prediction", {}).get("calibrated_win_prob") for i in items]
    return publish_signals(bridge, [item_to_signal(i) for i in items], data, p_wins)


def log_cycle(res: CycleResult, path: str = LOG_FILE) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(res.to_dict()) + "\n")


# ---------------------------------------------------------------- MT5-dependent steps

def refresh_market_data(timeframes=REFRESH_TFS, num_bars: int = 300) -> Dict[str, Any]:
    """Account snapshot + latest closed bars for all eligible symbols. Returns offset and tick times."""
    import MetaTrader5 as mt5

    from core.mt5_connector import MT5Connector
    from core.symbol_discovery import SymbolSpecification
    from data_center.collector_ohlc import MultiPairOHLCCollector
    from data_center.duckdb_store import DuckDBStore

    with open(os.path.join("config", "settings.json"), "r", encoding="utf-8-sig") as f:
        settings = json.load(f)
    connector = MT5Connector(terminal_path=settings["environment"].get("mt5_terminal_path", "AUTO_DETECT"))
    if not connector.connect():
        raise RuntimeError("MT5 connection failed (terminal closed or not logged in)")

    with open(P2_REPORT, "r", encoding="utf-8-sig") as f:
        p2 = json.load(f)
    readiness = connector.verify_ftmo_readiness(expected_currency=p2.get("readiness", {}).get("account", {}).get("currency", "USD"))
    if not readiness.get("account"):
        raise RuntimeError("Cannot read MT5 account info")
    readiness["account"]["timestamp_utc"] = datetime.now(timezone.utc).isoformat()
    p2["readiness"] = readiness
    tmp = P2_REPORT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(p2, f, indent=2)
    os.replace(tmp, P2_REPORT)

    fields = SymbolSpecification.__dataclass_fields__.keys()
    specs = [SymbolSpecification(**{k: s[k] for k in fields}) for s in p2.get("eligible_forex_symbols", [])]
    ticks = []
    for sp in specs:
        mt5.symbol_select(sp.broker_symbol, True)
        t = mt5.symbol_info_tick(sp.broker_symbol)
        ticks.append(int(t.time) if t is not None else 0)
    offset = measured_server_offset(ticks, time.time())
    from execution.live_sizer import account_risk_snapshot
    risk = account_risk_snapshot(mt5, offset or 0)

    store = DuckDBStore()
    try:
        col = MultiPairOHLCCollector(store)
        res = col.collect_batch(specs, list(timeframes), num_bars=num_bars, closed_only=True)
    finally:
        store.close()
    return {"server_offset_sec": offset, "newest_tick_server": max(ticks) if ticks else 0,
            "bars": sum(int(r.get("stored_bars", 0)) for r in res), "account": readiness["account"], "risk": risk,
            "open_ai_symbols": _open_ai_symbols(mt5)}


def _open_ai_symbols(mt5) -> set:
    try:
        return {p.symbol for p in (mt5.positions_get() or []) if 960000 <= int(p.magic) <= 969999}
    except Exception:  # noqa: BLE001 - informational only; the EA enforces 1 per symbol anyway
        return set()


def run_cycle(bridge, state: AutopilotState, scan_fn: Optional[Callable[[], Any]] = None,
              refresh_fn: Callable[..., Dict[str, Any]] = refresh_market_data) -> CycleResult:
    """One full autopilot cycle. Never raises; the outcome is in the returned CycleResult.

    Holds ``MT5_LOCK`` for the whole cycle so the terminal monitor cannot switch the process's
    MT5 connection to another terminal mid-cycle.
    """
    with MT5_LOCK:
        return _run_cycle(bridge, state, scan_fn, refresh_fn)


def _insight_avoid_cells() -> List[Dict[str, Any]]:
    try:
        from core.ea_lab_config import EALabConfig
        if not EALabConfig.load().apply_insight_filter:
            return []
        from ai_engine.ea_analyzer import load_avoid_cells
        return load_avoid_cells()
    except Exception:  # noqa: BLE001 - the filter is optional; never block a cycle on it
        return []


def _publish_lab(bridge, state: AutopilotState, data: Dict[str, Any], server_now: float, used: int,
                 used_symbols: set) -> List[str]:
    """Strategy Lab strategies (config/ea_lab.json lab_auto_live) share the per-cycle signal cap."""
    room = state.max_signals_per_cycle - used
    if room <= 0:
        return []
    try:
        from core.ea_lab_config import EALabConfig
        cfg = EALabConfig.load()
        if not cfg.lab_auto_live:
            return []
        from execution.lab_live import lab_signals
        sigs = lab_signals(data["server_offset_sec"], server_now,
                           set(data.get("open_ai_symbols") or ()) | {s for s in used_symbols if s},
                           cfg.lab_live_min_status)
    except Exception:  # noqa: BLE001 - lab signals are additive; never break the AI cycle
        logger.exception("lab signals failed")
        return []
    return publish_signals(bridge, sigs[:room], data)


def _run_cycle(bridge, state: AutopilotState, scan_fn: Optional[Callable[[], Any]],
               refresh_fn: Callable[..., Dict[str, Any]]) -> CycleResult:
    t0 = time.time()
    SIZING_NOTES.clear()
    res = CycleResult(started_utc=datetime.now(timezone.utc).isoformat())
    try:
        ks = kill_switch.status(bridge.bridge_dir)
        if ks.get("block_entries"):
            res.status, res.reason = "SKIPPED", f"kill switch: {ks.get('reason', 'engaged')}"
            return res
        reason = ea_guard(bridge.read_ea_heartbeat(), time.time())
        if reason:
            res.status, res.reason = "SKIPPED", reason
            return res

        data = refresh_fn()
        res.server_offset_sec, res.bars_refreshed = data["server_offset_sec"], data["bars"]
        reason = account_guard(bridge.read_ea_heartbeat(), data.get("account", {}).get("login"))
        if reason:
            res.status, res.reason = "SKIPPED", reason
            return res
        if data["server_offset_sec"] is None or data["newest_tick_server"] - (time.time() + data["server_offset_sec"]) < -TICK_MAX_AGE_SEC:
            res.status, res.reason = "SKIPPED", "market closed or price feed stale"
            return res

        if scan_fn is None:
            import run_phase5_ai_engine
            scan_fn = run_phase5_ai_engine.main
        scan_fn()

        with open(P5_REPORT, "r", encoding="utf-8-sig") as f:
            opps = json.load(f).get("evaluated_opportunities", [])
        res.authorized = sum(1 for o in opps if o.get("portfolio_status") == "AUTHORIZED")
        server_now = time.time() + data["server_offset_sec"]
        # re-check: the kill switch may have been pressed during the scan
        if kill_switch.status(bridge.bridge_dir).get("block_entries"):
            res.status, res.reason = "SKIPPED", "kill switch engaged during scan"
            return res
        skipped: List[str] = []
        chosen, res.rejected_stale = select_signals(opps, server_now, state.max_signals_per_cycle,
                                                    data.get("open_ai_symbols"), _insight_avoid_cells(),
                                                    data["server_offset_sec"], skipped)
        res.skipped_insight = len(skipped)
        res.published_ids = publish_items(bridge, chosen, data)
        res.published = len(res.published_ids)
        lab_ids = _publish_lab(bridge, state, data, server_now, res.published,
                               {c.get("consensus", {}).get("symbol") for c in chosen})
        res.published_ids += lab_ids
        res.published_lab = len(lab_ids)
        res.notes = list(SIZING_NOTES)
        res.status = "OK"
    except Exception as exc:  # noqa: BLE001 - a failed cycle must never kill the GUI or the next cycle
        logger.exception("Autopilot cycle failed")
        res.status, res.reason = "ERROR", f"{type(exc).__name__}: {exc}"
    finally:
        res.duration_sec = round(time.time() - t0, 1)
        log_cycle(res)
    return res
