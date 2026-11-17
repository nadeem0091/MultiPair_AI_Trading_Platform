"""EA Optimizer: improves the AI bridge EA from its own and every other EA's results, then redeploys it.

Evidence:
* ``database/ea_performance.sqlite`` (terminal monitor): closed positions of every EA on every
  running terminal, the AI EA included;
* ``reports/ea_analysis.json``: cross-EA (symbol, session) cells where every EA loses;
* ``reports/phase2_4_studies.json`` (Module 11): exit-policy comparison on 16 years of data.

Learned rules (per 6-letter pair, so broker suffixes match):
* **block** a pair when the AI's own trades on it lose (n >= 20, 90% CI upper bound < 0), or when all
  EAs together lose on it (n >= 50, CI upper < 0, at least 2 EAs, every EA negative);
* **block sessions** for a pair from the cross-EA avoid cells;
* **risk multiplier** 1.25 when the pooled CI is entirely > 0, 0.5 when entirely < 0, else 1.0;
* **break-even / partial** from Module 11: switch only when another policy beats the current one with
  non-overlapping CIs.

``run()`` writes ``AI_EA_Learned.mqh``, deploys it to every terminal running the EA only when the
rules changed, and rolls back to the previous version when the AI's trades since the last deploy
are clearly worse than before it (n >= 20, CI upper bound below the earlier mean).
"""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from backtester.advanced_validation import block_bootstrap_ci

STATE_PATH = os.path.join("config", "ea_learned_state.json")
STUDIES = os.path.join("reports", "phase2_4_studies.json")
AI_MAGIC = (960000, 969999)
SESSION_BITS = {"ASIA": 1, "LONDON": 2, "NEW_YORK": 4, "LATE": 8}
POLICY_FLAGS = {"EA_BE_PARTIAL": (True, True), "BE_ONLY": (True, False), "PARTIAL_ONLY": (False, True),
                "FIXED_RR3": (False, False)}


@dataclass
class SymbolRule:
    symbol: str
    blocked: bool = False
    blocked_sessions: int = 0
    risk_mult: float = 1.0
    max_spread_pips: float = 0.0
    why: List[str] = field(default_factory=list)


@dataclass
class LearnedSettings:
    use_break_even: bool = True
    break_even_r: float = 1.0
    use_partial: bool = True
    partial_r: float = 1.5
    exit_policy: str = "EA_BE_PARTIAL"
    rules: List[SymbolRule] = field(default_factory=list)
    evidence: Dict[str, Any] = field(default_factory=dict)

    def content_hash(self) -> str:
        core = {k: v for k, v in asdict(self).items() if k != "evidence"}
        for r in core["rules"]:
            r.pop("why", None)
        return hashlib.sha256(json.dumps(core, sort_keys=True).encode()).hexdigest()[:8]


def _ci(x: np.ndarray, seed: int = 0):
    if len(x) < 10:
        return float(np.mean(x)) if len(x) else float("nan"), float("nan"), float("nan")
    return block_bootstrap_ci(x, np.mean, alpha=0.1, seed=seed)


def pair_key(sym: str) -> str:
    return str(sym)[:6].upper()


def _is_ai(p: pd.DataFrame) -> pd.Series:
    """The AI bridge EA's own trades (the monitor labels them only on accounts that run it)."""
    return p["ea_name"] == "AI_Execution_Bridge"


def learn_symbol_rules(positions: pd.DataFrame, avoid_cells: List[Dict[str, Any]]) -> List[SymbolRule]:
    """``positions``: ea_analyzer.prepare() output (ret_pct, session, magic, login, symbol)."""
    rules: Dict[str, SymbolRule] = {}
    if not positions.empty:
        p = positions.assign(pair=positions["symbol"].map(pair_key))
        p["is_ai"] = _is_ai(p)
        for pair, g in p.groupby("pair"):
            r = SymbolRule(pair)
            ai = g[g["is_ai"]]["ret_pct"].to_numpy()
            if len(ai) >= 20:
                m, lo, hi = _ci(ai)
                if hi < 0:
                    r.blocked = True
                    r.why.append(f"AI loses on {pair}: {len(ai)} trades, {m:+.3f}% [{lo:+.3f}, {hi:+.3f}]")
            allr = g["ret_pct"].to_numpy()
            per_ea = g.groupby(["login", "magic"])["ret_pct"].mean()
            if len(allr) >= 50:
                m, lo, hi = _ci(allr)
                if hi < 0 and len(per_ea) >= 2 and (per_ea < 0).all():
                    r.blocked = True
                    r.why.append(f"every EA loses on {pair}: {len(allr)} trades, {m:+.3f}%")
                if lo > 0:
                    r.risk_mult = 1.25
                    r.why.append(f"all EAs win on {pair}: {len(allr)} trades, CI [{lo:+.3f}, {hi:+.3f}]%")
                elif hi < 0:
                    r.risk_mult = 0.5
            if r.blocked:
                r.risk_mult = 0.0
            rules[pair] = r
    for c in avoid_cells:
        pair = pair_key(c["symbol"])
        r = rules.setdefault(pair, SymbolRule(pair))
        bit = SESSION_BITS.get(c["session"], 0)
        if bit and not r.blocked_sessions & bit:
            r.blocked_sessions |= bit
            r.why.append(f"every EA loses on {pair} in {c['session']} ({c['trades']} trades)")
    return sorted((r for r in rules.values() if r.blocked or r.blocked_sessions or r.risk_mult != 1.0),
                  key=lambda r: r.symbol)


def learn_exit_policy(current: str = "EA_BE_PARTIAL", path: str = STUDIES) -> Dict[str, Any]:
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            ex = json.load(f)["module11_exits"]["ALL"]
    except (OSError, KeyError, ValueError):
        return {"policy": current, "why": "no Module 11 study available"}
    cur = ex.get(current)
    if cur is None:
        return {"policy": current, "why": "current policy not in study"}
    best, why = current, "no policy beats the current one with non-overlapping CIs"
    for name in POLICY_FLAGS:
        s = ex.get(name)
        if s is None or name == current:
            continue
        if s["vs_baseline_ci90"][0] > cur["vs_baseline_ci90"][1] and s["net_expectancy_r"] > ex[best]["net_expectancy_r"]:
            best = name
            why = (f"{name} {s['net_expectancy_r']:+.4f}R beats {current} {cur['net_expectancy_r']:+.4f}R "
                   f"(CI {s['vs_baseline_ci90']} vs {cur['vs_baseline_ci90']})")
    return {"policy": best, "why": why}


def build_settings(positions: pd.DataFrame, avoid_cells: List[Dict[str, Any]], current_policy: str) -> LearnedSettings:
    pol = learn_exit_policy(current_policy)
    be, part = POLICY_FLAGS[pol["policy"]]
    rules = learn_symbol_rules(positions, avoid_cells)
    n_ai = int(_is_ai(positions).sum()) if not positions.empty else 0
    return LearnedSettings(use_break_even=be, use_partial=part, exit_policy=pol["policy"], rules=rules,
                           evidence={"positions": int(len(positions)), "ai_positions": n_ai,
                                     "eas": int(positions.groupby(["login", "magic"]).ngroups) if not positions.empty else 0,
                                     "exit_policy_reason": pol["why"]})


def render_mqh(s: LearnedSettings, version: str, generated_utc: str) -> str:
    n = len(s.rules)
    rows = s.rules or [SymbolRule("")]

    def arr(vals, fmt):
        return "{" + ", ".join(fmt(v) for v in vals) + "}"

    b = lambda v: "true" if v else "false"  # noqa: E731
    lines = [
        "//+------------------------------------------------------------------+",
        "//| AI_EA_Learned.mqh - AUTO-GENERATED by ai_engine/ea_optimizer.py  |",
        "//| Do not edit: the platform overwrites this file and recompiles.  |",
        "//+------------------------------------------------------------------+",
        f'#define AIL_VERSION        "{version}"',
        f'#define AIL_GENERATED_UTC  "{generated_utc}"',
        f"// Evidence: {json.dumps(s.evidence)}",
        "",
        f"bool   AIL_UseBreakEven      = {b(s.use_break_even)};",
        f"double AIL_BreakEvenTriggerR = {s.break_even_r:.2f};",
        f"bool   AIL_UsePartial        = {b(s.use_partial)};",
        f"double AIL_PartialTriggerR   = {s.partial_r:.2f};",
        "",
        "// Sessions (UTC) bitmask: 1 = ASIA 00-07, 2 = LONDON 07-12, 4 = NEW_YORK 12-17, 8 = LATE 17-24",
        f"#define AIL_N {n}",
        f"string AIL_Symbols[{len(rows)}]         = {arr([r.symbol for r in rows], lambda v: chr(34) + v + chr(34))};",
        f"bool   AIL_Blocked[{len(rows)}]         = {arr([r.blocked for r in rows], b)};",
        f"int    AIL_BlockedSessions[{len(rows)}] = {arr([r.blocked_sessions for r in rows], str)};",
        f"double AIL_RiskMult[{len(rows)}]        = {arr([r.risk_mult for r in rows], lambda v: f'{v:.2f}')};",
        f"double AIL_MaxSpreadPips[{len(rows)}]   = {arr([r.max_spread_pips for r in rows], lambda v: f'{v:.2f}')};",
    ]
    for r in s.rules:
        for w in r.why:
            lines.append(f"// {r.symbol}: {w}")
    return "\n".join(lines) + "\n"


def _load_state(path: str = STATE_PATH) -> Dict[str, Any]:
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"history": []}


def _save_state(st: Dict[str, Any], path: str = STATE_PATH) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(st, f, indent=2)
    os.replace(path + ".tmp", path)


def rollback_needed(positions: pd.DataFrame, deployed_epoch: float, min_after: int = 20) -> Optional[str]:
    """AI trades after the last deploy clearly worse than before it."""
    if positions.empty:
        return None
    ai = positions[_is_ai(positions)]
    before = ai[ai["close_time"] < deployed_epoch]["ret_pct"].to_numpy()
    after = ai[ai["open_time"] >= deployed_epoch]["ret_pct"].to_numpy()
    if len(after) < min_after or len(before) < min_after:
        return None
    m, lo, hi = _ci(after)
    if hi < float(np.mean(before)):
        return f"AI after deploy {m:+.3f}% [{lo:+.3f}, {hi:+.3f}] < before {np.mean(before):+.3f}% per trade"
    return None


def run(deploy: bool = True, state_path: str = STATE_PATH, deploy_fn=None, positions: Optional[pd.DataFrame] = None,
        avoid_cells: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """Learn -> (rollback check) -> render -> deploy if changed. Returns a summary for the GUI/log."""
    from ai_engine.ea_analyzer import load_avoid_cells, prepare
    from execution import ea_deployer

    deploy_fn = deploy_fn or ea_deployer.deploy
    if positions is None:
        from execution.terminal_monitor import EAPerformanceStore
        store = EAPerformanceStore()
        positions = prepare(store.positions(), store.accounts())
    avoid_cells = load_avoid_cells() if avoid_cells is None else avoid_cells
    st = _load_state(state_path)
    now = datetime.now(timezone.utc)
    out: Dict[str, Any] = {"utc": now.isoformat()}

    last = st["history"][-1] if st["history"] else None
    if last and deploy:
        why = rollback_needed(positions, last["deployed_epoch"])
        if why and len(st["history"]) >= 2:
            prev = st["history"][-2]
            res = deploy_fn(learned_text=prev["mqh"], reason=f"ROLLBACK to {prev['version']}: {why}")
            st["history"].append({**prev, "deployed_epoch": now.timestamp(), "rollback_of": last["version"]})
            _save_state(st, state_path)
            return {**out, "action": "ROLLBACK", "why": why, "version": prev["version"], "deploy": res}

    current_policy = last["exit_policy"] if last else "EA_BE_PARTIAL"
    s = build_settings(positions, avoid_cells, current_policy)
    h = s.content_hash()
    version = f"L-{now:%Y%m%d}-{h}"
    out.update({"version": version, "rules": [asdict(r) for r in s.rules], "exit_policy": s.exit_policy,
                "evidence": s.evidence})
    if last and last["hash"] == h:
        return {**out, "action": "UNCHANGED", "version": last["version"]}
    mqh = render_mqh(s, version, now.strftime("%Y-%m-%d %H:%M:%S"))
    if not deploy:
        return {**out, "action": "DRY_RUN", "mqh": mqh}
    res = deploy_fn(learned_text=mqh, reason=f"learned {version}")
    ok = any(r.get("status") == "DEPLOYED" for r in res)
    if ok:
        st["history"].append({"version": version, "hash": h, "deployed_epoch": now.timestamp(),
                              "exit_policy": s.exit_policy, "mqh": mqh})
        _save_state(st, state_path)
    return {**out, "action": "DEPLOYED" if ok else "DEPLOY_FAILED", "deploy": res}
